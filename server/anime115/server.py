"""anime115 门户服务（容器 anime115-web，容器内监听 0.0.0.0:7897，宿主机 127.0.0.1:7897）。

承载：
- 根路径 `/`：anime115 前端 SPA（paths.WEB_DIR）
- `POST /api/v1/auth/login|logout`、`GET /api/v1/auth/me`：账号系统（auth.py）
- `GET /api/v1/auth/setup/status`、`POST /api/v1/auth/setup/complete`：首次初始化（仅无用户时）
- `GET /api/v1/auth/bangumi/status|start|callback`：Bangumi OAuth 绑定 / 用 Bangumi 登录（bangumi.py）
- `/api/v1/anime115/*`：业务接口（service/router.py + service/bangumi_router.py），整组要求有效会话（401）
- `/api/v1/plugins/anime115/*`：上一版接口前缀，保留作兼容别名（同一 router）
- `/api/v1/plugins/anime115/web/app/*` → 301 到 `/`（旧书签兼容，保留查询串与 hash）

启动：``python -m uvicorn anime115.server:app --host 0.0.0.0 --port 7897``
"""
from __future__ import annotations

import json
import logging
import sys
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs, quote

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from fastapi import Depends, FastAPI, HTTPException, Request  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse  # noqa: E402

from anime115 import __version__, auth, logbuf, net, paths  # noqa: E402
from anime115.bangumi import BangumiError, BangumiService  # noqa: E402
from anime115.runtime import Ctx, Settings  # noqa: E402
from anime115.service.bangumi_router import build_bangumi_router  # noqa: E402
from anime115.service.engine import Engine  # noqa: E402
from anime115.service.router import build_router  # noqa: E402
from anime115.store import FileKV  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("anime115")
logbuf.install(logging.getLogger())

auth.init(paths.ACCOUNT_DIR)

SETTINGS = Settings.load()
kv = FileKV(paths.KV_FILE)
ctx = Ctx(kv=kv, config=SETTINGS, log=log)
engine = Engine(ctx)
bangumi = BangumiService(engine, log=log)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    log.info("anime115 %s 启动（state=%s web=%s）", __version__, paths.STATE_DIR, paths.WEB_DIR)
    await engine.start()
    await bangumi.start()
    try:
        yield
    finally:
        await bangumi.stop()
        await engine.stop()
        await net.close_hub()


app = FastAPI(title="anime115", version=__version__, docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

COOKIE_NAME = "anime115_session"
COOKIE_MAX_AGE = 30 * 24 * 3600

PRIMARY_PREFIX = "/api/v1/anime115"
LEGACY_PREFIX = "/api/v1/plugins/anime115"

_LOGIN_FAILS: dict[str, list[float]] = {}
_LOGIN_WINDOW = 600.0
_LOGIN_MAX_FAILS = 8


def _login_blocked(ip: str) -> bool:
    now = time.monotonic()
    lst = [t for t in _LOGIN_FAILS.get(ip, []) if now - t < _LOGIN_WINDOW]
    if lst:
        _LOGIN_FAILS[ip] = lst
    else:
        _LOGIN_FAILS.pop(ip, None)
    return len(lst) >= _LOGIN_MAX_FAILS


def _login_fail(ip: str) -> None:
    now = time.monotonic()
    lst = [t for t in _LOGIN_FAILS.get(ip, []) if now - t < _LOGIN_WINDOW]
    lst.append(now)
    _LOGIN_FAILS[ip] = lst


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    path = request.url.path
    started = time.monotonic()
    request_id = uuid.uuid4().hex[:12]
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and path.startswith("/api/"):
        origin = request.headers.get("origin")
        host = request.headers.get("host") or ""
        if origin and host:
            origin_host = origin.split("://", 1)[-1].split("/", 1)[0].lower()
            if origin_host != host.lower():
                return JSONResponse({"detail": "跨站请求被拒绝"}, status_code=403)
    try:
        response = await call_next(request)
    except RuntimeError as exc:
        # 客户端提前断开（切换页面/取消搜索）时 Starlette 会抛 "No response returned."，
        # 这不是服务端错误，不应记为 500 或污染诊断日志。
        if "No response returned" in str(exc):
            return JSONResponse({"detail": "请求已取消"}, status_code=499)
        if path.startswith("/api/"):
            logbuf.record_api_error(request.method, path, 500, (time.monotonic() - started) * 1000.0, request_id)
        raise
    except Exception:
        if path.startswith("/api/"):
            logbuf.record_api_error(request.method, path, 500, (time.monotonic() - started) * 1000.0, request_id)
        raise
    elapsed_ms = (time.monotonic() - started) * 1000.0
    if path.startswith("/api/") and response.status_code >= 400:
        logbuf.record_api_error(request.method, path, response.status_code, elapsed_ms, request_id)
    response.headers.setdefault("X-Request-Id", request_id)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob: https:; font-src 'self' data:; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
    )
    if path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


