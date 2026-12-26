"""Bangumi 集成：OAuth 绑定/登录、收藏与评分双向同步、按收藏状态自动追番/弃番。

存储：``paths.BANGUMI_FILE``（默认 /data/state/app/bangumi.json，0600，原子写）。

- OAuth：``https://bgm.tv/oauth/authorize`` → ``https://bgm.tv/oauth/access_token``
  （grant_type=authorization_code / refresh_token，access_token 有效期 7 天，refresh 会轮换）
- API  ：``https://api.bgm.tv``（``Authorization: Bearer``）
  - ``GET  /v0/me``
  - ``POST /v0/users/-/collections/{subject_id}``   body ``{"type": 1-5, "rate": 0-10}``
  - ``GET  /v0/users/{username}/collections?subject_type=2&limit=50&offset=N``
- 收藏状态 type：1 想看 / 2 看过 / 3 在看 / 4 搁置 / 5 抛弃
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import secrets
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from . import net, paths

AUTHORIZE_URL = "https://bgm.tv/oauth/authorize"
TOKEN_URL = "https://bgm.tv/oauth/access_token"
API_BASE = "https://api.bgm.tv"
USER_AGENT = net.FIXED_UA
DEFAULT_REDIRECT_URI = ""

STATE_TTL = 600
REFRESH_AHEAD = 24 * 3600
PULL_INTERVAL = 300
PENDING_FOLLOW_TTL = 24 * 3600
PULL_LIMIT = 50  # Bangumi API /v0/users/{username}/collections 的 limit 上限为 50
PULL_FAILURE_BASE = 60.0
PULL_FAILURE_MAX = 1800.0

TYPE_LABELS = {1: "想看", 2: "看过", 3: "在看", 4: "搁置", 5: "抛弃"}
TYPE_TO_KEY = {1: "wish", 2: "done", 3: "doing", 4: "on_hold", 5: "dropped"}
ACTION_CHOICES = ("none", "scope", "subscribe", "pause", "stop", "drop")
DEFAULT_ACTIONS = {"wish": "scope", "doing": "subscribe", "done": "stop", "on_hold": "pause", "dropped": "drop"}
MODE_CHOICES = ("sync_only", "auto_transfer", "scheduled")


class BangumiError(Exception):
    pass


def now_str(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() if ts is None else ts))


def parse_dt(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            return float(value)
        except (TypeError, ValueError):
            return None
    text = str(value).strip().replace("T", " ")
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return time.mktime(datetime.strptime(text, fmt).timetuple())
        except ValueError:
            continue
    return None


def _default() -> dict[str, Any]:
    return {
        "oauth": {"client_id": "", "client_secret": "", "redirect_uri": ""},
        "account": {},
        "token": {},
        "settings": {
            "auto_mode": "sync_only",
            "auto_since": None,
            "activated_at": None,
            "baseline_apply": False,
            "actions": dict(DEFAULT_ACTIONS),
        },
        "collections": {},
        "outbox": {},
        "uncollect_pending": {},
        "pending_follow": [],
        "last_auto": {},
        "actions_log": [],
        "sync": {
            "last_pull_at": None,
            "last_push_at": None,
            "last_error": "",
            "pulled_total": 0,
        },
    }


def _merged(base: Any, saved: Any) -> Any:
    if isinstance(base, dict) and isinstance(saved, dict):
        out = dict(base)
        for k, v in saved.items():
            out[k] = _merged(base[k], v) if k in base else v
        return out
    return saved


def _me_avatar(me: dict) -> str:
    av = me.get("avatar") or {}
    if isinstance(av, dict):
        for k in ("large", "medium", "small"):
            if av.get(k):
                return str(av[k])
    return ""


def _subject_poster(subj: dict) -> str:
    imgs = subj.get("images") or {}
    if isinstance(imgs, dict):
        for k in ("large", "common", "medium", "small", "grid"):
            if imgs.get(k):
                return str(imgs[k])
    return ""


class BangumiService:
    def __init__(self, engine, path: Path | None = None, log: logging.Logger | None = None) -> None:
        self.engine = engine
        self.path = Path(path) if path else paths.BANGUMI_FILE
        self.log = log or logging.getLogger("anime115.bangumi")
        self._lock = asyncio.Lock()
        self._refresh_lock = asyncio.Lock()
        self._pull_lock = asyncio.Lock()
        self._sync_lock = asyncio.Lock()
        self._states: dict[str, dict[str, Any]] = {}
        self._http: httpx.AsyncClient | None = None
        self._task: asyncio.Task | None = None
        self._last_pull_try = 0.0
        self._pull_failures = 0
        self._next_pull_at = 0.0
        self._data = self._load()

    # ---------------------------------------------------------------- 存储
    def _load(self) -> dict[str, Any]:
        base = _default()
        try:
            raw = json.loads(self.path.read_text("utf-8"))
        except (OSError, ValueError):
            return base
        if not isinstance(raw, dict):
            return base
        return _merged(base, raw)

    def _flush(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=1), "utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except OSError as exc:  # noqa: BLE001
            self.log.warning("写入 bangumi.json 失败：%s", exc)

    # ---------------------------------------------------------------- 基础状态
    # 部署侧 OAuth 凭据（环境变量优先；未设置时回退既有 bangumi.json.oauth，兼容已绑定部署）
    OAUTH_ENV = {
        "client_id": "ANIME115_BANGUMI_CLIENT_ID",
        "client_secret": "ANIME115_BANGUMI_CLIENT_SECRET",
        "redirect_uri": "ANIME115_BANGUMI_REDIRECT_URI",
    }

    def _oauth_value(self, key: str) -> str:
        env_name = self.OAUTH_ENV.get(key) or ""
        if env_name:
            val = (os.environ.get(env_name) or "").strip()
            if val:
                return val
        o = self._data.get("oauth") or {}
        return str(o.get(key) or "").strip()

    def is_bound(self) -> bool:
        acc = self._data.get("account") or {}
        tok = self._data.get("token") or {}
        return bool(acc.get("user_id")) and bool(tok.get("access_token"))

    def oauth_configured(self) -> bool:
        return bool(self._oauth_value("client_id") and self._oauth_value("client_secret") and self._oauth_value("redirect_uri"))

    def redirect_uri(self) -> str:
        return self._oauth_value("redirect_uri") or DEFAULT_REDIRECT_URI

    def bound_user(self) -> dict[str, Any] | None:
        acc = self._data.get("account") or {}
        if not acc.get("user_id"):
            return None
        return dict(acc)

    def _client(self):
        # 统一走共享网络层（固定 UA / 分源限流 / 退避 / 熔断 / 连接池）
        return net.get_hub().client("bangumi")

    # ---------------------------------------------------------------- 配置 / 设置
    def configure(self, client_id: str, client_secret: str | None = None, redirect_uri: str | None = None) -> None:
        cid = str(client_id or "").strip()
        if not cid:
            raise BangumiError("请填写 App ID")
        secret = str(client_secret or "").strip()
        with_uri = str(redirect_uri or "").strip()
        o = self._data["oauth"]
        if secret:
            o["client_secret"] = secret
        if not str(o.get("client_secret") or "").strip():
            raise BangumiError("请填写 App Secret")
        if with_uri:
            if not (with_uri.startswith("https://") or with_uri.startswith("http://localhost")):
                raise BangumiError("回调地址必须以 https:// 开头")
            o["redirect_uri"] = with_uri
        elif not str(o.get("redirect_uri") or "").strip():
            o["redirect_uri"] = DEFAULT_REDIRECT_URI
        o["client_id"] = cid
        self._flush()

    def unbind(self) -> None:
        self._data["account"] = {}
        self._data["token"] = {}
        self._data["outbox"] = {}
        self._data["pending_follow"] = []
        self._data["settings"]["activated_at"] = None
        self._flush()

    def public_settings(self) -> dict[str, Any]:
        s = self._data["settings"]
        return {
            "auto_mode": s.get("auto_mode") or "sync_only",
            "auto_since": s.get("auto_since"),
            "activated_at": s.get("activated_at"),
            "baseline_apply": bool(s.get("baseline_apply")),
            "actions": {k: (s.get("actions") or {}).get(k) or "none" for k in DEFAULT_ACTIONS},
        }

    def update_settings(self, body: dict[str, Any]) -> dict[str, Any]:
        s = self._data["settings"]
        cur_mode = s.get("auto_mode") or "sync_only"
        mode = str(body.get("auto_mode") or cur_mode)
        if mode not in MODE_CHOICES:
            raise BangumiError("自动模式只能是 sync_only / auto_transfer / scheduled")
        actions = dict(s.get("actions") or DEFAULT_ACTIONS)
        if isinstance(body.get("actions"), dict):
            for key in DEFAULT_ACTIONS:
                if key in body["actions"]:
                    val = str(body["actions"][key] or "")
                    if val not in ACTION_CHOICES:
                        raise BangumiError(f"动作只能是 {'/'.join(ACTION_CHOICES)}")
                    actions[key] = val
        baseline = s.get("baseline_apply")
        if "baseline_apply" in body and body["baseline_apply"] is not None:
            baseline = bool(body["baseline_apply"])
        since_raw = body.get("auto_since")
        if since_raw is not None and str(since_raw).strip() != "":
            ts = parse_dt(since_raw)
            if ts is None:
                raise BangumiError("生效时间格式不对（应为 YYYY-MM-DDTHH:MM）")
            auto_since = now_str(ts)
            since_ts = ts
        else:
            auto_since = s.get("auto_since")
            since_ts = parse_dt(auto_since)
        now = time.time()
        if mode == "auto_transfer":
            if since_ts is None:
                since_ts = now
                auto_since = now_str(now)
            activated_at = now_str(since_ts)
        elif mode == "scheduled":
            if since_ts is None:
                raise BangumiError("定时开启需要设置生效时间")
            activated_at = now_str(since_ts) if now >= since_ts else None
        else:
            activated_at = None
        s.update({
            "auto_mode": mode,
            "auto_since": auto_since,
            "activated_at": activated_at,
            "baseline_apply": bool(baseline),
            "actions": actions,
        })
        self._flush()
        return self.public_settings()

    def _auto_active(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        s = self._data["settings"]
        mode = s.get("auto_mode")
        if mode == "auto_transfer":
            return True
        if mode == "scheduled":
            ts = parse_dt(s.get("auto_since"))
            return ts is not None and now >= ts
        return False

    def _auto_boundary(self) -> float | None:
        s = self._data["settings"]
        mode = s.get("auto_mode")
        if mode == "sync_only":
            return None
        return parse_dt(s.get("auto_since"))

    # ---------------------------------------------------------------- OAuth
    def new_state(self, *, mode: str, next_url: str = "/", local_user: str | None = None) -> str:
        now = time.time()
        self._states = {k: v for k, v in self._states.items() if float(v.get("exp") or 0) > now}
        st = secrets.token_urlsafe(24)
        self._states[st] = {"mode": mode, "next": next_url, "local_user": local_user, "exp": now + STATE_TTL}
        return st

    def pop_state(self, state: str) -> dict[str, Any] | None:
        rec = self._states.pop(state or "", None)
        if not rec or float(rec.get("exp") or 0) < time.time():
            return None
        if rec.get("mode") not in ("login", "bind"):
            return None
        return rec

    def build_authorize_url(self, state: str) -> str:
        query = urlencode({
            "client_id": self._oauth_value("client_id"),
            "response_type": "code",
            "redirect_uri": self.redirect_uri(),
            "state": state,
        })
        return f"{AUTHORIZE_URL}?{query}"

    def _apply_token(self, tok: dict[str, Any], previous: dict[str, Any] | None = None) -> None:
        prev = previous or {}
        expires_in = int(tok.get("expires_in") or 604800)
        self._data["token"] = {
            "access_token": str(tok.get("access_token") or ""),
            "refresh_token": str(tok.get("refresh_token") or prev.get("refresh_token") or ""),
            "expires_at": time.time() + expires_in,
            "obtained_at": now_str(),
            "needs_reauth": False,
            "reauth_reason": "",
        }
        if tok.get("user_id"):
            self._data["token"]["user_id"] = int(tok["user_id"])

    async def exchange_code(self, code: str) -> dict[str, Any]:
        payload = {
            "grant_type": "authorization_code",
            "client_id": self._oauth_value("client_id"),
            "client_secret": self._oauth_value("client_secret"),
            "code": code,
            "redirect_uri": self.redirect_uri(),
        }
        try:
            resp = await self._client().post(TOKEN_URL, data=payload, headers={"Accept": "application/json"})
        except httpx.HTTPError as exc:
            raise BangumiError(f"连接 Bangumi 失败：{type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise BangumiError(f"换取令牌失败（HTTP {resp.status_code}）")
        try:
            data = resp.json()
        except ValueError as exc:
            raise BangumiError("Bangumi 令牌响应不是 JSON") from exc
        if not isinstance(data, dict) or not data.get("access_token"):
            raise BangumiError("Bangumi 未返回 access_token")
        return data

    async def fetch_me_with(self, access_token: str) -> dict[str, Any]:
        try:
            resp = await self._client().get(
                API_BASE + "/v0/me",
                headers={"Authorization": "Bearer " + access_token},
                use_cache=False,
            )
        except httpx.HTTPError as exc:
            raise BangumiError(f"连接 Bangumi 失败：{type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise BangumiError(f"获取 Bangumi 用户信息失败（HTTP {resp.status_code}）")
        data = resp.json()
        if not isinstance(data, dict):
            raise BangumiError("Bangumi 用户信息格式不对")
        return data

    async def finish_oauth(self, code: str, *, mode: str, local_user: str | None) -> dict[str, Any]:
        tok = await self.exchange_code(code)
        me = await self.fetch_me_with(str(tok.get("access_token") or ""))
        try:
            uid = int(me.get("id") or 0)
        except (TypeError, ValueError):
            uid = 0
        username = str(me.get("username") or "").strip()
        if uid <= 0 or not username:
            raise BangumiError("Bangumi 返回的用户信息不完整")
        if mode == "bind":
            self._apply_token(tok)
            self._data["account"] = {
                "user_id": uid,
                "username": username,
                "nickname": str(me.get("nickname") or username),
                "avatar": _me_avatar(me),
                "bound_at": now_str(),
                "local_user": local_user or "",
            }
            self._data["sync"]["last_error"] = ""
            self._flush()
            return {"mode": "bind", "user_id": uid, "username": username}
        acc = self._data.get("account") or {}
        if int(acc.get("user_id") or 0) != uid:
            raise BangumiError("该 Bangumi 账号未绑定本站")
        # 用 Bangumi 登录同样拿到 fresh token：更新令牌（修复授权失效后登录仍无法同步）
        self._apply_token(tok, previous=self._data.get("token") or {})
        self._data["sync"]["last_error"] = ""
        self._flush()
        return {"mode": "login", "user_id": uid, "local_user": str(acc.get("local_user") or "")}

    # ---------------------------------------------------------------- API 调用（带令牌续期）
    async def _ensure_token(self) -> str:
        tok = self._data.get("token") or {}
        if not tok.get("access_token"):
            raise BangumiError("尚未绑定 Bangumi")
        if tok.get("needs_reauth"):
            raise BangumiError("Bangumi 授权已失效，请重新绑定")
        if float(tok.get("expires_at") or 0) - time.time() < REFRESH_AHEAD:
            await self._refresh_token()
        return str((self._data.get("token") or {}).get("access_token") or "")

    async def _refresh_token(self, *, force: bool = False) -> None:
        # 单飞刷新：并发请求只发一次 refresh_token，避免令牌轮换后旧令牌覆盖新令牌
        async with self._refresh_lock:
            tok = self._data.get("token") or {}
            if (
                not force
                and tok.get("access_token")
                and not tok.get("needs_reauth")
                and float(tok.get("expires_at") or 0) - time.time() >= REFRESH_AHEAD
            ):
                return
            if not tok.get("refresh_token"):
                tok["needs_reauth"] = True
                tok["reauth_reason"] = "缺少 refresh_token"
                self._data["token"] = tok
                self._flush()
                raise BangumiError("Bangumi 授权已失效，请重新绑定")
            payload = {
                "grant_type": "refresh_token",
                "client_id": self._oauth_value("client_id"),
                "client_secret": self._oauth_value("client_secret"),
                "refresh_token": str(tok.get("refresh_token") or ""),
                "redirect_uri": self.redirect_uri(),
            }
            try:
                resp = await self._client().post(TOKEN_URL, data=payload, headers={"Accept": "application/json"})
            except (httpx.HTTPError, OSError) as exc:
                # 网络/限流失败不应误判为授权失效；保留旧令牌等待下次按需重试
                cause = exc.__cause__ or exc
                text = str(cause).strip()
                detail = f"{type(cause).__name__}: {text}" if text else type(cause).__name__
                raise BangumiError(f"刷新 Bangumi 令牌失败：{detail[:160]}") from exc
            data: Any = None
            try:
                data = resp.json()
            except ValueError:
                data = None
            if resp.status_code >= 400 or not isinstance(data, dict) or not data.get("access_token"):
                if resp.status_code in (400, 401, 403):
                    tok["needs_reauth"] = True
                    tok["reauth_reason"] = f"刷新令牌失败（HTTP {resp.status_code}）"
                    self._data["token"] = tok
                    self._flush()
                raise BangumiError("Bangumi 授权已失效，请重新绑定" if resp.status_code in (400, 401, 403)
                                   else f"刷新 Bangumi 令牌失败（HTTP {resp.status_code}）")
            self._apply_token(data, previous=tok)
            self._flush()
            self.log.info("Bangumi 令牌已自动续期")

    async def _api(self, method: str, path: str, *, json_body: Any = None, params: dict[str, Any] | None = None) -> httpx.Response:
        token = await self._ensure_token()
        last_exc: Exception | None = None
        # 401 时只强制刷新并重试一次
        for attempt in range(2):
            try:
                resp = await self._client().request(
                    method,
                    API_BASE + path,
                    json_body=json_body,
                    params=params,
                    headers={"Authorization": "Bearer " + token},
                    # 带鉴权的 Bangumi 数据不读取共享 HTTP 缓存：缓存 key 不含 Authorization，
                    # 且 48 小时缓存会让远端收藏变更与令牌用户信息滞后。
                    use_cache=False,
                )
            except (httpx.HTTPError, OSError) as exc:
                last_exc = exc
                cause = exc.__cause__ or exc
                text = str(cause).strip()
                detail = f"{type(cause).__name__}: {text}" if text else type(cause).__name__
                raise BangumiError(f"连接 Bangumi 失败：{detail[:160]}") from exc
            if resp.status_code == 401 and attempt == 0:
                try:
                    await self._refresh_token(force=True)
                    token = str((self._data.get("token") or {}).get("access_token") or "")
                    continue
                except BangumiError:
                    pass
            if resp.status_code == 401:
                tok = self._data["token"]
                tok["needs_reauth"] = True
                tok["reauth_reason"] = "API 返回 401"
                self._flush()
                raise BangumiError("Bangumi 授权已失效，请重新绑定")
            return resp
        raise BangumiError(f"连接 Bangumi 失败：{type(last_exc).__name__ if last_exc else '未知错误'}")

    @staticmethod
    def _err_text(resp: httpx.Response) -> str:
        try:
            data = resp.json()
            if isinstance(data, dict):
                parts = [str(data.get(k) or "").strip() for k in ("title", "description")]
                text = " ".join(p for p in parts if p)
                if text:
                    return f"HTTP {resp.status_code}：{text[:160]}"
        except ValueError:
            pass
        return f"HTTP {resp.status_code}"

    # ---------------------------------------------------------------- 收藏数据
    def _row(self, bgm: int, rec: dict[str, Any]) -> dict[str, Any]:
        rate = int(rec.get("rate") or 0)
        synced = rec.get("synced_type") == rec.get("type") and int(rec.get("synced_rate") or 0) == rate
        if not self.is_bound():
            state = "local"
        else:
            state = "synced" if synced else "pending"
        return {
            "bgm": bgm,
            "type": rec.get("type"),
            "rate": rate,
            "title": rec.get("title") or "",
            "name_cn": rec.get("name_cn") or "",
            "poster": rec.get("poster") or "",
            "updated_at": rec.get("updated_at") or "",
            "changed_at": rec.get("changed_at") or "",
            "sync_state": state,
        }

    def _apply_collection_posters(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """收藏封面开关开启时，用统一图片解析器覆盖列表/详情中的海报。"""
        if not rows:
            return rows
        fn = getattr(self.engine, "collection_posters", None)
        if not callable(fn):
            return rows
        try:
            mapping = fn([(int(r["bgm"]), str(r.get("poster") or "")) for r in rows if r.get("bgm") is not None])
        except Exception as exc:  # noqa: BLE001
            self.log.warning("解析收藏封面失败：%s", exc)
            return rows
        if not isinstance(mapping, dict) or not mapping:
            return rows
        for row in rows:
            poster = mapping.get(row.get("bgm"))
            if isinstance(poster, str) and poster:
                row["poster"] = poster
        return rows

    def list_collections(self, type_filter: int | None = None) -> dict[str, Any]:
        counts = {str(t): 0 for t in TYPE_LABELS}
        items: list[dict[str, Any]] = []
        for key, rec in (self._data.get("collections") or {}).items():
            t = rec.get("type")
            if t in TYPE_LABELS:
                counts[str(t)] += 1
            if type_filter and t != type_filter:
                continue
            try:
                bgm = int(key)
            except (TypeError, ValueError):
                continue
            items.append(self._row(bgm, rec))
        items.sort(key=lambda x: (str(x.get("changed_at") or ""), x["bgm"]), reverse=True)
        self._apply_collection_posters(items)
        return {"items": items, "counts": counts}

    def collection_status_map(self) -> dict[str, Any]:
        """首页卡片用的轻量收藏状态映射：只含 bgm -> type/rate，不含封面标题。"""
        items: dict[str, dict[str, int]] = {}
        for key, rec in (self._data.get("collections") or {}).items():
            if not isinstance(rec, dict):
                continue
            try:
                bgm = int(key)
            except (TypeError, ValueError):
                continue
            t = rec.get("type")
            if t in TYPE_LABELS:
                items[str(bgm)] = {"type": int(t), "rate": int(rec.get("rate") or 0)}
        return {"items": items}

    def get_collection(self, bgm: int) -> dict[str, Any]:
        rec = (self._data.get("collections") or {}).get(str(bgm))
        item = self._row(bgm, rec) if rec else None
        if item:
            self._apply_collection_posters([item])
        return {"item": item, "bound": self.is_bound()}

    def _meta_summary(self, bgm: int) -> tuple[str, str, str]:
        meta = self.engine._read_meta_file(bgm) or {}
        title = str(meta.get("name") or "")
        name_cn = str(meta.get("name_cn") or "")
        poster = ""
        simg = ((meta.get("subject") or {}).get("images") or {}) if isinstance(meta.get("subject"), dict) else {}
        for k in ("large", "medium", "common"):
            if simg.get(k):
                poster = str(simg[k])
                break
        return title, name_cn, poster

    def _sanitize_outbox(self) -> bool:
        """清理 outbox 中 Bangumi API 不接受的类型（尤其是取消收藏 type=0）。

        Bangumi v0 的 SubjectCollection 只允许 1-5，POST type=0 会返回 HTTP 400
        JSON Unmarshal error；取消收藏没有对应 API，只能记录本地待取消标记，等用户在
        bgm.tv 网页取消后由 pull 自动清理。
        """
        outbox = self._data.get("outbox")
        if not isinstance(outbox, dict):
            self._data["outbox"] = {}
            return False
        pending = self._data.setdefault("uncollect_pending", {})
        changed = False
        for key in list(outbox.keys()):
            item = outbox.get(key)
            if not isinstance(item, dict):
                outbox.pop(key, None)
                changed = True
                continue
            try:
                typ = int(item.get("type")) if item.get("type") is not None else None
            except (TypeError, ValueError):
                typ = None
            if typ in TYPE_LABELS:
                continue
            outbox.pop(key, None)
            if typ == 0:
                pending.setdefault(str(key), {
                    "since": float(item.get("since") or time.time()),
                    "reason": "Bangumi API 不支持取消条目收藏",
                })
            changed = True
        if changed:
            last_err = str((self._data.get("sync") or {}).get("last_error") or "")
            if "collection.SubjectCollection" in last_err or "Unmarshal type error" in last_err or "invalid type" in last_err:
                self._data["sync"]["last_error"] = ""
            self._flush()
        return changed

    async def set_collection(self, bgm: int, *, type: int | None = None, rate: int | None = None) -> dict[str, Any]:
        """本站修改收藏状态/评分：先写本地 → 推 Bangumi → 按需触发追番/弃番动作。"""
        try:
            bgm = int(bgm)
        except (TypeError, ValueError) as exc:
            raise BangumiError("bgm 不合法") from exc
        if bgm <= 0:
            raise BangumiError("bgm 不合法")
        if type is not None:
            if isinstance(type, bool) or type not in (0, *TYPE_LABELS):
                raise BangumiError("收藏状态只能是 0-5（0 为取消收藏）")
        if rate is not None:
            if isinstance(rate, bool) or not isinstance(rate, int) or rate < 0 or rate > 10:
                raise BangumiError("评分只能是 0-10 的整数")
        now = time.time()
        stamp = now_str(now)
        async with self._lock:
            cols = self._data["collections"]
            old = dict(cols.get(str(bgm)) or {})
            prev_type = old.get("type")
            new_type = int(type) if type is not None else prev_type
            if new_type is None:
                raise BangumiError("请先选择收藏状态")
            if new_type == 0:
                new_rate = 0
                rec = None
                cols.pop(str(bgm), None)
            else:
                new_rate = int(rate) if rate is not None else int(old.get("rate") or 0)
                rec = dict(old)
                if not rec.get("title") and not rec.get("name_cn"):
                    t, nc, p = self._meta_summary(bgm)
                    rec["title"] = t
                    rec["name_cn"] = nc
                    rec["poster"] = p
                rec.update({
                    "type": new_type,
                    "rate": new_rate,
                    "updated_at": stamp,
                    "changed_at": stamp,
                    "src": "local",
                })
                cols[str(bgm)] = rec
            bound = self.is_bound()
            pending_uncollect = self._data.setdefault("uncollect_pending", {})
            if bound:
                if new_type == 0:
                    self._data["outbox"].pop(str(bgm), None)
                    pending_uncollect[str(bgm)] = {
                        "since": now,
                        "reason": "Bangumi API 不支持取消条目收藏",
                    }
                else:
                    self._data["outbox"][str(bgm)] = {"type": new_type, "rate": new_rate, "since": now}
                    pending_uncollect.pop(str(bgm), None)
            self._flush()
            row = self._row(bgm, self._data["collections"].get(str(bgm))) if rec else None
        pushed = False
        push_error: str | None = None
        if bound:
            if new_type == 0:
                pushed, push_error = False, "Bangumi API 不支持取消条目收藏，请到 bgm.tv 网页手动取消（本地已取消收藏）"
            else:
                pushed, push_error = await self._push_one(bgm)
            async with self._lock:
                cur = self._data["collections"].get(str(bgm))
                row = self._row(bgm, cur) if cur else None
        action = None
        if new_type != 0 and (prev_type is None or int(prev_type) != new_type):
            action = await self._maybe_auto(bgm, new_type, prev_type, at=now, trigger="local")
        if row:
            self._apply_collection_posters([row])
        return {"item": row, "pushed": pushed, "push_error": push_error, "action": action}

    # ---------------------------------------------------------------- 推送
    async def _push_one(self, bgm: int) -> tuple[bool, str | None]:
        if not self.is_bound():
            return False, None
        self._sanitize_outbox()
        key = str(bgm)
        item = (self._data.get("outbox") or {}).get(key)
        if not item:
            return True, None
        if (self._data.get("token") or {}).get("needs_reauth"):
            return False, "Bangumi 授权已失效，请重新绑定"
        try:
            item_type = int(item.get("type")) if item.get("type") is not None else None
        except (TypeError, ValueError):
            item_type = None
        if item_type not in TYPE_LABELS:
            async with self._lock:
                self._data["outbox"].pop(key, None)
                if item_type == 0:
                    self._data.setdefault("uncollect_pending", {})[key] = {
                        "since": float(item.get("since") or time.time()),
                        "reason": "Bangumi API 不支持取消条目收藏",
                    }
                self._flush()
            return False, None
        body: dict[str, Any] = {}
        if item.get("type") is not None:
            body["type"] = item_type
        if item.get("rate") is not None:
            body["rate"] = int(item["rate"])
        try:
            resp = await self._api("POST", f"/v0/users/-/collections/{bgm}", json_body=body)
        except BangumiError as exc:
            self._set_sync_error(str(exc))
            return False, str(exc)
        if resp.status_code >= 400:
            msg = self._err_text(resp)
            self._set_sync_error(msg)
            return False, msg
        async with self._lock:
            outbox = self._data["outbox"]
            cur = outbox.get(key)
            if cur is item:
                outbox.pop(key, None)
            rec = self._data["collections"].get(key)
            if rec is not None:
                rec["synced_type"] = item.get("type")
                rec["synced_rate"] = item.get("rate")
                if rec.get("type") == item.get("type") and int(rec.get("rate") or 0) == int(item.get("rate") or 0):
                    rec["updated_at"] = now_str()
            self._data["sync"]["last_push_at"] = now_str()
            self._data["sync"]["last_error"] = ""
            self._flush()
            row = self._row(bgm, rec) if rec else None
        return True, None

    def _set_sync_error(self, msg: str) -> None:
        self._data["sync"]["last_error"] = str(msg or "")[:240]
        self._flush()

    async def sync_outbox(self) -> tuple[int, int]:
        async with self._sync_lock:
            return await self._sync_outbox_impl()

    async def _sync_outbox_impl(self) -> tuple[int, int]:
        self._sanitize_outbox()
        keys = list((self._data.get("outbox") or {}).keys())
        ok = 0
        for key in keys:
            try:
                bgm = int(key)
            except (TypeError, ValueError):
                continue
            pushed, err = await self._push_one(bgm)
            if pushed:
                ok += 1
            elif err and ("连接 Bangumi 失败" in err or "熔断" in err):
                # 上游不可达时结束本轮，剩余条目留待后台退避后继续
                break
        return ok, len(keys)

    # ---------------------------------------------------------------- 拉取
    async def pull(self) -> dict[str, Any]:
        if not self.is_bound():
            return {"ok": False, "message": "尚未绑定 Bangumi"}
        async with self._pull_lock:
            res = await self._pull_impl()
        if res.get("ok"):
            self._pull_failures = 0
            self._next_pull_at = 0.0
        else:
            self._pull_failures += 1
            base = min(PULL_FAILURE_MAX, PULL_FAILURE_BASE * (2 ** (self._pull_failures - 1)))
            delay = base * random.uniform(0.9, 1.15)
            self._next_pull_at = time.time() + delay
            res["retry_in"] = int(delay)
        return res

    async def _pull_impl(self) -> dict[str, Any]:
        if not self.is_bound():
            return {"ok": False, "message": "尚未绑定 Bangumi"}
        if (self._data.get("token") or {}).get("needs_reauth"):
            return {"ok": False, "message": "Bangumi 授权已失效，请重新绑定"}
        username = str((self._data.get("account") or {}).get("username") or "").strip()
        if not username:
            return {"ok": False, "message": "缺少 Bangumi 用户名"}
        self._sanitize_outbox()
        rows: list[dict[str, Any]] = []
        offset = 0
        limit = PULL_LIMIT
        while offset < 2000:
            try:
                resp = await self._api(
                    "GET",
                    f"/v0/users/{quote(username)}/collections",
                    params={"subject_type": 2, "limit": limit, "offset": offset},
                )
            except BangumiError as exc:
                self._set_sync_error(str(exc))
                return {"ok": False, "message": str(exc)}
            if resp.status_code >= 400:
                msg = self._err_text(resp)
                self._set_sync_error(msg)
                return {"ok": False, "message": msg}
            try:
                data = resp.json() or {}
            except ValueError:
                data = {}
            batch = data.get("data") if isinstance(data, dict) else None
            if not isinstance(batch, list):
                batch = []
            rows.extend(x for x in batch if isinstance(x, dict))
            total = int(data.get("total") or 0) if isinstance(data, dict) else 0
            offset += len(batch)
            if not batch or offset >= total:
                break
        now = time.time()
        stamp = now_str(now)
        first = not self._data["sync"].get("last_pull_at")
        transitions: list[dict[str, Any]] = []
        changed_keys: set[str] = set()
        rate_changed = 0
        async with self._lock:
            cols = self._data["collections"]
            outbox = self._data["outbox"]
            pending_uncollect = self._data.setdefault("uncollect_pending", {})
            seen: set[str] = set()
            for it in rows:
                try:
                    sid = int(it.get("subject_id") or 0)
                except (TypeError, ValueError):
                    continue
                if sid <= 0:
                    continue
                rtype = it.get("type")
                if rtype not in TYPE_LABELS:
                    continue
                try:
                    rrate = int(it.get("rate") or 0)
                except (TypeError, ValueError):
                    rrate = 0
                key = str(sid)
                seen.add(key)
                if key in pending_uncollect:
                    # 本地已取消但 Bangumi 远端仍存在：保持本地移除，不把远端重新写回
                    cols.pop(key, None)
                    continue
                subj = it.get("subject") if isinstance(it.get("subject"), dict) else {}
                t, nc, poster = self._meta_summary(sid)
                rec = dict(cols.get(key) or {})
                if t:
                    rec["title"] = t
                elif subj.get("name"):
                    rec["title"] = str(subj.get("name"))
                else:
                    rec.setdefault("title", str(sid))
                if nc:
                    rec["name_cn"] = nc
                elif subj.get("name_cn"):
                    rec["name_cn"] = str(subj.get("name_cn"))
                else:
                    rec.setdefault("name_cn", "")
                rec["poster"] = poster or rec.get("poster") or _subject_poster(subj)
                if key in outbox:
                    rec.setdefault("type", rtype)
                    rec.setdefault("rate", rrate)
                    rec.setdefault("changed_at", stamp)
                    cols[key] = rec
                    continue
                prev_type = rec.get("type")
                prev_rate = int(rec.get("rate") or 0)
                rec["type"] = rtype
                rec["rate"] = rrate
                rec["synced_type"] = rtype
                rec["synced_rate"] = rrate
                rec["updated_at"] = str(it.get("updated_at") or rec.get("updated_at") or stamp)
                if prev_type is None or prev_type != rtype or prev_rate != rrate:
                    rec["src"] = "bangumi"
                    rec["changed_at"] = stamp
                # changed 统计收藏状态变化、评分变化与新增（首次基线只入库不计变化）
                if prev_type is not None:
                    if prev_type != rtype or prev_rate != rrate:
                        changed_keys.add(key)
                    if prev_rate != rrate:
                        rate_changed += 1
                elif not first:
                    changed_keys.add(key)
                if prev_type is not None and prev_type != rtype:
                    transitions.append({
                        "bgm": sid, "from": prev_type, "to": rtype, "at": now,
                        "title": rec.get("name_cn") or rec.get("title") or str(sid),
                    })
                elif prev_type is None and not first:
                    transitions.append({
                        "bgm": sid, "from": None, "to": rtype, "at": now,
                        "title": rec.get("name_cn") or rec.get("title") or str(sid),
                    })
                cols[key] = rec
            # 远端已不存在（用户已在 bgm.tv 取消）→ 清理本地待取消标记
            for key in list(pending_uncollect.keys()):
                if key not in seen:
                    pending_uncollect.pop(key, None)
            # 绑定前本地已有、远端还没有的收藏 → 进 outbox 推上去
            if self.is_bound():
                for key, rec in cols.items():
                    if key in seen or key in outbox:
                        continue
                    if rec.get("synced_type") is None and rec.get("type") in TYPE_LABELS:
                        outbox[key] = {"type": rec.get("type"), "rate": int(rec.get("rate") or 0), "since": now}
            self._data["sync"]["last_pull_at"] = stamp
            self._data["sync"]["pulled_total"] = len(rows)
            self._data["sync"]["last_error"] = ""
            self._flush()
        pushed: list[int] = []
        if outbox_keys := list((self._data.get("outbox") or {}).keys()):
            for key in outbox_keys:
                try:
                    ok, _err = await self._push_one(int(key))
                except (TypeError, ValueError):
                    continue
                if ok:
                    pushed.append(int(key))
        actions: list[dict[str, Any]] = []
        if first:
            # 首次拉取：基线只入库；只有显式勾选 baseline_apply 才按当前状态执行一次动作
            if self._data["settings"].get("baseline_apply") and self._auto_active(now):
                for key in seen:
                    rec = (self._data.get("collections") or {}).get(key)
                    if not rec or rec.get("type") not in TYPE_LABELS:
                        continue
                    res = await self._maybe_auto(int(key), int(rec["type"]), None, at=now, trigger="baseline")
                    if res:
                        actions.append({"bgm": int(key), **res})
        else:
            for tr in transitions:
                res = await self._maybe_auto(tr["bgm"], tr["to"], tr["from"], at=tr["at"], trigger="remote")
                if res:
                    actions.append({"bgm": tr["bgm"], **res})
        return {"ok": True, "pulled": len(rows), "changed": len(changed_keys), "rate_changed": rate_changed,
                "first": first, "pushed": len(pushed), "actions": actions}

    # ---------------------------------------------------------------- 自动化动作
    async def _maybe_auto(self, bgm: int, to_type: int, from_type: int | None, *, at: float, trigger: str) -> dict[str, Any] | None:
        if not self._auto_active():
            return None
        boundary = self._auto_boundary()
        if boundary is not None and at < boundary:
            return None
        key = TYPE_TO_KEY.get(int(to_type))
        if not key:
            return None
        action = str((self._data["settings"].get("actions") or {}).get(key) or "none")
        if action == "none":
            return None
        if from_type is not None and int(from_type) == int(to_type):
            return None
        rec = (self._data.get("collections") or {}).get(str(bgm)) or {}
        title = str(rec.get("name_cn") or rec.get("title") or bgm)
        result: dict[str, Any] = {"ok": False, "action": action, "message": ""}
        try:
            if action == "scope":
                await self.engine.push_scope(bgm)
                result = {"ok": True, "action": action, "message": "已加入追番范围"}
            elif action == "subscribe":
                r = await self.engine.bangumi_follow(bgm)
                if r.get("action") == "pending":
                    result = {"ok": False, "action": action, "message": r.get("message") or "等待元数据后自动订阅", "pending": True}
                    async with self._lock:
                        items = [x for x in (self._data.get("pending_follow") or []) if int(x.get("bgm") or 0) != bgm]
                        items.append({"bgm": bgm, "since": time.time(), "title": title,
                                      "reason": r.get("message") or "等待元数据就绪后自动订阅"})
                        self._data["pending_follow"] = items
                        self._flush()
                else:
                    result = {"ok": bool(r.get("ok")), "action": action, "message": r.get("message") or ("已订阅并开始追新" if r.get("ok") else "订阅失败")}
            elif action in ("pause", "stop", "drop"):
                r = await self.engine.bgm_set_subscription_state(bgm, action)
                if action == "drop":
                    await self.engine.remove_scope(bgm)
                msg = {"pause": "已暂停追新", "stop": "已停止追新", "drop": "已弃番（停用订阅并移出追番范围）"}[action]
                if int(r.get("count") or 0) == 0:
                    if action == "drop":
                        msg = "已弃番（当前没有该番的订阅，已移出追番范围）"
                    elif action == "pause":
                        msg = "未暂停（当前没有该番的进行中订阅）"
                    else:
                        msg = "未停止（当前没有该番的订阅）"
                result = {"ok": True, "action": action, "message": msg}
            else:
                result = {"ok": False, "action": action, "message": "未知动作"}
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "action": action, "message": str(exc)[:200] or type(exc).__name__}
        async with self._lock:
            self._data["last_auto"][str(bgm)] = {"type": int(to_type), "action": action, "at": now_str()}
            log = list(self._data.get("actions_log") or [])
            log.append({
                "at": now_str(),
                "bgm": bgm,
                "title": title,
                "from": from_type,
                "to": int(to_type),
                "action": action,
                "ok": bool(result.get("ok")),
                "message": result.get("message") or "",
                "trigger": trigger,
            })
            self._data["actions_log"] = log[-50:]
            self._flush()
        self.log.info("Bangumi 自动化：%s（%s→%s）动作=%s ok=%s %s", title, from_type, to_type, action, result.get("ok"), result.get("message"))
        return result

    async def _retry_pending(self) -> None:
        pending = list(self._data.get("pending_follow") or [])
        if not pending:
            return
        now = time.time()
        remain: list[dict[str, Any]] = []
        for item in pending:
            try:
                bgm = int(item.get("bgm") or 0)
                since = float(item.get("since") or 0)
            except (TypeError, ValueError):
                continue
            if bgm <= 0:
                continue
            if now - since > PENDING_FOLLOW_TTL:
                continue
            if self.engine._read_meta_file(bgm) is None:
                remain.append(item)
                continue
            try:
                r = await self.engine.bangumi_follow(bgm)
            except Exception as exc:  # noqa: BLE001
                r = {"ok": False, "action": "error", "message": str(exc)[:200]}
            if r.get("action") == "pending":
                remain.append(item)
                continue
            rec_col = (self._data.get("collections") or {}).get(str(bgm)) or {}
            title = str(rec_col.get("name_cn") or rec_col.get("title") or item.get("title") or bgm)
            async with self._lock:
                log = list(self._data.get("actions_log") or [])
                log.append({
                    "at": now_str(), "bgm": bgm, "title": title, "from": None,
                    "to": int((self._data["collections"].get(str(bgm)) or {}).get("type") or 0),
                    "action": "subscribe", "ok": bool(r.get("ok")), "message": r.get("message") or "",
                    "trigger": "pending",
                })
                self._data["actions_log"] = log[-50:]
        async with self._lock:
            self._data["pending_follow"] = remain
            self._flush()

    # ---------------------------------------------------------------- 状态快照
    def snapshot(self) -> dict[str, Any]:
        acc = self._data.get("account") or {}
        tok = self._data.get("token") or {}
        bound = self.is_bound()
        user = None
        if acc.get("user_id"):
            user = {
                "user_id": acc.get("user_id"),
                "username": acc.get("username"),
                "nickname": acc.get("nickname") or acc.get("username"),
                "avatar": acc.get("avatar") or "",
                "bound_at": acc.get("bound_at") or "",
            }
        pending_items = []
        for x in (self._data.get("pending_follow") or []):
            try:
                bgm_id = int(x.get("bgm") or 0)
            except (TypeError, ValueError):
                continue
            if bgm_id <= 0:
                continue
            rec = (self._data.get("collections") or {}).get(str(bgm_id)) or {}
            try:
                since_ts = float(x.get("since") or 0)
            except (TypeError, ValueError):
                since_ts = 0.0
            pending_items.append({
                "bgm": bgm_id,
                "title": str(x.get("title") or rec.get("name_cn") or rec.get("title") or f"#{bgm_id}"),
                "since": now_str(since_ts) if since_ts else "",
                "reason": str(x.get("reason") or "等待元数据就绪后自动订阅"),
            })
        return {
            "configured": self.oauth_configured(),
            "bound": bound,
            "user": user,
            "token": {
                "expires_at": now_str(float(tok["expires_at"])) if tok.get("expires_at") else "",
                "needs_reauth": bool(tok.get("needs_reauth")),
                "reauth_reason": tok.get("reauth_reason") or "",
            },
            "settings": self.public_settings(),
            "sync": {
                "last_pull_at": self._data["sync"].get("last_pull_at"),
                "last_push_at": self._data["sync"].get("last_push_at"),
                "last_error": self._data["sync"].get("last_error") or "",
                "outbox": len(self._data.get("outbox") or {}),
                "pulled_total": self._data["sync"].get("pulled_total") or 0,
            },
            "actions_log": list(reversed((self._data.get("actions_log") or [])[-20:])),
            "pending_follow": [int(x.get("bgm") or 0) for x in (self._data.get("pending_follow") or [])],
            "pending_follow_items": pending_items,
        }

    def public_status(self) -> dict[str, Any]:
        acc = self._data.get("account") or {}
        user = None
        if acc.get("user_id"):
            user = {
                "username": acc.get("username") or "",
                "nickname": acc.get("nickname") or acc.get("username") or "",
                "avatar": acc.get("avatar") or "",
            }
        bound = self.is_bound()
        return {
            "configured": self.oauth_configured(),
            "bound": bound,
            "login_enabled": self.oauth_configured() and bound,
            "user": user,
        }

    # ---------------------------------------------------------------- 后台 worker
    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._worker())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None
        if self._http is not None and not self._http.is_closed:
            await self._http.aclose()
            self._http = None

    async def _worker(self) -> None:
        await asyncio.sleep(8)
        while True:
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.log.warning("Bangumi 后台任务出错：%s", exc)
            await asyncio.sleep(30)

    async def _tick(self) -> None:
        now = time.time()
        s = self._data["settings"]
        if s.get("auto_mode") == "scheduled":
            since = parse_dt(s.get("auto_since"))
            if since is not None and now >= since and not s.get("activated_at"):
                s["activated_at"] = now_str(since)
                self._flush()
                self.log.info("Bangumi 定时自动化已生效（生效时间 %s）", s.get("auto_since"))
        if not self.is_bound():
            return
        if (self._data.get("token") or {}).get("needs_reauth"):
            return
        self._sanitize_outbox()
        if self._data.get("outbox"):
            await self.sync_outbox()
        if self._data.get("pending_follow"):
            await self._retry_pending()
        last_pull = parse_dt(self._data["sync"].get("last_pull_at")) or 0.0
        if (
            now - last_pull >= PULL_INTERVAL
            and now - self._last_pull_try >= 60
            and now >= self._next_pull_at
        ):
            self._last_pull_try = now
            res = await self.pull()
            if not res.get("ok"):
                self.log.warning(
                    "Bangumi 拉取失败（第 %d 次，%ss 后重试）：%s",
                    self._pull_failures, res.get("retry_in", 0), res.get("message"),
                )