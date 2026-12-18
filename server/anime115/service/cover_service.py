"""封面服务：解析图片、应用偏好、收藏封面、封面搜索与方案管理。

调用方仍是 Engine 上的同名方法（薄委托），保证路由、前端与既有测试零改动。
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx

from .. import net
from . import cover_selection as sel
from . import textmatch
from .clients import ServiceError
from .cover_prefs import cover_prefs_default, normalize_cover_data

TMDB_LANGS = ("none", "zh", "ja", "en")


class CoverService:
    def __init__(
        self,
        *,
        store,
        tmdb_file,
        tmdb_prefs_file,
        meta_dir,
        discover_cache,
        on_change=None,
    ) -> None:
        self.store = store
        self.tmdb_file = tmdb_file
        self.tmdb_prefs_file = tmdb_prefs_file
        self.meta_dir = meta_dir
        self.discover_cache = discover_cache
        self.on_change = on_change

    def _current_meta_dir(self) -> Path:
        return Path(self.meta_dir())

    def _tmdb_prefs_path(self) -> Path:
        return Path(self.tmdb_prefs_file())

    def _unlink_discover_cache(self) -> None:
        try:
            Path(self.discover_cache()).unlink()
        except OSError:
            pass
        if self.on_change is not None:
            self.on_change()

    # ------------------------------------------------------------------ TMDB 配置
    def has_tmdb_key(self) -> bool:
        try:
            return bool(Path(self.tmdb_file()).read_text("ascii").strip())
        except OSError:
            return False

    def prefs_customized(self) -> bool:
        return self._tmdb_prefs_path().is_file()

    def tmdb_prefs(self) -> dict[str, str]:
        out = {"poster_lang": "none", "backdrop_lang": "none"}
        try:
            raw = json.loads(self._tmdb_prefs_path().read_text("utf-8"))
            if isinstance(raw, dict):
                for k in out:
                    v = raw.get(k)
                    if v in TMDB_LANGS:
                        out[k] = v
        except (OSError, ValueError):
            pass
        return out

    async def tmdb_status(self) -> dict[str, Any]:
        return {"set": self.has_tmdb_key(), "prefs": self.tmdb_prefs()}

    async def set_tmdb_prefs(self, poster_lang: str | None, backdrop_lang: str | None) -> dict[str, Any]:
        cur = self.tmdb_prefs()
        if poster_lang is not None and poster_lang not in TMDB_LANGS:
            raise ServiceError("竖封面语言不合法")
        if backdrop_lang is not None and backdrop_lang not in TMDB_LANGS:
            raise ServiceError("横图语言不合法")
        p = poster_lang if poster_lang in TMDB_LANGS else cur["poster_lang"]
        b = backdrop_lang if backdrop_lang in TMDB_LANGS else cur["backdrop_lang"]
        payload = {"poster_lang": p, "backdrop_lang": b}
        path = self._tmdb_prefs_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / ".tmdb-prefs.tmp"
        tmp.write_text(json.dumps(payload, ensure_ascii=False), "utf-8")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
        self._unlink_discover_cache()
        return {"ok": True, "prefs": payload}

    async def set_tmdb_key(self, value: str) -> dict[str, Any]:
        key = (value or "").strip()
        if not (re.fullmatch(r"[A-Fa-f0-9]{32}", key) or re.fullmatch(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", key)):
            raise ServiceError("格式不对：需要 32 位 API Key 或 v4 读取令牌")
        suffix = "?api_key=" + key if len(key) == 32 else ""
        headers = {} if suffix else {"Authorization": "Bearer " + key}
        try:
            resp = await net.get_hub().get(
                "tmdb", "https://api.themoviedb.org/3/authentication" + suffix,
                headers=headers, use_cache=False, cache_ttl=0,
            )
        except httpx.HTTPError as exc:
            raise ServiceError(f"TMDB 校验请求失败：{type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise ServiceError("TMDB 校验未通过（HTTP %s）" % resp.status_code)
        try:
            ok = bool((resp.json() or {}).get("success"))
        except ValueError:
            ok = False
        if not ok:
            raise ServiceError("TMDB 校验未通过")
        path = Path(self.tmdb_file())
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / (".tmdb-" + str(os.getpid()))
        tmp.write_text(key + "\n", encoding="ascii")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        # 首次填写 Key 且用户尚未自定义偏好：自动默认日文竖封面 + 无字横版
        if not self.prefs_customized():
            ppath = self._tmdb_prefs_path()
            ppath.parent.mkdir(parents=True, exist_ok=True)
            p_tmp = ppath.parent / ".tmdb-prefs.tmp"
            p_tmp.write_text(json.dumps({"poster_lang": "ja", "backdrop_lang": "none"}, ensure_ascii=False), "utf-8")
            os.chmod(p_tmp, 0o644)
            os.replace(p_tmp, ppath)
        self._unlink_discover_cache()
        return {"ok": True}

    # ------------------------------------------------------------------ 偏好读写
    def cover_prefs(self) -> dict[str, Any]:
        return self.store.load()

    def save_cover_prefs(self, data: dict[str, Any]) -> dict[str, Any]:
        out = self.store.save(data, discover_cache=self.discover_cache())
        if self.on_change is not None:
            self.on_change()
        return out

    @staticmethod
    def normalize_cover_data(raw: Any, *, strict: bool = False, apply_ranks_override: bool = False) -> dict[str, Any]:
        return normalize_cover_data(raw, strict=strict, apply_ranks_override=apply_ranks_override)

    @staticmethod
    def default_cover_prefs() -> dict[str, Any]:
        return cover_prefs_default()

    # ------------------------------------------------------------------ 图片解析
    def _load_index_items(self) -> dict[str, Any]:
        try:
            idx = json.loads((self._current_meta_dir() / "index.json").read_text("utf-8"))
            return idx.get("items") if isinstance(idx.get("items"), dict) else {}
        except (OSError, ValueError):
            return {}

    def resolve_image(
        self,
        item: dict[str, Any],
        cat: str,
        prefs: dict[str, str],
        *,
        images: dict[str, Any] | None = None,
        bgm_fallback: str = "",
        cover: dict[str, Any] | None = None,
    ) -> tuple[str, str | None]:
        """统一图片解析：同类型（poster/backdrop）同语言分组，不跨类型裁切/借用。
        顺序：单作品覆盖 → TMDB 语言链（无语言偏好：无字 → 日文 → 中文；其他偏好：自身 → 无字 → 日文 → 中文；
        仅当前语言 0 张时才进入下一语言，当前语言有候选但数量不足仍在当前语言内选择）
        → AniList 同类型 → BGM（仅海报）→ 占位。
        首次安装无 TMDB Key 且未自定义偏好时默认优先 BGM。
        """
        images = images or {}
        cover = cover or self.cover_prefs()
        try:
            bgm_key = str(int(item.get("bgm") or 0) or "")
        except (TypeError, ValueError):
            bgm_key = ""
        if bgm_key:
            ov = (cover.get("overrides") or {}).get(bgm_key, {}).get(cat)
            if isinstance(ov, str) and ov:
                return ov, "custom"
        candidates = sel.candidate_map(item, cat, images)
        lang_pref = prefs.get(cat + "_lang", "none")
        anilist = item.get(cat + "_anilist")
        if not (isinstance(anilist, str) and anilist):
            anilist = ""
        bgm = bgm_fallback
        if cat == "poster" and not bgm:
            bgm = item.get("poster_bgm") if isinstance(item.get("poster_bgm"), str) else ""
        if not bgm and cat == "poster" and isinstance(item.get("subject"), dict):
            simg = item["subject"].get("images") if isinstance(item["subject"].get("images"), dict) else {}
            bgm = simg.get("large") or simg.get("medium") or simg.get("common") or ""
        # 首次安装/升级无 TMDB Key 且未自定义偏好：默认优先 BGM 图片
        if cat == "poster" and not self.has_tmdb_key() and not self.prefs_customized() and bgm:
            return str(bgm), "bgm"
        p = sel.pick_lang_art_selected(
            candidates,
            lang_pref,
            cover.get("selection") or {},
            key=bgm_key or "anon",
            cat=cat,
        )
        if p:
            return p, "tmdb"
        if anilist:
            return anilist, "anilist"
        if cat == "poster" and bgm:
            return str(bgm), "bgm"
        return "", None

    def apply_image_prefs(
        self,
        item: dict[str, Any],
        prefs: dict[str, str] | None = None,
        cover: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """按统一图片解析器选择竖图/横图（同尺寸回退，不裁切、不跨类型）。"""
        prefs = prefs or self.tmdb_prefs()
        cover = cover or self.cover_prefs()
        out = dict(item)
        poster, pfrom = self.resolve_image(item, "poster", prefs, cover=cover)
        backdrop, bfrom = self.resolve_image(item, "backdrop", prefs, cover=cover)
        out["poster"] = poster
        out["backdrop"] = backdrop
        out["poster_from"] = pfrom
        out["backdrop_from"] = bfrom
        return out

    def collection_posters(self, items: list[tuple[int, str]]) -> dict[int, str]:
        """按统一图片解析器为收藏列表解析海报；未开启开关时仅应用单作品自定义覆盖。"""
        cover = self.cover_prefs()
        overrides = cover.get("overrides") or {}
        if not cover.get("collection_use_tmdb"):
            out: dict[int, str] = {}
            for bgm, _original in items:
                ov = (overrides.get(str(bgm)) or {}).get("poster")
                if isinstance(ov, str) and ov:
                    out[int(bgm)] = ov
            return out
        prefs = self.tmdb_prefs()
        idx_items = self._load_index_items()
        out: dict[int, str] = {}
        for bgm, original in items:
            it = idx_items.get(str(bgm))
            if not isinstance(it, dict):
                ov = (overrides.get(str(bgm)) or {}).get("poster")
                if isinstance(ov, str) and ov:
                    out[int(bgm)] = ov
                continue
            merged = dict(it)
            if original and not merged.get("poster_bgm"):
                merged["poster_bgm"] = original
            poster, _ = self.resolve_image(merged, "poster", prefs, cover=cover)
            if poster:
                out[int(bgm)] = poster
        return out

    # ------------------------------------------------------------------ 候选 / 搜索
    async def cover_candidates(self, bgm: int) -> dict[str, Any]:
        meta_dir = self._current_meta_dir()
        path = meta_dir / ("%d.json" % bgm)
        if not path.is_file():
            raise ServiceError("元数据还没准备好")
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError) as exc:
            raise ServiceError("元数据读取失败") from exc
        choices: dict[str, Any] = {}
        try:
            idx = json.loads((meta_dir / "index.json").read_text("utf-8"))
            it = (idx.get("items") or {}).get(str(bgm)) or {}
        except (OSError, ValueError):
            it = {}
        images = data.get("images") if isinstance(data.get("images"), dict) else {}
        for cat in sel.CATS:
            raw_cat = data.get("cover_choices", {}).get(cat) if isinstance(data.get("cover_choices"), dict) else None
            result: dict[str, list[dict[str, Any]]] = {}
            if isinstance(raw_cat, dict):
                for lang, arr in raw_cat.items():
                    if not isinstance(arr, list):
                        continue
                    items = []
                    for x in arr:
                        if isinstance(x, dict) and isinstance(x.get("path"), str) and x["path"]:
                            items.append({k: x.get(k) for k in ("path", "w", "h", "vote", "votes")})
                        elif isinstance(x, str) and x:
                            items.append({"path": x, "w": 0, "h": 0, "vote": 0, "votes": 0})
                    if items:
                        result[str(lang or "")] = items[:10]
            if not result:
                for lang, paths in sel.candidate_map(it, cat, images).items():
                    result[lang] = [{"path": p, "w": 0, "h": 0, "vote": 0, "votes": 0} for p in paths[:10]]
            choices[cat] = result
        cover = self.cover_prefs()
        return {
            "ok": True,
            "bgm": bgm,
            "name": data.get("name_cn") or data.get("name") or str(bgm),
            "candidates": choices,
            "override": (cover.get("overrides") or {}).get(str(bgm), {}),
            "prefs": cover,
        }

    async def cover_search(self, q: str) -> dict[str, Any]:
        keyword = (q or "").strip()
        if not keyword or len(keyword) > 60:
            raise ServiceError("请输入 1-60 字的作品名称")
        idx_items = self._load_index_items()
        needle = textmatch.norm_name(keyword)
        results: list[tuple[int, dict[str, Any]]] = []
        for key, it in idx_items.items():
            if not isinstance(it, dict):
                continue
            names = [it.get("name"), it.get("name_cn")]
            if isinstance(it.get("aliases"), list):
                names.extend(it.get("aliases") or [])
            if isinstance(it.get("tmdb_titles"), list):
                names.extend(it.get("tmdb_titles") or [])
            norm_names = [textmatch.norm_name(x) for x in names if isinstance(x, str) and x.strip()]
            if not any(needle in n for n in norm_names if n):
                continue
            try:
                bgm = int(it.get("bgm") or key)
            except (TypeError, ValueError):
                continue
            exact = any(needle == n for n in norm_names)
            starts = any(n.startswith(needle) for n in norm_names)
            rank_score = 0 if exact else (1 if starts else 2)
            try:
                score = float(it.get("score") or 0)
            except (TypeError, ValueError):
                score = 0.0
            date = str(it.get("date") or "")
            targets = it.get("tmdb") if isinstance(it.get("tmdb"), list) else []
            tmdb_refs = []
            for t in targets:
                if isinstance(t, dict) and t.get("kind") and t.get("id"):
                    tmdb_refs.append({"kind": str(t.get("kind")), "id": int(t.get("id")), "season": t.get("season")})
            row = {
                "bgm": bgm,
                "name": it.get("name") or "",
                "name_cn": it.get("name_cn") or "",
                "year": date[:4] if date else "",
                "date": date,
                "score": score or None,
                "poster": it.get("poster") or "",
                "mapped": bool(targets),
                "tmdb": tmdb_refs,
            }
            results.append((rank_score, row))
        results.sort(key=lambda pair: (pair[0], -(pair[1].get("score") or 0), -pair[1]["bgm"]))
        return {"ok": True, "items": [row for _, row in results[:20]]}

    # ------------------------------------------------------------------ 偏好写入
    async def set_cover_ranks(self, ranks: Any) -> dict[str, Any]:
        if not isinstance(ranks, dict):
            raise ServiceError("封面排名配置不合法")
        data = self.cover_prefs()
        for cat in sel.CATS:
            src = ranks.get(cat)
            if src is None:
                continue
            if not isinstance(src, dict):
                raise ServiceError("封面排名配置不合法")
            for lang in sel.LANGS:
                if lang not in src:
                    continue
                v = src.get(lang)
                if isinstance(v, bool) or not isinstance(v, int) or v < 1 or v > 10:
                    raise ServiceError("候选排名只能是 1-10")
                cell = dict(data["selection"][cat][lang])
                cell["mode"] = "fixed"
                cell["rank"] = v
                data["selection"][cat][lang] = cell
                data["ranks"][cat][lang] = v
        self.save_cover_prefs(data)
        return {"ok": True, "prefs": self.cover_prefs()}

    async def set_cover_selection(self, selection: Any) -> dict[str, Any]:
        if not isinstance(selection, dict):
            raise ServiceError("封面选择策略配置不合法")
        data = self.cover_prefs()
        for cat in sel.CATS:
            src = selection.get(cat)
            if src is None:
                continue
            if not isinstance(src, dict):
                raise ServiceError("封面选择策略配置不合法")
            for lang in sel.LANGS:
                if lang not in src:
                    continue
                data["selection"][cat][lang] = sel.normalize_selection_cell(src.get(lang), strict=True)
        data["ranks"] = sel.selection_ranks(data["selection"])
        self.save_cover_prefs(data)
        return {"ok": True, "prefs": self.cover_prefs()}

    async def set_collection_cover_source(self, use_tmdb: Any) -> dict[str, Any]:
        if not isinstance(use_tmdb, bool):
            raise ServiceError("开关参数需为布尔值")
        data = self.cover_prefs()
        data["collection_use_tmdb"] = use_tmdb
        self.save_cover_prefs(data)
        return {"ok": True, "collection_use_tmdb": use_tmdb, "prefs": self.cover_prefs()}

    async def set_cover_override(self, bgm: int, poster: Any = None, backdrop: Any = None) -> dict[str, Any]:
        try:
            bgm = int(bgm)
        except (TypeError, ValueError) as exc:
            raise ServiceError("bgm 不合法") from exc
        if bgm <= 0:
            raise ServiceError("bgm 不合法")
        cand = await self.cover_candidates(bgm)
        valid: dict[str, set[str]] = {
            cat: {x["path"] for arr in (cand["candidates"].get(cat) or {}).values() for x in arr if x.get("path")}
            for cat in sel.CATS
        }
        data = self.cover_prefs()
        rec = dict((data.get("overrides") or {}).get(str(bgm)) or {})
        for cat, val in (("poster", poster), ("backdrop", backdrop)):
            if val is None:
                continue
            if val == "":
                rec.pop(cat, None)
                continue
            if not isinstance(val, str) or val not in valid[cat]:
                raise ServiceError("只能选择该作品的候选图片")
            rec[cat] = val
        if rec:
            data["overrides"][str(bgm)] = rec
        else:
            data["overrides"].pop(str(bgm), None)
        data["active_scheme"] = ""
        self.save_cover_prefs(data)
        return {"ok": True, "bgm": bgm, "override": rec, "prefs": data}

    async def save_cover_scheme(self, name: str) -> dict[str, Any]:
        nm = (name or "").strip()
        if not nm or len(nm) > 40:
            raise ServiceError("方案名称需为 1-40 个字")
        data = self.cover_prefs()
        data["schemes"][nm] = {
            "selection": json.loads(json.dumps(data["selection"])),
            "ranks": json.loads(json.dumps(data["ranks"])),
            "overrides": json.loads(json.dumps(data["overrides"])),
            "updated_at": int(time.time()),
        }
        data["active_scheme"] = nm
        self.save_cover_prefs(data)
        return {"ok": True, "name": nm, "prefs": self.cover_prefs()}

    async def apply_cover_scheme(self, name: str) -> dict[str, Any]:
        nm = (name or "").strip()
        data = self.cover_prefs()
        scheme = data["schemes"].get(nm)
        if not isinstance(scheme, dict):
            raise ServiceError("方案不存在")
        selection = sel.normalize_selection(scheme.get("selection"), scheme.get("ranks"))
        data["selection"] = selection
        data["ranks"] = sel.selection_ranks(selection)
        data["overrides"] = json.loads(json.dumps(scheme.get("overrides") or {}))
        data["active_scheme"] = nm
        self.save_cover_prefs(data)
        return {"ok": True, "prefs": self.cover_prefs()}

    async def delete_cover_scheme(self, name: str) -> dict[str, Any]:
        nm = (name or "").strip()
        data = self.cover_prefs()
        if nm not in data["schemes"]:
            raise ServiceError("方案不存在")
        data["schemes"].pop(nm, None)
        if data.get("active_scheme") == nm:
            data["active_scheme"] = ""
        self.save_cover_prefs(data)
        return {"ok": True, "prefs": self.cover_prefs()}

    async def reset_cover_prefs(self) -> dict[str, Any]:
        data = cover_prefs_default()
        self.save_cover_prefs(data)
        return {"ok": True, "prefs": self.cover_prefs()}