def _client_ip(request: Request) -> str:
    raw = (
        request.headers.get("cf-connecting-ip")
        or request.headers.get("x-forwarded-for")
        or (request.client.host if request.client else "")
    )
    return raw.split(",")[0].strip()


async def _read_payload(request: Request) -> dict:
    ctype = (request.headers.get("content-type") or "").lower()
    raw = await request.body()
    if "application/json" in ctype:
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
            return data if isinstance(data, dict) else {}
        except (ValueError, UnicodeDecodeError):
            return {}
    try:
        parsed = parse_qs(raw.decode("utf-8"), keep_blank_values=True)
    except UnicodeDecodeError:
        return {}
    return {k: v[-1] for k, v in parsed.items() if v}


# ---------------------------------------------------------------- 账号
def current_user(request: Request) -> str | None:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    return auth.get_session_user(token)


def require_session(request: Request) -> str:
    user = current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="未登录或登录已过期")
    return user


@app.post("/api/v1/auth/login")
async def auth_login(request: Request) -> JSONResponse:
    body = await _read_payload(request)
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    if not username or not password:
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    ip = _client_ip(request)
    if _login_blocked(ip):
        raise HTTPException(status_code=429, detail="登录尝试过于频繁，请稍后再试")
    ok, user = auth.verify_login(username, password)
    if not ok:
        _login_fail(ip)
        log.warning("登录失败：user=%s ip=%s", username[:64], ip)
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    _LOGIN_FAILS.pop(ip, None)
    token = auth.create_session(user)
    resp = JSONResponse({"ok": True, "user": user})
    resp.set_cookie(
        COOKIE_NAME,
        token,
        max_age=COOKIE_MAX_AGE,
        path="/",
        httponly=True,
        secure=True,
        samesite="lax",
    )
    log.info("登录成功：user=%s ip=%s", user, _client_ip(request))
    return resp


@app.post("/api/v1/auth/logout")
async def auth_logout(request: Request) -> JSONResponse:
    token = request.cookies.get(COOKIE_NAME)
    if token:
        auth.revoke_session(token)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE_NAME, path="/")
    return resp


@app.get("/api/v1/auth/me")
async def auth_me(user: str = Depends(require_session)) -> dict:
    return {"user": user}


@app.get("/api/v1/auth/session")
async def auth_session(request: Request) -> dict:
    """公开的轻量会话探测：未登录也返回 200，避免前端启动时在控制台产生 401 报错。"""
    user = current_user(request)
    return {"authenticated": bool(user), "user": user or ""}


@app.post("/api/v1/auth/password")
async def auth_change_password(request: Request, user: str = Depends(require_session)) -> dict:
    body = await _read_payload(request)
    old_password = str(body.get("old_password") or "")
    new_password = str(body.get("new_password") or "")
    if not old_password or not new_password:
        raise HTTPException(status_code=400, detail="请填写原密码和新密码")
    token = request.cookies.get(COOKIE_NAME) or ""
    try:
        revoked = auth.change_password(user, old_password, new_password, keep_token=token)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    log.info("登录密码已修改：user=%s sessions_revoked=%d", user, revoked)
    return {"ok": True, "sessions_revoked": revoked}


@app.get("/api/v1/auth/setup/status")
async def setup_status() -> dict:
    return {"need_setup": auth.need_setup(), "user": auth.first_username()}


