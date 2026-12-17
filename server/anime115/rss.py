"""RSS 地址解析（RssPage「新增」时使用）。

返回前端需要的字段：
official_title / title_raw / season / poster_link / group_name。

抓取统一走 :mod:`anime115.urlguard`（主机白名单 + 逐跳重定向校验 + 拒绝内网 IP）；
Web 接口由 ``Engine.analyze_rss`` 复用 RSS 磁盘缓存并在上游较慢时异步返回。
"""
from __future__ import annotations

import xml.etree.ElementTree as ET

import httpx

from . import net
from . import urlguard
from .service import naming


class _RawGet:
    """统一网络层适配器：由 RSS 磁盘缓存负责缓存，这里只用限流/退避/熔断/连接池。"""

    def __init__(self, upstream) -> None:
        self.upstream = upstream

    async def get(self, url: str, **kwargs):
        kwargs["use_cache"] = False
        return await self.upstream.request("GET", url, **kwargs)


class AnalyzeError(Exception):
    pass


def _season_from_title(title: str) -> int | None:
    """兼容旧调用：统一复用 naming.season_from_title。"""
    return naming.season_from_title(title)


def parse_analysis(content: bytes) -> dict:
    try:
        root = ET.fromstring(content)
    except ET.ParseError as exc:
        raise AnalyzeError("RSS 解析失败") from exc

    title = (root.findtext("./channel/title") or root.findtext(".//title") or "").strip()
    item_titles = [(n.findtext("title") or "").strip() for n in root.iter("item")][:5]
    group = ""
    for it in item_titles:
        g = naming.parse_release(it).group
        if g:
            group = g
            break

    poster = ""
    channel = root.find("channel")
    if channel is not None:
        image = channel.find("image")
        if image is not None:
            poster = (image.findtext("url") or "").strip()
        if not poster:
            for node in channel:
                if node.tag.endswith("image") and node.attrib.get("href"):
                    poster = node.attrib["href"].strip()
                    break

    season = naming.season_from_title(title)
    if season is None:
        for it in item_titles:
            s = naming.parse_release(it).season
            if s:
                season = s
                break

    return {
        "official_title": title,
        "title_raw": title,
        "season": season,
        "poster_link": poster or None,
        "group_name": group or None,
    }


async def analyze(url: str) -> dict:
    """直接抓取并解析（独立调用/测试用；Web 接口请走 Engine.analyze_rss 走缓存）。"""
    headers = {
        "Accept": "application/rss+xml, application/xml, text/xml, */*",
    }
    try:
        resp, _final = await urlguard.safe_get(
            _RawGet(net.get_hub().client("mikan")), url, headers=headers
        )
    except urlguard.UrlNotAllowed as exc:
        raise AnalyzeError(str(exc)) from exc
    except httpx.HTTPError as exc:
        raise AnalyzeError(f"读取 RSS 失败：{type(exc).__name__}") from exc
    if resp.status_code >= 400:
        raise AnalyzeError(f"读取 RSS 失败（HTTP {resp.status_code}）")
    return parse_analysis(resp.content)