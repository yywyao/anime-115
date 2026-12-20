"""订阅规则服务：规则的归一化、校验、增删改排序与候选挑选。

从 Engine 中独立出来，只依赖 KV 存储与 naming，方便单独测试与复用。
"""

from __future__ import annotations

import hashlib
import re
import time
from typing import Any

from . import naming
from .clients import ServiceError


class RuleService:
    def __init__(self, kv: Any) -> None:
        self.kv = kv

    # ------------------------------------------------------------------ 归一化
    @staticmethod
    def norm_rule(raw: dict[str, Any], idx: int = 0) -> dict[str, Any]:
        def str_list(v):
            if isinstance(v, str):
                v = [x.strip() for x in v.split(",") if x.strip()]
            if not isinstance(v, list):
                return []
            out: list[str] = []
            for x in v:
                t = str(x).strip()
                if t and t not in out:
                    out.append(t)
            return out

        def pattern_list(v):
            if isinstance(v, str):
                v = v.splitlines()
            if not isinstance(v, list):
                return []
            out: list[str] = []
            for x in v:
                t = str(x).strip()
                if t and len(t) <= 200 and t not in out:
                    out.append(t)
                if len(out) >= 50:
                    break
            return out

        name = str(raw.get("name") or "").strip() or "未命名规则"
        mode = raw.get("limit_mode") if raw.get("limit_mode") in ("new", "recent_n") else "new"
        try:
            recent_n = max(1, min(int(raw.get("recent_n") or 1), 30))
        except (TypeError, ValueError):
            recent_n = 1
        try:
            priority = int(raw.get("priority") if raw.get("priority") is not None else idx + 1)
        except (TypeError, ValueError):
            priority = idx + 1
        rid = str(raw.get("id") or "").strip() or hashlib.sha1(f"{name}|{time.time()}".encode()).hexdigest()[:10]
        # 规则分辨率只保留 1080p / 720p（移除 2160p、480p 等）
        res_canon = {"1080p": "1080p", "720p": "720p"}
        resolutions = []
        for x in str_list(raw.get("resolutions")):
            c = res_canon.get(x.lower())
            if c and c not in resolutions:
                resolutions.append(c)
        return {
            "id": rid,
            "name": name[:40],
            "enabled": bool(raw.get("enabled", True)),
            "priority": priority,
            "airing_only": bool(raw.get("airing_only", False)),
            "groups": str_list(raw.get("groups")),
            "resolutions": resolutions,
            "subtitles": [x.upper() for x in str_list(raw.get("subtitles"))],
            "subtitle_tags": [x for x in str_list(raw.get("subtitle_tags")) if x in naming.SUBTITLE_ALL_TAGS],
            "subtitle_effect": "ass" if str(raw.get("subtitle_effect") or "").lower() == "ass" else "",
            "include": pattern_list(raw.get("include")),
            "exclude": pattern_list(raw.get("exclude")),
            "limit_mode": mode,
            "recent_n": recent_n,
            "auto_subscribe": bool(raw.get("auto_subscribe", True)),
        }

    @staticmethod
    def validate_patterns(rec: dict[str, Any]) -> None:
        for label, key in (("包含", "include"), ("排除", "exclude")):
            for pattern in rec.get(key) or []:
                try:
                    re.compile(str(pattern), re.IGNORECASE)
                except re.error as exc:
                    raise ServiceError(f"{label}正则无效「{pattern}」：{exc.msg}") from exc

    # ------------------------------------------------------------------ 读写
    async def get_rules(self) -> list[dict[str, Any]]:
        raw = await self.kv.get("rules") or []
        if not isinstance(raw, list):
            return []
        rules = [self.norm_rule(r, i) for i, r in enumerate(raw) if isinstance(r, dict)]
        rules.sort(key=lambda r: (int(r.get("priority") or 0), r.get("name") or ""))
        return rules

    async def save_rule(self, body: dict[str, Any]) -> dict[str, Any]:
        rules = await self.get_rules()
        rid = str(body.get("id") or "").strip()
        rec = self.norm_rule(dict(body), len(rules))
        self.validate_patterns(rec)
        hit = next((i for i, r in enumerate(rules) if r.get("id") == rid), None) if rid else None
        if hit is None:
            base = rec["priority"]
            if any(r.get("priority") == base for r in rules):
                base = max([int(r.get("priority") or 0) for r in rules] + [0]) + 1
                rec["priority"] = base
            rules.append(rec)
        else:
            rec["priority"] = int(body.get("priority") if body.get("priority") is not None else rules[hit].get("priority") or rec["priority"])
            rules[hit] = rec
        rules.sort(key=lambda r: (int(r.get("priority") or 0), r.get("name") or ""))
        await self.kv.set("rules", rules)
        return {"ok": True, "rule": rec, "items": rules}

    async def delete_rule(self, rid: str) -> dict[str, Any]:
        rules = await self.get_rules()
        keep = [r for r in rules if r.get("id") != rid]
        await self.kv.set("rules", keep)
        return {"ok": len(keep) != len(rules), "items": keep}

    async def reorder_rules(self, ids: list[str]) -> dict[str, Any]:
        rules = await self.get_rules()
        order = {str(x): i + 1 for i, x in enumerate(ids or [])}
        for r in rules:
            if r.get("id") in order:
                r["priority"] = order[r["id"]]
        rules.sort(key=lambda r: (int(r.get("priority") or 0), r.get("name") or ""))
        await self.kv.set("rules", rules)
        return {"ok": True, "items": rules}

    async def test_titles(self, titles: list[str]) -> dict[str, Any]:
        """规则干跑：用标题预览解析结果和最终命中的第一条启用规则。"""
        rules = await self.get_rules()
        rows = []
        for raw in (titles or [])[:50]:
            title = str(raw or "").strip()[:300]
            if not title:
                continue
            info = naming.parse_release(title)
            item = {
                "title": title, "group": info.group, "resolution": info.resolution,
                "episode": info.episode, "subtitle_tags": naming.classify_subtitles(title),
                "subtitle": "",
            }
            hit = None
            for rule in rules:
                if not rule.get("enabled", True):
                    continue
                picked = self.pick_from_rule([item], rule)
                if picked is not None:
                    hit = {"id": rule["id"], "name": rule["name"], "picked": picked}
                    break
            rows.append({
                "title": title, "group": info.group, "resolution": info.resolution,
                "episode": info.episode, "subtitle_tags": item["subtitle_tags"],
                "matched": hit,
            })
        return {"ok": True, "items": rows}

    async def export_rules(self) -> dict[str, Any]:
        return {"ok": True, "version": 1, "rules": await self.get_rules()}

    async def import_rules(self, raw_rules: list[dict[str, Any]], *, replace: bool = False) -> dict[str, Any]:
        if not isinstance(raw_rules, list) or len(raw_rules) > 100:
            raise ServiceError("规则导入格式无效或数量超过 100 条")
        incoming = []
        for i, raw in enumerate(raw_rules):
            if not isinstance(raw, dict):
                raise ServiceError("规则导入项必须是对象")
            rec = self.norm_rule(dict(raw), i)
            self.validate_patterns(rec)
            incoming.append(rec)
        current = [] if replace else await self.get_rules()
        by_id = {r["id"]: i for i, r in enumerate(current)}
        for rec in incoming:
            if rec["id"] in by_id:
                current[by_id[rec["id"]]] = rec
            else:
                if any(r.get("id") == rec["id"] for r in current):
                    rec["id"] = hashlib.sha1(f"{rec['name']}|{time.time()}|{len(current)}".encode()).hexdigest()[:10]
                by_id[rec["id"]] = len(current)
                current.append(rec)
        current.sort(key=lambda r: (int(r.get("priority") or 0), r.get("name") or ""))
        await self.kv.set("rules", current)
        return {"ok": True, "imported": len(incoming), "items": current}

    # ------------------------------------------------------------------ 候选挑选
    @staticmethod
    def pick_item_from_rule(items: list[dict[str, Any]], rule: dict[str, Any]) -> dict[str, Any] | None:
        groups = [str(g).strip() for g in (rule.get("groups") or []) if str(g).strip()]
        resolutions = [str(r).strip() for r in (rule.get("resolutions") or []) if str(r).strip()]
        subs = [str(x).upper() for x in (rule.get("subtitles") or []) if str(x).strip()]
        sub_tags = [str(x) for x in (rule.get("subtitle_tags") or []) if str(x).strip()]
        sub_effect = str(rule.get("subtitle_effect") or "").lower()

        def compiled(values) -> list[re.Pattern[str]]:
            out: list[re.Pattern[str]] = []
            for value in values or []:
                try:
                    out.append(re.compile(str(value), re.IGNORECASE))
                except re.error:
                    continue
            return out

        includes = compiled(rule.get("include"))
        excludes = compiled(rule.get("exclude"))
        low_res = [r.lower() for r in resolutions]

        def ok(it: dict[str, Any]) -> bool:
            title = str(it.get("title") or "")
            if includes and not any(rx.search(title) for rx in includes):
                return False
            if excludes and any(rx.search(title) for rx in excludes):
                return False
            if resolutions and str(it.get("resolution") or "").lower() not in low_res:
                return False
            rtags = it.get("subtitle_tags")
            if not isinstance(rtags, list):
                rtags = naming.classify_subtitles(title)
            if sub_tags and not any(t in rtags for t in sub_tags):
                return False
            if sub_effect == "ass" and "ASS" not in rtags:
                return False
            if subs:
                got = [x.strip().upper() for x in str(it.get("subtitle") or "").split(",") if x.strip()]
                if not any(x in got for x in subs):
                    return False
            return True

        pool = [it for it in items if ok(it)]
        if not pool:
            return None
        if groups:
            for g in groups:
                gn = g.lower()
                gs = [it for it in pool if str(it.get("group") or "").strip().lower() == gn]
                if gs:
                    return gs[0]
            return None
        return sorted(pool, key=lambda x: (str(x.get("pub") or ""), int(x.get("episode") or 0)), reverse=True)[0]

    @staticmethod
    def pick_from_rule(items: list[dict[str, Any]], rule: dict[str, Any]) -> tuple[str, str] | None:
        hit = RuleService.pick_item_from_rule(items, rule)
        if hit is None:
            return None
        groups = [str(g).strip() for g in (rule.get("groups") or []) if str(g).strip()]
        resolutions = [str(r).strip() for r in (rule.get("resolutions") or []) if str(r).strip()]
        pick_res = str(hit.get("resolution") or "")
        if not pick_res and resolutions:
            pick_res = resolutions[0]
        return str(hit.get("group") or (groups[0] if groups else "")), pick_res