@app.post("/api/v1/auth/setup/complete")
async def setup_complete(request: Request) -> dict:
    if not auth.need_setup():
        raise HTTPException(status_code=403, detail="已完成初始化")
    body = await _read_payload(request)
    try:
        user = auth.create_user(body.get("username"), body.get("password"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"初始化失败：{type(exc).__name__}") from exc
    log.info("初始化管理员账号：%s", user)
    return {"ok": True, "user": user, "need_setup": False}


# ---------------------------------------------------------------- Bangumi OAuth
def _bgm_redirect_error(target: str, code: str) -> RedirectResponse:
    sep = "&" if "?" in target else "?"
    return RedirectResponse(url=f"{target}{sep}bgm_error={quote(code)}", status_code=302)


@app.get("/api/v1/auth/bangumi/status")
async def bangumi_public_status() -> dict:
    return bangumi.public_status()


@app.get("/api/v1/auth/bangumi/start")
async def bangumi_start(request: Request, mode: str = "login", next: str = "/") -> RedirectResponse:
    if not bangumi.oauth_configured():
        return _bgm_redirect_error("/", "not_configured")
    mode = mode if mode in ("login", "bind") else "login"
    local_user: str | None = None
    if mode == "bind":
        local_user = current_user(request)
        if not local_user:
            return _bgm_redirect_error("/", "login_required")
    elif not bangumi.is_bound():
        return _bgm_redirect_error("/", "not_bound")
    next_url = next if (next.startswith("/") and not next.startswith("//")) else "/"
    state = bangumi.new_state(mode=mode, next_url=next_url, local_user=local_user)
    return RedirectResponse(url=bangumi.build_authorize_url(state), status_code=302)


@app.get("/api/v1/auth/bangumi/callback")
async def bangumi_callback(request: Request, code: str = "", state: str = "", error: str = "") -> RedirectResponse:
    if error:
        rec = bangumi.pop_state(state)
        target = "/#/settings" if (rec or {}).get("mode") == "bind" else "/"
        return _bgm_redirect_error(target, "denied")
    rec = bangumi.pop_state(state)
    if rec is None:
        return _bgm_redirect_error("/", "bad_state")
    if not code:
        return _bgm_redirect_error("/", "no_code")
    mode = str(rec.get("mode") or "login")
    try:
        result = await bangumi.finish_oauth(code, mode=mode, local_user=rec.get("local_user"))
    except BangumiError as exc:
        log.warning("Bangumi OAuth 失败（mode=%s）：%s", mode, exc)
        return _bgm_redirect_error("/#/settings" if mode == "bind" else "/", "oauth_failed")
    if mode == "bind":
        log.info("Bangumi 账号已绑定：%s", result.get("username"))
        return RedirectResponse(url="/#/settings?bgm=bound", status_code=302)
    local_user = str(result.get("local_user") or "") or auth.first_username()
    if not local_user:
        return _bgm_redirect_error("/", "not_bound")
    token = auth.create_session(local_user)
    next_url = str(rec.get("next") or "/")
    resp = RedirectResponse(url=next_url, status_code=302)
    resp.set_cookie(
        COOKIE_NAME,
        token,
        max_age=COOKIE_MAX_AGE,
        path="/",
        httponly=True,
        secure=True,
        samesite="lax",
    )
    log.info("Bangumi 登录成功：user=%s ip=%s", local_user, _client_ip(request))
    return resp


# ---------------------------------------------------------------- 业务接口
router = build_router(engine)
bangumi_router = build_bangumi_router(bangumi)


# 旧书签兼容（必须在路由之前注册）
@app.get(f"{LEGACY_PREFIX}/web/app")
@app.get(f"{LEGACY_PREFIX}/web/app/{{rest:path}}")
async def legacy_web_app(request: Request):
    query = request.url.query
    return RedirectResponse(url="/" + (f"?{query}" if query else ""), status_code=301)


# 业务路由，整组要求有效会话；旧前缀保留一个版本作兼容别名
for _prefix in (PRIMARY_PREFIX, LEGACY_PREFIX):
    app.include_router(router, prefix=_prefix, dependencies=[Depends(require_session)])
    app.include_router(bangumi_router, prefix=f"{_prefix}/bangumi", dependencies=[Depends(require_session)])


# 未匹配的 API 一律 404（JSON）
@app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"])
async def api_not_found(rest: str):
    raise HTTPException(status_code=404, detail="not found")


# ---------------------------------------------------------------- 静态 SPA
_MEDIA = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
}

WEB_DIR = paths.WEB_DIR
_WEB_ROOT = WEB_DIR.resolve()


def _safe_file(rel: str) -> Path | None:
    try:
        target = (WEB_DIR / rel.lstrip("/")).resolve()
        target.relative_to(_WEB_ROOT)
    except (OSError, ValueError):
        return None
    return target if target.is_file() else None


def _file_response(target: Path, rel: str) -> FileResponse:
    media = _MEDIA.get(target.suffix.lower())
    headers: dict[str, str] = {}
    if rel.startswith("assets/"):
        headers["Cache-Control"] = "public, max-age=31536000, immutable"
    elif target.suffix.lower() in (".html", ".js", ".webmanifest"):
        headers["Cache-Control"] = "no-cache"
    if rel == "sw.js":
        headers["Service-Worker-Allowed"] = "/"
    return FileResponse(target, media_type=media, headers=headers)


@app.get("/healthz")
async def healthz() -> dict:
    return {"ok": True, "version": __version__, "build": "local.01"}


@app.get("/")
@app.get("/index.html")
async def index_page():
    target = _safe_file("index.html")
    if target is None:
        raise HTTPException(status_code=503, detail="前端资源未部署")
    return _file_response(target, "index.html")


@app.get("/assets/{rest:path}")
async def assets(rest: str):
    target = _safe_file("assets/" + rest)
    if target is None:
        raise HTTPException(status_code=404, detail="not found")
    return _file_response(target, "assets/" + rest)


@app.get("/{full_path:path}")
async def spa_or_static(full_path: str):
    rel = full_path.strip("/")
    if not rel:
        return await index_page()
    # API 文档路径不再回退 SPA（FastAPI docs 已关闭，这里统一 JSON 404）
    if rel in ("docs", "redoc", "openapi.json") or rel.startswith(("docs/", "redoc/")):
        raise HTTPException(status_code=404, detail="not found")
    target = _safe_file(rel)
    if target is not None:
        return _file_response(target, rel)
    # HashRouter 下服务端只会看到 `/`；其它未知路径回退到 index.html
    return await index_page()
