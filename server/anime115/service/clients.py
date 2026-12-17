"""外部服务客户端：115（直连校验）、alist / openlist（管理 + 云下载）。

全部使用 httpx.AsyncClient，调用方在 FastAPI 的异步上下文里直接 await。
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from typing import Any

import httpx

TIMEOUT = httpx.Timeout(30.0, connect=10.0)


class ServiceError(RuntimeError):
    """对外服务调用失败（消息可直接展示给用户）。"""


def normalize_cookie(raw: str) -> str:
    """校验并规范化 115 Cookie（至少需要 UID / CID / SEID）。"""
    if not isinstance(raw, str) or len(raw) > 16384:
        raise ServiceError("CK 格式不正确")
    text = re.sub(r"^Cookie:\s*", "", raw.strip(), flags=re.I)
    if any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise ServiceError("CK 里不能包含换行或控制字符")
    pairs: dict[str, str] = {}
    for part in text.split(";"):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            raise ServiceError("CK 格式不正确：缺少 = 号")
        key, value = part.split("=", 1)
        key, value = key.strip(), value.strip()
        if not key or not value or not re.fullmatch(r"[A-Za-z0-9_\-]+", key):
            raise ServiceError("CK 格式不正确：字段名或字段值为空")
        pairs[key] = value
    missing = [k for k in ("UID", "CID", "SEID") if not pairs.get(k)]
    if missing:
        raise ServiceError(f"CK 缺少必要字段：{', '.join(missing)}（请从浏览器整条复制）")
    if not re.fullmatch(r"\d+(?:_[A-Za-z0-9_\-]+)*", pairs["UID"]):
        raise ServiceError("CK 的 UID 格式不正确")
    return "; ".join(f"{k}={v}" for k, v in pairs.items())


def cookie_uid(cookie: str) -> str:
    m = re.search(r"(?:^|;\s*)UID=(\d+)", cookie)
    if not m:
        raise ServiceError("CK 里没有 UID")
    return m.group(1)


@dataclass
class Pan115:
    """115 直连：只用于 CK 校验与目录引导（其余操作都走 alist）。"""

    cookie: str

    async def _get(self, url: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
            resp = await client.get(
                url,
                headers={
                    "Cookie": self.cookie,
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
                    "Accept": "application/json, text/plain, */*",
                },
            )
        try:
            return resp.json()
        except Exception as exc:  # noqa: BLE001
            raise ServiceError(f"115 返回了非 JSON 内容（HTTP {resp.status_code}）") from exc

    async def _post(self, url: str, data: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
            resp = await client.post(
                url,
                data=data,
                headers={
                    "Cookie": self.cookie,
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
                },
            )
        try:
            return resp.json()
        except Exception as exc:  # noqa: BLE001
            raise ServiceError(f"115 返回了非 JSON 内容（HTTP {resp.status_code}）") from exc

    async def identity(self) -> dict[str, str]:
        data = await self._get("https://my.115.com/?ct=ajax&ac=nav")
        if not data.get("state"):
            code = str(data.get("errno") or data.get("errcode") or "")
            raise ServiceError(f"115 拒绝了这次 CK（errno={code or '未知'}），可能需要重新登录 115")
        body = data.get("data") or {}
        uid = str(body.get("user_id") or "")
        if not uid.isdigit():
            raise ServiceError("115 没有返回账号信息，CK 可能已失效")
        if uid != cookie_uid(self.cookie):
            raise ServiceError("CK 与 115 返回的账号不一致（UID 不匹配）")
        return {"uid": uid, "name": str(body.get("user_name") or uid)}

    async def list_dir(self, cid: str = "0") -> list[dict[str, Any]]:
        url = (
            "https://webapi.115.com/files?aid=1&cid={cid}&offset=0&limit=1000"
            "&show_dir=1&format=json&fc_mix=1&o=user_ptime&asc=0".format(cid=cid)
        )
        data = await self._get(url)
        if not data.get("state", True) and data.get("errno"):
            raise ServiceError(f"读取 115 目录失败（errno={data.get('errno')}）")
        return data.get("data") or []

    async def move_items(self, fids: list[str], target_cid: str) -> dict[str, Any]:
        """115 服务端移动（元数据搬移，不复制、不重传）。"""
        if not fids:
            return {"state": True}
        data = await self._post(
            "https://webapi.115.com/files/move",
            {"pid": str(target_cid), "fid": ",".join(str(f) for f in fids)},
        )
        if not data.get("state", False):
            raise ServiceError(f"115 移动文件失败：{data.get('error') or data.get('errno') or '未知原因'}")
        return data

    async def delete_items(self, fids: list[str]) -> dict[str, Any]:
        """115 服务端删除（进回收站）。"""
        if not fids:
            return {"state": True}
        data = await self._post(
            "https://webapi.115.com/rb/delete", {"fid[]": [str(f) for f in fids]}
        )
        if not data.get("state", False):
            raise ServiceError(f"115 删除失败：{data.get('error') or data.get('errno') or '未知原因'}")
        return data

    async def create_folder(self, pid: str, name: str) -> str:
        data = await self._post(
            "https://webapi.115.com/files/add", {"pid": str(pid), "cname": name}
        )
        cid = str(data.get("cid") or (data.get("data") or {}).get("cid") or "")
        if not cid.isdigit() or cid == "0":
            raise ServiceError(f"在 115 上创建目录 {name!r} 失败")
        return cid

    async def ensure_path(self, parts: list[str]) -> dict[str, Any]:
        """逐级确保目录存在，返回 {'cid': 末级目录ID, 'path': '/a/b'}。"""
        cid, walked = "0", []
        for part in parts:
            part = part.strip().strip("/")
            if not part or part == ".":
                continue
            items = await self.list_dir(cid)
            found = [
                it
                for it in items
                if not it.get("fid") and str(it.get("n") or it.get("name")) == part
            ]
            if len(found) > 1:
                raise ServiceError(f"115 上存在同名目录 {part!r}，请先手动清理")
            if found:
                cid = str(found[0].get("cid"))
            else:
                cid = await self.create_folder(cid, part)
            walked.append(part)
        return {"cid": cid, "path": "/" + "/".join(walked)}


class PanClient:
    """alist / openlist 通用客户端（OpenList 是 AList 的分支，接口一致）。"""

    def __init__(self, label: str, base_url: str, username: str, password: str) -> None:
        self.label = label
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self._token: str | None = None

    async def _request(
        self, method: str, path: str, *, json_body: Any = None, params: dict | None = None
    ) -> Any:
        headers = {"User-Agent": "anime115-console/1.0"}
        if self._token:
            headers["Authorization"] = self._token
        resp = None
        last_error: Exception | None = None
        # 到 115 的链路偶尔会 TLS 超时，重试两次再报错
        for attempt in range(3):
            try:
                async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
                    resp = await client.request(
                        method,
                        self.base_url + path,
                        json=json_body,
                        params=params,
                        headers=headers,
                    )
                break
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                last_error = exc
                if attempt < 2:
                    await asyncio.sleep(1.5 * (attempt + 1))
        if resp is None:
            raise ServiceError(f"{self.label}: 连接超时（已重试 3 次）{last_error}") from last_error
        if resp.status_code == 404:
            raise ServiceError(f"{self.label} 接口不存在：{path}")
        try:
            payload = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise ServiceError(f"{self.label} 返回了非 JSON 内容（HTTP {resp.status_code}）") from exc
        if payload.get("code") != 200:
            msg = payload.get("message") or payload.get("msg") or "未知错误"
            raise ServiceError(f"{self.label}: {msg}")
        return payload.get("data")

    async def login(self) -> None:
        data = await self._request(
            "POST",
            "/api/auth/login",
            json_body={"username": self.username, "password": self.password},
        )
        token = (data or {}).get("token")
        if not token:
            raise ServiceError(f"{self.label} 登录失败：没有拿到 token")
        self._token = token

    async def driver_names(self) -> list[str]:
        return await self._request("GET", "/api/admin/driver/names") or []

    async def storages(self) -> list[dict]:
        data = await self._request(
            "GET", "/api/admin/storage/list", params={"page": 1, "per_page": 200}
        )
        return (data or {}).get("content") or []

    async def create_storage(self, payload: dict) -> int:
        data = await self._request("POST", "/api/admin/storage/create", json_body=payload)
        sid = 0
        if isinstance(data, dict):
            sid = int(data.get("id") or 0)
        if not sid:
            for item in await self.storages():
                if item.get("mount_path") == payload["mount_path"]:
                    sid = int(item.get("id") or 0)
        if not sid:
            raise ServiceError(f"{self.label} 没有返回存储 ID")
        return sid

    async def update_storage(self, payload: dict) -> None:
        await self._request("POST", "/api/admin/storage/update", json_body=payload)

    async def delete_storage(self, sid: int) -> None:
        await self._request("POST", "/api/admin/storage/delete", params={"id": sid})

    async def fs_list(self, path: str) -> list[dict]:
        data = await self._request(
            "POST",
            "/api/fs/list",
            json_body={"path": path, "password": "", "page": 1, "per_page": 0, "refresh": True},
        )
        rows = (data or {}).get("content")
        if rows is None:
            raise ServiceError(f"{self.label}: 读取 {path} 失败")
        return rows

    async def fs_mkdir(self, path: str) -> None:
        await self._request("POST", "/api/fs/mkdir", json_body={"path": path})

    async def fs_rename(self, path: str, new_name: str) -> None:
        await self._request("POST", "/api/fs/rename", json_body={"path": path, "name": new_name})

    async def fs_move(self, src_dir: str, dst_dir: str, names: list[str]) -> None:
        await self._request(
            "POST", "/api/fs/move", json_body={"src_dir": src_dir, "dst_dir": dst_dir, "names": names}
        )

    async def fs_remove(self, directory: str, names: list[str]) -> None:
        await self._request("POST", "/api/fs/remove", json_body={"dir": directory, "names": names})

    async def add_offline(self, path: str, urls: list[str], tool: str) -> str:
        data = await self._request(
            "POST",
            "/api/fs/add_offline_download",
            json_body={
                "path": path,
                "urls": urls,
                "tool": tool,
                "delete_policy": "delete_never",
            },
        )
        tasks = (data or {}).get("tasks") or []
        if not tasks or not tasks[0].get("id"):
            raise ServiceError(f"{self.label}: 云下载任务没有返回任务 ID")
        return str(tasks[0]["id"])

    async def offline_tools(self) -> list[str]:
        try:
            data = await self._request("GET", "/api/admin/driver/info/offline_tools")
        except ServiceError:
            return []
        return data or []

    async def task_info(self, tid: str) -> dict:
        data = await self._request(
            "POST",
            "/api/admin/task/offline_download/info",
            params={"tid": tid},
        )
        return data or {}

    async def cancel_task(self, tid: str) -> None:
        await self._request(
            "POST", "/api/admin/task/offline_download/cancel", params={"tid": tid}
        )
