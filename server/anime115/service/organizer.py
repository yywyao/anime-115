"""转存完成后的文件、目录与字幕整理（从 Engine 抽出，保持单一职责）。"""
from __future__ import annotations

import re
from typing import Any

from . import naming
from .clients import PanClient, ServiceError
from .textmatch import norm_name as _norm_name

GROUP_ALIASES = {
    "雪飘工作室": {"flsnow"},
    "喵萌奶茶屋": {"nekomoekissaten", "nekomoe"},
    "樱都字幕组": {"sakurato"},
    "千夏字幕组": {"airota"},
    "北宇治字幕组": {"kitaujisub"},
    "星空字幕组": {"xksub"},
    "悠哈璃羽字幕社": {"uhawings"},
    "幻樱字幕组": {"hysub"},
    "天使动漫论坛": {"tsdm"},
    "字幕组": set(),
}


class OrganizeRetry(Exception):
    """网盘目录刚出现但内容尚未刷新，保持任务队列并在稍后重试整理。"""


async def organize_entry(engine: Any, entry: dict[str, Any], alist: PanClient) -> list[str]:
    """任务完成后在 115 上把新增文件改成规范名（直接改名，不复制、不覆盖）。"""
    folder = entry["folder"]
    renamed: list[str] = []
    if not engine.config.auto_rename:
        return renamed
    if "before_names" not in entry:
        raise ServiceError("缺少提交前的文件清单，已保留原文件，请手动核对")
    before = {str(x).casefold() for x in (entry.get("before_names") or [])}
    entry_info = naming.parse_release(entry.get("title") or "")
    season = entry.get("season") or entry_info.season or 1
    expected = set(entry.get("refill_episodes") or engine._ep_spans(entry["title"], season)[1])
    raw_group = entry_info.group or ""
    entry_group = _norm_name(raw_group)
    titles = {_norm_name(v) for v in (entry["series"], entry_info.title_hint) if v}
    # 发布标题里的多语言标题（如 “海盗战记 / Vinland Saga”）拆开纳入标题匹配。
    for part in re.split(r"[/／|｜]", entry.get("title") or ""):
        hint = naming.parse_release(part.strip()).title_hint
        if hint:
            titles.add(_norm_name(hint))
    titles = {t for t in titles if t}

    def group_parts(value: str) -> set[str]:
        return {p for p in (_norm_name(x) for x in re.split(r"[&/+＋、,，×|｜\s]+", value or "")) if len(p) >= 4}

    def groups_compatible(a: str, b: str) -> bool:
        na, nb = _norm_name(a), _norm_name(b)
        if not na or not nb:
            return False
        if (na == nb or nb in GROUP_ALIASES.get(na, set())
                or na in GROUP_ALIASES.get(nb, set())):
            return True
        # 联合字幕组（如 “豌豆字幕组&LoliHouse” / “BeanSub&LoliHouse”）共享一个有效组名。
        return bool(group_parts(a) & group_parts(b))

    def title_matches(hint: str) -> bool:
        c = _norm_name(hint)
        if not c:
            return False
        for t in titles:
            if c == t or (len(c) >= 4 and (c in t or t in c)):
                return True
        return False

    def owned(name: str, *, subtitle: bool = False) -> bool:
        clean = name.strip()
        if not clean or "/" in clean or "\\" in clean or clean in {".", ".."}:
            return False
        info = naming.parse_release(clean)
        if info.season and info.season != season:
            return False
        if info.resolution and entry_info.resolution and info.resolution != entry_info.resolution:
            return False
        if not subtitle and info.stem == entry_info.stem:
            return True
        eps = engine._ep_spans(clean, season)[1]
        same_group = groups_compatible(raw_group, info.group)
        same_title = title_matches(info.title_hint)
        if same_group and (same_title or (eps and eps <= expected)):
            if subtitle and not eps:
                return True  # 仅允许下面的唯一视频匹配
            return True
        if same_title and not info.group and eps and eps <= expected:
            return True
        return False

    def title_episode_matches(name: str) -> bool:
        """单集文件被其他压制组转载时，仅凭标题 + 集号确认归属；由调用方限制为唯一新增视频。"""
        info = naming.parse_release(name.strip())
        if info.season and info.season != season:
            return False
        if info.resolution and entry_info.resolution and info.resolution != entry_info.resolution:
            return False
        eps = engine._ep_spans(name.strip(), season)[1]
        return title_matches(info.title_hint) and bool(eps) and eps <= expected

    def archive_label(name: str) -> str | None:
        low = name.lower()
        if not any(low.endswith(ext) for ext in (".zip", ".rar", ".7z", ".tar", ".gz")):
            return None
        probe = re.sub(r"^\s*[\[【][^\]】]*[\]】]", "", name)
        if re.search(r"(?i)subtitle|(?<![a-z])subs?(?![a-z])|字幕", probe):
            return "Subtitles"
        if re.search(r"(?i)font|字体|字體", probe):
            return "Fonts"
        return None

    def safe_dir(name: str) -> bool:
        return bool(name) and "/" not in name and "\\" not in name and name not in {".", ".."}

    list_cache: dict[str, list[dict[str, Any]]] = {folder: await alist.fs_list(folder)}

    async def list_cached(path: str) -> list[dict[str, Any]]:
        if path not in list_cache:
            list_cache[path] = await alist.fs_list(path)
        return list_cache[path]

    async def videos_below(rows: list[dict[str, Any]], base: str, depth: int = 1) -> list[Any]:
        infos = [naming.parse_release(r["name"]) for r in rows
                 if not r.get("is_dir") and naming.is_video(r["name"])]
        if depth > 0:
            for r in rows:
                if r.get("is_dir") and safe_dir(r["name"]):
                    sub = await list_cached(f"{base}/{r['name']}")
                    infos.extend(await videos_below(sub, f"{base}/{r['name']}", depth - 1))
        return infos

    async def collection_dir_owned(name: str, rows: list[dict[str, Any]], path: str) -> bool:
        """新增外层目录名不标准时，按目录内视频的组/集号/标题与本任务交叉确认归属。"""
        info = naming.parse_release(name)
        if not (groups_compatible(raw_group, info.group) or title_matches(info.title_hint)
                or title_matches(name)):
            return False
        vinfos = await videos_below(rows, path, 1)
        if not vinfos:
            return False
        eps = [i.episode for i in vinfos]
        if any(ep is None for ep in eps):
            return False
        vset = set(eps)
        if not vset:
            return False
        if expected and not vset <= expected:
            return False
        if expected and not entry_info.is_batch and len(vset) > 1:
            return False
        resolutions = {i.resolution for i in vinfos if i.resolution}
        if entry_info.resolution and resolutions and entry_info.resolution not in resolutions:
            return False
        return True

    # 只处理提交时不存在的路径。外层新增目录先按名称/别名识别；名称不标准时
    # 再校验内容（本任务集号范围 + 字幕组/标题），避免触碰其他作品或旧目录。
    directories: list[tuple[str, list[dict[str, Any]], bool, bool]] = [
        (folder, list_cache[folder], False, False)
    ]
    seen_dirs = {folder}
    root_rows = list_cache[folder]
    for row in root_rows:
        name = row["name"]
        if not (row.get("is_dir") and safe_dir(name) and name.casefold() not in before):
            continue
        path = f"{folder}/{name}"
        if path in seen_dirs:
            continue
        seen_dirs.add(path)
        rows = await list_cached(path)
        info = naming.parse_release(name)
        potential = (
            owned(name)
            or bool(re.fullmatch(r"[0-9a-fA-F]{40}", name))
            or groups_compatible(raw_group, info.group)
            or title_matches(info.title_hint)
            or title_matches(name)
        )
        if potential and not rows:
            raise OrganizeRetry("下载完成，等待网盘目录内容刷新")
        accepted = (owned(name) or bool(re.fullmatch(r"[0-9a-fA-F]{40}", name))
                    or await collection_dir_owned(name, rows, path))
        if not accepted:
            if potential:
                vinfos = await videos_below(rows, path, 1)
                if not vinfos:
                    raise OrganizeRetry("下载完成，等待网盘目录内容刷新")
            continue
        queue: list[tuple[str, list[dict[str, Any]], int]] = [(path, rows, 0)]
        while queue:
            cur_path, cur_rows, depth = queue.pop(0)
            # 新外层目录已确认归属本任务，其下所有层级都是本次转存内容，允许直接整理。
            directories.append((cur_path, cur_rows, depth == 0, True))
            if depth >= 2:
                continue
            for child in cur_rows:
                cname = child["name"]
                if not (child.get("is_dir") and safe_dir(cname)):
                    continue
                cpath = f"{cur_path}/{cname}"
                if cpath in seen_dirs:
                    continue
                seen_dirs.add(cpath)
                queue.append((cpath, await list_cached(cpath), depth + 1))

    for rel_dir, rows, in_new_dir, trusted in directories:
        existing = {r["name"].casefold() for r in rows}
        files = [r["name"] for r in rows if not r.get("is_dir")
                 and (rel_dir != folder or r["name"].casefold() not in before)]
        video_names = [f for f in files if naming.is_video(f)]
        single_new_root_video = rel_dir == folder and len(video_names) == 1
        video_targets: list[tuple[int | None, str, str]] = []
        video_renames: list[tuple[str, str]] = []
        all_video_eps: set[int | None] = set()
        for name in video_names:
            info = naming.parse_release(name)
            all_video_eps.add(info.episode)
            if not (trusted or owned(name) or (single_new_root_video and title_episode_matches(name))):
                continue
            if info.episode is None and len(video_names) > 1:
                continue  # 多文件合集里无法解析集号的视频保留原名，避免互相覆盖
            target = name
            if not (re.search(r"S\d{2}E\d{2}(?:-E\d{2})?", name) and " - " in name):
                build_info = naming.parse_release(name)
                if entry_info.group:
                    build_info.group = entry_info.group  # 统一使用任务侧已知的字幕组显示名
                if not build_info.subs and entry_info.subs:
                    build_info.subs = list(entry_info.subs)
                if not build_info.resolution and entry_info.resolution:
                    build_info.resolution = entry_info.resolution
                target = naming.build_episode_name(entry["series"], build_info, season)
            if target != name:
                if target.casefold() in existing or "/" in target or "\\" in target:
                    raise ServiceError(f"文件名冲突或无效，保留原文件：{name}")
                existing.add(target.casefold())
                video_renames.append((name, target))
            video_targets.append((info.episode, target, info.resolution))

        for old, new in video_renames:
            await alist.fs_rename(f"{rel_dir}/{old}", new)
            renamed.append(new)

        subtitles = [f for f in files if naming.is_subtitle(f) and (
            trusted or owned(f, subtitle=True) or (single_new_root_video and title_episode_matches(f))
        )]
        if subtitles and video_targets:

            def match_video(sub_name: str):
                sinfo = naming.parse_release(sub_name)
                ep = sinfo.episode
                cands = [v for v in video_targets if v[0] == ep] if ep is not None else []
                if not cands and ep is None:
                    if len(all_video_eps) == 1 and None not in all_video_eps and video_targets:
                        cands = list(video_targets)
                if not cands:
                    return None
                if len(cands) > 1 and sinfo.resolution:
                    by_res = [v for v in cands if v[2] == sinfo.resolution]
                    if len(by_res) == 1:
                        return by_res[0]
                return cands[0] if len(cands) == 1 else None

            # 按目标视频归类字幕；同一原文名（仅扩展名不同，如 idx+sub）视为一组
            plans: dict[str, list[tuple[str, str, str]]] = {}
            for name in subtitles:
                hit = match_video(name)
                if not hit:
                    continue
                target_video = hit[1]
                stem = target_video.rsplit(".", 1)[0] if "." in target_video else target_video
                ext = "." + name.rsplit(".", 1)[1].lower()
                # 已经与视频同名前缀（含带语言后缀的版本）直接跳过，保证重复执行幂等
                if name.lower() == (stem + ext).lower() or name.startswith(stem + "."):
                    continue
                logical = name[: -len(ext)].lower()
                plans.setdefault(stem, []).append((name, ext, logical))

            for stem, sub_rows in plans.items():
                logicals = sorted({r[2] for r in sub_rows})
                single = len(logicals) == 1
                tags: dict[str, str] = {}
                if not single:
                    used: set[str] = set()
                    for logical in logicals:
                        sample = next(r[0][: -len(r[1])] for r in sub_rows if r[2] == logical)
                        base = naming.subtitle_lang_tag(sample) or "sub"
                        tag, n = base, 2
                        while tag.lower() in used:
                            tag = f"{base}-{n}"
                            n += 1
                        used.add(tag.lower())
                        tags[logical] = tag
                for name, ext, logical in sub_rows:
                    target = f"{stem}{ext}" if single else f"{stem}.{tags[logical]}{ext}"
                    if target == name:
                        continue
                    if target.casefold() in existing:
                        raise ServiceError(f"字幕文件名冲突，保留原文件：{name}")
                    await alist.fs_rename(f"{rel_dir}/{name}", target)
                    renamed.append(target)
                    existing.add(target.casefold())

        # torrent 自带外层目录：单集用视频 stem；合集用“番剧 + SxxE开始-E结束”规范名。
        if in_new_dir and video_targets:
            dir_name = rel_dir.rsplit("/", 1)[1]
            if len(video_targets) == 1 and not entry_info.is_batch:
                dir_stem = video_targets[0][1].rsplit(".", 1)[0] if "." in video_targets[0][1] else video_targets[0][1]
            else:
                eps = [v[0] for v in video_targets if v[0] is not None]
                first_ep, last_ep = (min(eps), max(eps)) if eps else (None, None)
                dir_info = naming.ReleaseInfo(
                    raw=entry.get("title") or "",
                    group=entry_info.group,
                    season=season,
                    episode=first_ep,
                    episode_end=last_ep if last_ep and first_ep and last_ep > first_ep else None,
                    resolution=entry_info.resolution or next((v[2] for v in video_targets if v[2]), ""),
                    subs=list(entry_info.subs or []),
                    ext="",
                )
                dir_stem = naming.build_episode_name(entry["series"], dir_info, season)

            archive_files: list[tuple[str, str]] = []
            for name in files:
                label = archive_label(name)
                if not label:
                    continue
                ainfo = naming.parse_release(name)
                if not (trusted or owned(name) or groups_compatible(raw_group, ainfo.group)):
                    continue
                ext = "." + name.rsplit(".", 1)[1].lower()
                archive_files.append((name, f"{dir_stem} - {label}{ext}"))

            for old, new in archive_files:
                if new == old:
                    continue
                if new.casefold() in existing or "/" in new or "\\" in new:
                    raise ServiceError(f"字幕/字体压缩包冲突或无效，保留原文件：{old}")
                await alist.fs_rename(f"{rel_dir}/{old}", new)
                renamed.append(new)
                existing.add(new.casefold())

            if dir_stem != dir_name:
                occupied = {r["name"].casefold() for r in await list_cached(folder)}
                if dir_stem.casefold() in occupied:
                    raise ServiceError(f"目录名冲突，保留原目录：{dir_name}")
                await alist.fs_rename(rel_dir, dir_stem)
                renamed.append(dir_stem + "/")

    return list(dict.fromkeys(renamed))

