"""出站 RSS / 下载地址安全校验（SSRF 防护）。

- 只允许 http/https，URL 内不能带账号密码；
- 主机必须命中白名单（默认 mikanani.me，可用环境变量 ``ANIME115_RSS_HOSTS`` 以逗号追加镜像域名）；
- 域名解析结果必须全部是公网 IP（拒绝私网、回环、链路本地、保留地址等）；
- 重定向由 ``safe_get`` 手动逐跳校验，最多 3 跳。
"""
from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from urllib.parse import urlparse

import httpx

DEFAULT_HOSTS = ("mikanani.me",)


class UrlNotAllowed(ValueError):
    """URL 不在允许范围内（直接面向用户展示的中文提示）。"""


def allowed_hosts() -> tuple[str, ...]:
    hosts = list(DEFAULT_HOSTS)
    raw = (os.environ.get("ANIME115_RSS_HOSTS") or "").strip()
    for item in raw.split(","):
        host = item.strip().lower().lstrip(".")
        if host and host not in hosts:
            hosts.append(host)
    return tuple(hosts)


def _is_public_ip(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    ):
        return False
    return bool(addr.is_global)


def validate_url(url: str, *, resolve: bool = True) -> str:
    """校验通过返回主机名；不通过抛 :class:`UrlNotAllowed`。"""
    target = (url or "").strip()
    if not target:
        raise UrlNotAllowed("缺少 RSS 地址")
    try:
        parsed = urlparse(target)
    except ValueError as exc:
        raise UrlNotAllowed("RSS 地址格式不正确") from exc
    if parsed.scheme not in ("http", "https"):
        raise UrlNotAllowed("只支持 http/https 的 RSS 地址")
    if parsed.username or parsed.password:
        raise UrlNotAllowed("RSS 地址不能包含账号密码")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        raise UrlNotAllowed("RSS 地址缺少主机名")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise UrlNotAllowed("不支持使用 IP 地址的 RSS 来源")
    hosts = allowed_hosts()
    if not any(host == h or host.endswith("." + h) for h in hosts):
        raise UrlNotAllowed("不支持的 RSS 来源（仅支持 %s）" % " / ".join(hosts))
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise UrlNotAllowed("RSS 地址端口不合法") from exc
    if resolve:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise UrlNotAllowed("RSS 域名解析失败") from exc
        addrs = {str(info[4][0]) for info in infos if info and info[4]}
        if not addrs:
            raise UrlNotAllowed("RSS 域名解析失败")
        for ip in addrs:
            if not _is_public_ip(ip):
                raise UrlNotAllowed("RSS 域名解析到非公网地址，已拒绝")
    return host


async def safe_get(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    max_redirects: int = 3,
) -> tuple[httpx.Response, str]:
    """带白名单与逐跳重定向校验的 GET；调用方需自行把 ``follow_redirects`` 设为 False。"""
    target = (url or "").strip()
    for _ in range(max_redirects + 1):
        await asyncio.to_thread(validate_url, target)
        resp = await client.get(target, headers=headers, follow_redirects=False)
        if resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get("location") or ""
            if not loc:
                raise UrlNotAllowed("RSS 重定向缺少目标地址")
            target = str(httpx.URL(target).join(loc))
            continue
        return resp, target
    raise UrlNotAllowed("RSS 重定向次数过多")