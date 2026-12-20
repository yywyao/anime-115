"""字幕版本标签：规则、订阅与片源筛选的唯一真源。

对外展示使用中文标签（简日/繁日/简中/繁中/简繁日…），订阅保存标签集合，
匹配语义：语言类标签之间为“任一命中”，其余标签（双语/单语/ASS）必须同时满足。
"""

from __future__ import annotations

from typing import Any, Iterable

from . import naming

LANGUAGE_TAGS = tuple(x for x in naming.SUBTITLE_ALL_TAGS if x in {"简日", "繁日", "简繁", "简繁日", "简中", "繁中", "日文"})
EXTRA_TAGS = tuple(x for x in naming.SUBTITLE_ALL_TAGS if x not in LANGUAGE_TAGS)
ALL_TAGS = tuple(naming.SUBTITLE_ALL_TAGS)


def normalize_tags(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        values = [x.strip() for x in raw.replace("、", ",").replace("/", ",").split(",")]
    elif isinstance(raw, (list, tuple, set)):
        values = [str(x).strip() for x in raw]
    else:
        values = []
    got = set(values)
    return [tag for tag in ALL_TAGS if tag in got]


def normalize_effect(raw: Any) -> str:
    return "ASS" if str(raw or "").strip().lower() == "ass" else ""


def _tag_from_codes(raw: Any) -> str:
    codes = {x.strip().upper() for x in str(raw or "").replace("/", ",").split(",") if x.strip()}
    if not codes:
        return ""
    if {"CHS", "CHT", "JP"} <= codes or {"CHS", "CHT"} <= codes:
        if "JP" in codes and {"CHS", "CHT"} <= codes:
            return "简繁日"
        if {"CHS", "CHT"} <= codes:
            return "简繁"
    if "CHS" in codes and "JP" in codes:
        return "简日"
    if "CHT" in codes and "JP" in codes:
        return "繁日"
    if "CHS" in codes:
        return "简中"
    if "CHT" in codes:
        return "繁中"
    if "JP" in codes:
        return "日文"
    return ""


def tags_from_title(title: Any) -> list[str]:
    return normalize_tags(naming.classify_subtitles(str(title or "")))


def tags_from_item(item: dict[str, Any] | None, title: str | None = None) -> list[str]:
    item = item or {}
    raw = item.get("subtitle_tags")
    tags = normalize_tags(raw) if isinstance(raw, (list, tuple)) else []
    if not tags:
        tags = tags_from_title(title if title is not None else item.get("title"))
    if not any(t in LANGUAGE_TAGS for t in tags):
        code_tag = _tag_from_codes(item.get("subtitle"))
        if code_tag and code_tag not in tags:
            tags = normalize_tags([*tags, code_tag])
    return tags


def language_tags(tags: Iterable[str] | None) -> list[str]:
    wanted = set(normalize_tags(list(tags or [])))
    return [t for t in LANGUAGE_TAGS if t in wanted]


def version_key(tags: Any = None, effect: Any = "") -> str:
    norm = normalize_tags(tags)
    eff = normalize_effect(effect)
    if eff and eff not in norm:
        norm = normalize_tags([*norm, eff])
    return "+".join(norm)


def default_language_tag(item: dict[str, Any] | None = None, title: str | None = None) -> str:
    langs = language_tags(tags_from_item(item, title))
    return langs[0] if langs else ""


def item_matches(item: dict[str, Any], *, subtitle_tags: Any = None, subtitle_effect: Any = "", title: str | None = None) -> bool:
    wanted = normalize_tags(subtitle_tags)
    eff = normalize_effect(subtitle_effect)
    if not wanted and not eff:
        return True
    got = set(tags_from_item(item, title))
    want_langs = [t for t in wanted if t in LANGUAGE_TAGS]
    want_extra = [t for t in wanted if t in EXTRA_TAGS]
    if want_langs and not (set(want_langs) & got):
        return False
    if want_extra and not set(want_extra) <= got:
        return False
    if eff and eff not in got:
        return False
    return True


def label(tags: Any = None, effect: Any = "") -> str:
    norm = normalize_tags(tags)
    eff = normalize_effect(effect)
    if eff and eff not in norm:
        norm = normalize_tags([*norm, eff])
    return "+".join(norm) if norm else "全部版本"