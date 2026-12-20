"""外部服务客户端：115（直连校验）、alist / openlist（管理 + 云下载）。

全部走共享网络层（固定 UA / 分源限流 / 退避 / 熔断 / 连接池），调用方直接 await。
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx

from .. import net

class ServiceError(RuntimeError):
    """对外服务调用失败（消息可直接展示给用户）。"""


class OfflineRejected(ServiceError):
    """面板明确拒绝提交。超时、无任务号等结果不确定的情形不属于此类。"""


async def _read_directory(
    page: Callable[[int], Awaitable[dict]], *, direct: bool,
) -> list[dict]:
    """按 115 偏移量或面板页号读取。无法证明完整时，不能把目录当成空目录。"""
    rows: list[dict] = []
    seen: set[tuple[str, str]] = set()
    total = None
    for number in range(1, 101):
        payload = await page(len(rows) if direct else number)
        if not isinstance(payload, dict):
            raise ServiceError("未能读取目录")
        count = payload.get("count" if direct else "total")
        if not str(count).isdecimal():
            raise ServiceError("目录缺少总数，无法确认是否读完")
        if total is not None and int(count) != total:
            raise ServiceError("读取期间目录发生变化，请重新核对")
        total = int(count)
        chunk = payload.get("data" if direct else "content")
        # AList/OpenList 对空目录可能返回 content:null + total:0；只在这种明确为空的情况下视为空列表。
        if chunk is None and total == 0:
            chunk = []
        if not isinstance(chunk, list) or (not chunk and total != 0):
            raise ServiceError("目录分页不完整，请重新核对")
        if direct and str(payload.get("offset", len(rows))) != str(len(rows)):
            raise ServiceError("目录分页位置发生变化，请重新核对")
        for row in chunk:
            if not isinstance(row, dict):
                raise ServiceError("目录项不完整")
            if direct:
                key = ("file", str(row["fid"])) if row.get("fid") else ("dir", str(row.get("cid") or ""))
            else:
                key = ("name", str(row.get("name") or ""))
            if not key[1] or key in seen:
                raise ServiceError("目录项重复或标识不完整，请重新核对")
            seen.add(key)
            rows.append(row)
        if len(rows) == total:
            return rows
        if len(rows) > total:
            break
    raise ServiceError("目录分页超过可核对范围，请缩小范围")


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
        client = net.get_hub().client("pan115")
        resp = await client.get(
            url,
            headers={
                "Cookie": self.cookie,
                "Accept": "application/json, text/plain, */*",
            },
            follow_redirects=True,
            use_cache=False,
        )
        try:
            return resp.json()
        except Exception as exc:  # noqa: BLE001
            raise ServiceError(f"115 返回了非 JSON 内容（HTTP {resp.status_code}）") from exc

    async def _post(self, url: str, data: dict[str, Any]) -> dict[str, Any]:
        client = net.get_hub().client("pan115")
        resp = await client.post(
            url,
            data=data,
            headers={"Cookie": self.cookie},
            follow_redirects=False,
            allow_retries=False,
            use_cache=False,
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
        if not str(cid).isdecimal():
            raise ServiceError("目录 ID 无效")

        async def page(offset: int) -> dict:
            data = await self._get(
                f"https://webapi.115.com/files?aid=1&cid={cid}&offset={offset}&limit=1000"
                "&show_dir=1&format=json&fc_mix=1&o=user_ptime&asc=0"
            )
            if not isinstance(data, dict) or not data.get("state"):
                raise ServiceError("读取 115 目录失败，请检查账号和目录访问权限")
            return data

        return await _read_directory(page, direct=True)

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
        headers: dict[str, str] = {}
        mutation = method == "POST" and path not in {
            "/api/auth/login", "/api/fs/list", "/api/fs/other", "/api/admin/task/offline_download/info",
        }
        if self._token:
            headers["Authorization"] = self._token
        try:
            resp = await net.get_hub().client("panel").request(
                method,
                self.base_url + path,
                json_body=json_body,
                params=params,
                headers=headers,
                follow_redirects=not mutation,
                allow_retries=not mutation,
                use_cache=False,
            )
        except (httpx.HTTPError, OSError) as exc:
            raise ServiceError(f"{self.label}: 连接失败（{type(exc).__name__}）") from exc
        if resp.status_code == 404:
            raise ServiceError(f"{self.label} 接口不存在：{path}")
        try:
            payload = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise ServiceError(f"{self.label} 返回了非 JSON 内容（HTTP {resp.status_code}）") from exc
        if not isinstance(payload, dict):
            raise ServiceError(f"{self.label} 返回了无效内容")
        if payload.get("code") != 200:
            msg = payload.get("message") or payload.get("msg") or "未知错误"
            if path == "/api/fs/add_offline_download" and payload.get("code") in (400, 401, 403, 404, 422):
                raise OfflineRejected(f"{self.label}: {msg}")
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

    async def fs_list(self, path: str, *, refresh: bool = True) -> list[dict]:
        async def page(number: int) -> dict:
            # Only the first page asks the panel to rescan cloud storage; later pages reuse that listing.
            return await self._request(
                "POST", "/api/fs/list",
                json_body={"path": path, "password": "", "page": number,
                           "per_page": 1000, "refresh": bool(refresh and number == 1)},
            )

        return await _read_directory(page, direct=False)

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
