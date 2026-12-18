"""封面候选选择、排名/随机策略、覆盖与候选收集的纯函数。

全部无状态，不依赖 Engine / KV / 文件系统，便于单独测试。
"""

from __future__ import annotations

import hashlib
from typing import Any

from .clients import ServiceError

CATS = ("poster", "backdrop")
LANGS = ("none", "zh", "ja", "en")


def _lang_order(pref: str) -> list[str]:
    """语言候选链：仅在当前语言桶完全没有候选（0 张）时才进入下一语言。

    无语言偏好按 无字("") → 日文 → 中文；其他偏好为自身 → 无字 → 日文 → 中文。
    TMDB 语言候选全部为空后，才由 resolve_image 回退到 AniList / BGM。
    当前语言有候选但数量不足（少于前 N 张/自选数或固定排名越界）时不切换语言。
    """
    if pref == "none":
        return ["", "ja", "zh"]
    want = "" if pref == "none" else pref
    return [want] + [x for x in ("", "ja", "zh") if x != want]


def pick_lang_art(mapping: Any, pref: str) -> str | None:
    if not isinstance(mapping, dict):
        return None
    for lang in _lang_order(pref):
        val = mapping.get(lang)
        if isinstance(val, str) and val:
            return val
    return None


def pick_lang_art_rank(candidates: dict[str, list[str]], pref: str, rank: int = 1) -> str | None:
    order = _lang_order(pref)
    idx = max(1, min(10, int(rank or 1))) - 1
    for lang in order:
        lst = candidates.get(lang) or []
        if lst:
            return lst[min(idx, len(lst) - 1)]
    return None


def stable_pick_index(key: str, count: int) -> int:
    if count <= 1:
        return 0
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % count


def default_selection_cell() -> dict[str, Any]:
    return {"mode": "fixed", "rank": 1, "top": 10, "picks": []}


def default_selection() -> dict[str, dict[str, dict[str, Any]]]:
    return {
        cat: {lang: default_selection_cell() for lang in LANGS}
        for cat in CATS
    }


def selection_ranks(selection: dict[str, Any]) -> dict[str, dict[str, int]]:
    return {
        cat: {
            lang: int(((selection.get(cat) or {}).get(lang) or {}).get("rank") or 1)
            for lang in LANGS
        }
        for cat in CATS
    }


def pick_lang_art_selected(
    candidates: dict[str, list[str]],
    pref: str,
    selection: dict[str, Any],
    *,
    key: str,
    cat: str,
) -> str | None:
    order = _lang_order(pref)
    cell = (selection.get(cat) or {}).get(pref) or default_selection_cell()
    for lang in order:
        lst = candidates.get(lang) or []
        # 只有当前语言 0 张候选才进入下一语言；只要非空就停在本语言内选择，
        # 不因候选数量不足 top / picks 而跨语言补齐。
        if not lst:
            continue
        n = len(lst)
        mode = cell.get("mode") or "fixed"
        if mode == "top_random":
            top = max(1, min(10, int(cell.get("top") or 10)))
            pool = lst[: min(top, n)]
            return pool[stable_pick_index(f"{key}:{cat}:{lang}", len(pool))]
        if mode == "custom_random":
            picks = [int(p) for p in (cell.get("picks") or []) if isinstance(p, int) and 1 <= p <= n]
            if picks:
                pool = [lst[p - 1] for p in picks]
                return pool[stable_pick_index(f"{key}:{cat}:{lang}", len(pool))]
            return lst[0]
        rank = max(1, min(10, int(cell.get("rank") or 1)))
        return lst[min(rank, n) - 1]
    return None


def normalize_selection_cell(raw: Any, *, strict: bool = False) -> dict[str, Any]:
    default = default_selection_cell()
    if raw is None:
        return default
    if not isinstance(raw, dict):
        if strict:
            raise ServiceError("封面选择策略不合法")
        return default
    mode = raw.get("mode") if isinstance(raw.get("mode"), str) else "fixed"
    if mode not in ("fixed", "top_random", "custom_random"):
        if strict:
            raise ServiceError("封面选择模式不合法")
        mode = "fixed"

    def _int_field(name: str, default_value: int, lo: int, hi: int, label: str) -> int:
        value = raw.get(name, default_value)
        if value is None or value == "":
            value = default_value
        if isinstance(value, bool) or not isinstance(value, (int, str)) or (isinstance(value, str) and not value.strip().isdigit()):
            if strict:
                raise ServiceError(f"封面{label}需为 {lo}-{hi} 的整数")
            return default_value
        try:
            num = int(value.strip() if isinstance(value, str) else value)
        except (TypeError, ValueError):
            if strict:
                raise ServiceError(f"封面{label}需为 {lo}-{hi} 的整数")
            return default_value
        if num < lo or num > hi:
            if strict:
                raise ServiceError(f"封面{label}需为 {lo}-{hi} 的整数")
            return max(lo, min(hi, num))
        return num

    rank = _int_field("rank", 1, 1, 10, "排名")
    top = _int_field("top", 10, 1, 10, "随机数量")
    raw_picks = raw.get("picks", [])
    picks: list[int] = []
    if raw_picks is not None:
        if not isinstance(raw_picks, list):
            if strict:
                raise ServiceError("自选候选需为列表")
        else:
            for item in raw_picks:
                if isinstance(item, bool) or not isinstance(item, (int, str)) or (isinstance(item, str) and not item.strip().isdigit()):
                    if strict:
                        raise ServiceError("自选候选排名需为 1-10 的整数")
                    continue
                try:
                    num = int(item.strip() if isinstance(item, str) else item)
                except (TypeError, ValueError):
                    if strict:
                        raise ServiceError("自选候选排名需为 1-10 的整数")
                    continue
                if num < 1 or num > 10:
                    if strict:
                        raise ServiceError("自选候选排名需为 1-10 的整数")
                    continue
                if num not in picks:
                    picks.append(num)
    picks.sort()
    if mode == "custom_random" and not picks:
        if strict:
            raise ServiceError("自选随机至少选择 1 张候选图")
        mode = "fixed"
        rank = 1
    return {"mode": mode, "rank": rank, "top": top, "picks": picks}


