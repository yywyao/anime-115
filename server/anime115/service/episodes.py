"""发布标题里的季 / 集号解析。"""

from __future__ import annotations

from . import naming


def ep_spans(title: str, season: int | None = None) -> tuple[int, set[int]]:
    """从一个发布标题里取出「季 + 集号集合」，合集（E02-E03 / [14-22]）展开成区间。"""
    info = naming.parse_release(title)
    sn = info.season or season or 1
    eps: set[int] = set()
    if info.episode is not None:
        end = info.episode_end or info.episode
        if end >= info.episode and end - info.episode <= 200:
            eps = set(range(info.episode, end + 1))
        else:
            eps = {info.episode}
    return sn, eps