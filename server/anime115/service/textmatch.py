"""标题文本匹配工具：归一化、受控模糊打分、字幕组/类型标签判定。

这些函数全部无状态、不依赖 Engine，便于单独测试与复用（服务端搜索、采集器映射）。
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from typing import Any

from . import naming

_ILLEGAL = re.compile(r"[\\/:*?\"<>|\x00-\x1f]")

NON_JP_TAGS = {"国产", "国漫", "中国大陆", "大陆", "欧美", "美国", "法国", "迪士尼", "漫威"}
JP_TAGS = {"日本", "日漫", "日本动画", "日本动漫"}
JP_REGIONS = {"jp", "cn", "us", "other"}


def sanitize(name: str) -> str:
    """把标题清洗成可安全用作文件夹名的字符串。"""
    name = _ILLEGAL.sub(" ", name or "")
    name = re.sub(r"\s{2,}", " ", name).strip(" .")
    return name[:150] or "Unknown"


def same_group(want: str, title: str) -> bool:
    """RSS 标题解析出的字幕组是否等于订阅指定的字幕组（忽略空白与大小写）。"""
    try:
        got = naming.parse_release(title or "").group or ""
    except Exception:  # noqa: BLE001
        got = ""
    norm = lambda v: "".join(str(v or "").split()).lower()  # noqa: E731
    return norm(got) == norm(want)


def norm_name(v: Any) -> str:
    return "".join(ch for ch in str(v or "").lower() if ch.isalnum())


def search_norm(v: Any) -> str:
    s = unicodedata.normalize("NFKC", str(v or "")).lower()
    return re.sub(r"[\s\W_]+", "", s, flags=re.UNICODE)


def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
        prev = cur
    return prev[-1]


def fuzzy_score(q: str, name: str) -> int:
    """受控匹配：精确/前缀/子串优先；模糊只允许极小的编辑距离或高覆盖率，宁缺毋滥。"""
    if not q or not name:
        return 0
    if name == q:
        return 100
    if name.startswith(q):
        return 92
    if q in name:
        return 84 - min(10, (len(name) - len(q)) // 2)
    if len(q) >= 3 and name in q:
        return 70
    if len(q) < 3:
        return 0
    maxd = 1 if len(q) <= 5 else 2
    # 先做低成本字符重叠预筛：编辑距离 <= maxd 的必要条件是至少共享 len(q)-maxd 个字符。
    # 这能跳过大盘里绝大多数无关长标题，避免逐窗口编辑距离/SequenceMatcher 拖慢搜索。
    q_set = set(q)
    shared = sum(min(q.count(ch), name.count(ch)) for ch in q_set)
    if abs(len(name) - len(q)) <= maxd and shared >= len(q) - maxd:
        d = levenshtein(q, name)
        if d <= maxd:
            return 78 - d * 4
    if shared >= len(q) - maxd and len(name) <= len(q) * 3 + 8:
        for wl in (len(q) - 1, len(q), len(q) + 1):
            if wl < 2 or wl > len(name) or abs(wl - len(q)) > maxd:
                continue
            best_d = maxd + 1
            for i in range(0, len(name) - wl + 1):
                d = levenshtein(q, name[i:i + wl])
                if d < best_d:
                    best_d = d
                if best_d == 0:
                    break
            if best_d <= maxd:
                return 72 - best_d * 4
    if len(name) <= len(q) * 1.8 and shared >= int(len(q) * 0.8):
        sm = difflib.SequenceMatcher(None, q, name)
        matched = sum(b.size for b in sm.get_matching_blocks())
        cov = matched / len(q)
        if matched >= 2 and cov >= 0.8:
            return 60 + int(cov * 10)
    return 0


def str_tags(v: Any) -> list[str]:
    out: list[str] = []
    if isinstance(v, list):
        for t in v:
            if isinstance(t, str) and t.strip():
                out.append(t.strip())
            elif isinstance(t, dict) and t.get("name"):
                out.append(str(t["name"]).strip())
    return out


def looks_non_jp(tags: list[str]) -> bool:
    s = set(tags)
    return bool(s & NON_JP_TAGS) and not bool(s & JP_TAGS)


def is_jp_anime(it: dict[str, Any]) -> bool:
    region = str(it.get("region") or "").lower()
    if region in JP_REGIONS:
        return region == "jp"
    tags = str_tags(it.get("tags"))
    if looks_non_jp(tags):
        return False
    return True