def normalize_selection(
    raw_sel: Any,
    raw_ranks: Any = None,
    *,
    strict: bool = False,
    apply_ranks_override: bool = False,
) -> dict[str, dict[str, dict[str, Any]]]:
    out = default_selection()
    sel = raw_sel if isinstance(raw_sel, dict) else {}
    ranks = raw_ranks if isinstance(raw_ranks, dict) else {}
    for cat in CATS:
        cat_sel = sel.get(cat) if isinstance(sel.get(cat), dict) else {}
        cat_ranks = ranks.get(cat) if isinstance(ranks.get(cat), dict) else {}
        for lang in LANGS:
            has_sel = isinstance(cat_sel, dict) and lang in cat_sel
            cell = normalize_selection_cell(cat_sel.get(lang), strict=strict) if has_sel else default_selection_cell()
            if lang in cat_ranks:
                rv = cat_ranks.get(lang)
                if isinstance(rv, bool) or not isinstance(rv, (int, str)) or (isinstance(rv, str) and not rv.strip().isdigit()):
                    if strict:
                        raise ServiceError("候选排名只能是 1-10")
                    rv_num = None
                else:
                    try:
                        rv_num = int(rv.strip() if isinstance(rv, str) else rv)
                    except (TypeError, ValueError):
                        rv_num = None
                if rv_num is None:
                    pass
                elif rv_num < 1 or rv_num > 10:
                    if strict:
                        raise ServiceError("候选排名只能是 1-10")
                    rv_num = max(1, min(10, rv_num))
                if rv_num is not None and (not has_sel or (apply_ranks_override and rv_num != cell.get("rank"))):
                    cell = {"mode": "fixed", "rank": rv_num, "top": int(cell.get("top") or 10), "picks": list(cell.get("picks") or [])}
            out[cat][lang] = cell
    return out


def normalize_override_map(raw: Any) -> dict[str, dict[str, str]]:
    overrides = raw if isinstance(raw, dict) else {}
    cleaned: dict[str, dict[str, str]] = {}
    for bgm, val in overrides.items():
        if not str(bgm).isdigit() or not isinstance(val, dict):
            continue
        rec = {}
        for cat in CATS:
            p = val.get(cat)
            if isinstance(p, str) and p and len(p) <= 600 and (p.startswith("/") or p.startswith("http://") or p.startswith("https://")):
                rec[cat] = p
        if rec:
            cleaned[str(bgm)] = rec
    return cleaned


def candidate_map(item: dict[str, Any], cat: str, images: dict[str, Any] | None = None) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    choices = item.get(cat + "_choices")
    if isinstance(choices, dict):
        for lang, arr in choices.items():
            if not isinstance(arr, list):
                continue
            paths: list[str] = []
            for x in arr:
                p = x.get("path") if isinstance(x, dict) else x
                if isinstance(p, str) and p and p not in paths:
                    paths.append(p)
                if len(paths) >= 10:
                    break
            if paths:
                out[str(lang or "")] = paths
    elif images:
        lst = images.get(cat) if isinstance(images.get(cat), list) else []
        for x in lst:
            if not isinstance(x, dict) or not x.get("path"):
                continue
            lang = str(x.get("lang") or "")
            bucket = out.setdefault(lang, [])
            p = str(x["path"])
            if len(bucket) < 10 and p not in bucket:
                bucket.append(p)
    lang_map = item.get(cat + "_langs")
    if isinstance(lang_map, dict):
        for lang, p in lang_map.items():
            if isinstance(p, str) and p:
                bucket = out.setdefault(str(lang or ""), [])
                if p not in bucket:
                    bucket.insert(0, p)
                    del bucket[10:]
    if not out and isinstance(item.get(cat), str) and str(item[cat]).startswith("/"):
        out[""] = [str(item[cat])]
    return out
