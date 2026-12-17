"""极简 bencode 解析：只为把 .torrent 换成磁力链（115 的离线下载拿不到 mikan 的地址时需要）。"""

from __future__ import annotations

import hashlib
from typing import Any


class BencodeError(ValueError):
    pass


def _read(data: bytes, i: int) -> tuple[Any, int]:
    ch = data[i : i + 1]
    if ch == b"i":
        j = data.index(b"e", i)
        return int(data[i + 1 : j]), j + 1
    if ch == b"l":
        i += 1
        items = []
        while data[i : i + 1] != b"e":
            value, i = _read(data, i)
            items.append(value)
        return items, i + 1
    if ch == b"d":
        i += 1
        result: dict[bytes, Any] = {}
        while data[i : i + 1] != b"e":
            key, i = _read(data, i)
            value, i = _read(data, i)
            result[key if isinstance(key, bytes) else str(key).encode()] = value
        return result, i + 1
    if ch.isdigit():
        j = data.index(b":", i)
        length = int(data[i:j])
        start = j + 1
        return data[start : start + length], start + length
    raise BencodeError(f"无法解析的 bencode 片段：{ch!r}")


def _info_slice(data: bytes) -> tuple[int, int] | None:
    """返回顶层 info 字典在原始 bytes 里的区间（用来算 infohash）。"""
    if data[:1] != b"d":
        return None
    i = 1
    while i < len(data) and data[i : i + 1] != b"e":
        key, i = _read(data, i)
        if not isinstance(key, bytes):
            return None
        if key == b"info":
            start = i
            _, end = _read(data, i)
            return start, end
        _, i = _read(data, i)
    return None


def torrent_to_magnet(data: bytes) -> str:
    """把 .torrent 内容转成磁力链；无法解析时抛 BencodeError。"""
    meta, _ = _read(data, 0)
    if not isinstance(meta, dict):
        raise BencodeError("不是 torrent 字典")
    span = _info_slice(data)
    if not span:
        raise BencodeError("torrent 里没有 info 段")
    info_hash = hashlib.sha1(data[span[0] : span[1]]).hexdigest().upper()

    name = meta.get(b"name") or b""
    if isinstance(name, bytes):
        name = name.decode("utf-8", "ignore")

    trackers: list[str] = []
    announce = meta.get(b"announce")
    if isinstance(announce, bytes):
        trackers.append(announce.decode("utf-8", "ignore"))
    for tier in meta.get(b"announce-list") or []:
        if isinstance(tier, list):
            for item in tier:
                if isinstance(item, bytes):
                    trackers.append(item.decode("utf-8", "ignore"))

    seen: list[str] = []
    for tr in trackers:
        if tr and tr not in seen:
            seen.append(tr)

    parts = [f"magnet:?xt=urn:btih:{info_hash}"]
    if name:
        from urllib.parse import quote

        parts.append("dn=" + quote(name, safe=""))
    for tr in seen[:8]:
        from urllib.parse import quote

        parts.append("tr=" + quote(tr, safe=""))
    return "&".join(parts)