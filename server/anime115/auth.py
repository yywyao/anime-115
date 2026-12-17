"""anime115 账号系统：用户（bcrypt cost 12）+ 服务端会话（只存 token 的 sha256）。

存储（paths.ACCOUNT_DIR，目录 0700 / 文件 0600）：
- users.json    {"users": [{"username", "password_hash", "created_at", "updated_at"}]}
- sessions.json {"sessions": {"<sha256(token)>": {"user", "created", "last_renew", "expires"}}}

Cookie 由 server.py 设置：anime115_session，HttpOnly + Secure + SameSite=Lax，
30 天过期，使用中滑动续期。
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from pathlib import Path

SESSION_TTL = 30 * 24 * 3600
_RENEW_GAP = 3600

_lock = threading.RLock()
_dir: Path | None = None
_dummy_hash: str | None = None


def init(state_dir) -> None:
    global _dir
    _dir = Path(state_dir)
    _dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(_dir, 0o700)
    except OSError:
        pass


def _need_dir() -> Path:
    if _dir is None:
        raise RuntimeError("auth.init() 未调用")
    return _dir


def _users_path() -> Path:
    return _need_dir() / "users.json"


def _sessions_path() -> Path:
    return _need_dir() / "sessions.json"


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


# ---------------------------------------------------------------- 用户
def _load_users() -> list[dict]:
    return [u for u in (_read_json(_users_path()).get("users") or []) if isinstance(u, dict)]


def need_setup() -> bool:
    with _lock:
        return len(_load_users()) == 0


def first_username() -> str:
    with _lock:
        users = _load_users()
        return str(users[0].get("username") or "") if users else ""


def validate_password(password) -> str:
    pwd = str(password if password is not None else "")
    if len(pwd) < 4:
        raise ValueError("密码最低 4 位")
    if len(pwd) > 128:
        raise ValueError("密码最长 128 位")
    if not pwd.strip():
        raise ValueError("密码不能全为空白")
    return pwd


def validate(username, password) -> tuple[str, str]:
    """账号校验规则（前端 LoginPage 同款提示）。"""
    user = str(username if username is not None else "").strip()
    if len(user) < 4:
        raise ValueError("用户名最低 4 位")
    if len(user) > 64:
        raise ValueError("用户名最长 64 位")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in user):
        raise ValueError("用户名不能包含控制字符")
    return user, validate_password(password)


def hash_password(pwd: str) -> str:
    import bcrypt

    return bcrypt.hashpw(pwd.encode("utf-8")[:72], bcrypt.gensalt(rounds=12)).decode("utf-8")


def verify_password(pwd: str, hashed: str) -> bool:
    import bcrypt

    try:
        return bcrypt.checkpw(pwd.encode("utf-8")[:72], hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def _burn(password: str) -> None:
    """用户不存在时也做一次等价耗时的 bcrypt 校验，避免用户名枚举。"""
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = hash_password(secrets.token_urlsafe(16))
    verify_password(password, _dummy_hash)


def verify_login(username: str, password: str) -> tuple[bool, str]:
    user = str(username or "").strip()
    with _lock:
        users = _load_users()
    target = None
    for u in users:
        if str(u.get("username") or "") == user:
            target = u
            break
    if target is None:
        _burn(str(password or ""))
        return False, ""
    if not verify_password(str(password or ""), str(target.get("password_hash") or "")):
        return False, ""
    return True, user


def create_user(username, password, *, replace: bool = False) -> str:
    user, pwd = validate(username, password)
    with _lock:
        users = _load_users()
        if users and not replace:
            raise ValueError("已完成初始化")
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        users = [
            {
                "username": user,
                "password_hash": hash_password(pwd),
                "created_at": now,
                "updated_at": now,
            }
        ]
        _write_json(_users_path(), {"users": users})
    return user


# ---------------------------------------------------------------- 会话
def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _load_sessions() -> dict:
    data = _read_json(_sessions_path()).get("sessions") or {}
    return data if isinstance(data, dict) else {}


def create_session(user: str) -> str:
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with _lock:
        sess = _load_sessions()
        sess = {k: v for k, v in sess.items() if isinstance(v, dict) and int(v.get("expires") or 0) > now}
        sess[_token_hash(token)] = {
            "user": user,
            "created": now,
            "last_renew": now,
            "expires": now + SESSION_TTL,
        }
        _write_json(_sessions_path(), {"sessions": sess})
    return token


def get_session_user(token: str) -> str | None:
    if not token:
        return None
    key = _token_hash(token)
    now = int(time.time())
    with _lock:
        sess = _load_sessions()
        rec = sess.get(key)
        if not isinstance(rec, dict):
            return None
        if int(rec.get("expires") or 0) <= now:
            sess.pop(key, None)
            _write_json(_sessions_path(), {"sessions": sess})
            return None
        if now - int(rec.get("last_renew") or 0) > _RENEW_GAP:
            rec["last_renew"] = now
            rec["expires"] = now + SESSION_TTL
            sess[key] = rec
            _write_json(_sessions_path(), {"sessions": sess})
        return str(rec.get("user") or "") or None


def revoke_session(token: str) -> None:
    if not token:
        return
    key = _token_hash(token)
    with _lock:
        sess = _load_sessions()
        if key in sess:
            sess.pop(key, None)
            _write_json(_sessions_path(), {"sessions": sess})


def change_password(username: str, old_password: str, new_password: str, *, keep_token: str | None = None) -> int:
    """凭原密码修改密码：保留当前会话，吊销该用户其它会话，返回吊销数量。"""
    user = str(username or "").strip()
    old = str(old_password if old_password is not None else "")
    with _lock:
        users = _load_users()
        target = next((u for u in users if str(u.get("username") or "") == user), None)
        if target is None or not verify_password(old, str(target.get("password_hash") or "")):
            raise ValueError("原密码不正确")
        new = validate_password(new_password)
        if new == old:
            raise ValueError("新密码不能与原密码相同")
        target["password_hash"] = hash_password(new)
        target["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _write_json(_users_path(), {"users": users})
        keep_key = _token_hash(keep_token) if keep_token else None
        sess = _load_sessions()
        kept: dict = {}
        revoked = 0
        for key, rec in sess.items():
            if isinstance(rec, dict) and str(rec.get("user") or "") == user and key != keep_key:
                revoked += 1
                continue
            kept[key] = rec
        if revoked:
            _write_json(_sessions_path(), {"sessions": kept})
        return revoked


def list_users() -> list[dict]:
    """账号列表（不含哈希），供管理脚本展示。"""
    with _lock:
        return [
            {
                "username": str(u.get("username") or ""),
                "created_at": str(u.get("created_at") or ""),
                "updated_at": str(u.get("updated_at") or ""),
            }
            for u in _load_users()
        ]


def clear_sessions() -> int:
    """清空全部会话（使所有已登录设备失效），返回清理条数。"""
    with _lock:
        sess = _load_sessions()
        count = len(sess)
        _write_json(_sessions_path(), {"sessions": {}})
    return count