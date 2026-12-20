"""番剧命名规则：把发布组的原始文件名规范化成目标结构。

目标结构（与用户给定的一致）::

    anime/
    └── Series Name/
        ├── [Group] Series Name - S01E01 [CHS-JP] [1080p].mkv
        └── [Group] Series Name - S01E02-E03 [CHS-JP] [1080p].mkv
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

VIDEO_EXT = {".mkv", ".mp4", ".avi", ".ts", ".m2ts", ".flv", ".webm", ".rmvb", ".mov"}
SUBTITLE_EXT = {".ass", ".ssa", ".srt", ".vtt", ".sub", ".idx", ".sup"}

_GROUP_RE = re.compile(r"^\s*[\[【]([^\]】]{1,40})[\]】]")
_RES_RE = re.compile(r"(?i)(\d{3,4})\s*[pP]\b")
_BRACKET_RE = re.compile(r"[\[【(（][^\]】)）]*[\]】)）]")

_SUB_TOKENS = {
    "CHS": ("CHS", "GB", "SC", "简", "简体", "简中", "简繁", "CHS&JPN", "CHS-JP"),
    "CHT": ("CHT", "BIG5", "TC", "繁", "繁體", "繁中", "CHT&JPN"),
    "JP": ("JP", "JPN", "JAP", "日语", "日語"),
}

# 订阅规则用的字幕分类候选（中文标签存进规则，匹配时由 classify_subtitles 生成）
SUBTITLE_LANG_TAGS = ("简日", "繁日", "简繁", "简繁日", "简中", "繁中", "日文")
SUBTITLE_MODE_TAGS = ("双语", "单语")
SUBTITLE_EFFECT_TAGS = ("ASS",)
SUBTITLE_ALL_TAGS = SUBTITLE_LANG_TAGS + SUBTITLE_MODE_TAGS + SUBTITLE_EFFECT_TAGS


def detect_subtitle_languages(text: str) -> list[str]:
    """从原始发布名判断出现过的字幕语言（CHS / CHT / JP），支持简日、繁日、简繁等组合写法。"""
    t = text or ""
    u = t.upper()
    langs: list[str] = []
    chs = re.search(
        r"CHS|CHS-JP|CHS&JPN|JPSC|ZH[-_]?(?:HANS|CN|SG)|ZHS|(?<![A-Z])GB(?![A-Z])|(?<![A-Z])SC(?![A-Z])|简体|簡體|简中|簡中|简繁|簡繁|简日|簡日|简繁日|簡繁日",
        u,
    )
    cht = re.search(
        r"CHT|CHT-JP|CHT&JPN|JPTC|ZH[-_]?(?:HANT|TW|HK)|ZHT|BIG5|(?<![A-Z])TC(?![A-Z])|繁体|繁體|繁中|繁日|简繁|簡繁|简繁日|簡繁日",
        u,
    )
    jp = re.search(
        r"(?<![A-Z])JP(?![A-Z])|JPN|JAP|JPSC|JPTC|日语|日語|简日|簡日|繁日|简繁日|簡繁日|CHS-JP|CHS&JPN|CHT-JP|CHT&JPN|中日|日中",
        u,
    )
    if chs:
        langs.append("CHS")
    if cht:
        langs.append("CHT")
    if jp:
        langs.append("JP")
    return langs


def classify_subtitles(text: str) -> list[str]:
    """发布名的字幕分类标签：语言组合 + 双语/单语 + ASS（特效）。

    例：'[ANi] 乱马 - 01 [简日双语][ASS]' -> ['简日', '双语', 'ASS']
    """
    langs = set(detect_subtitle_languages(text))
    tags: list[str] = []
    if {"CHS", "CHT", "JP"} <= langs:
        tags.append("简繁日")
    elif "CHS" in langs and "JP" in langs:
        tags.append("简日")
    elif "CHT" in langs and "JP" in langs:
        tags.append("繁日")
    elif {"CHS", "CHT"} <= langs:
        tags.append("简繁")
    elif "CHS" in langs:
        tags.append("简中")
    elif "CHT" in langs:
        tags.append("繁中")
    elif "JP" in langs:
        tags.append("日文")
    if len(langs) >= 2:
        tags.append("双语")
    elif len(langs) == 1:
        tags.append("单语")
    if re.search(r"(?i)(?<![A-Z0-9])ASS(?![A-Z0-9])|特效", text or ""):
        tags.append("ASS")
    return tags

_CN_NUM = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
    "十": 10, "十一": 11, "十二": 12, "十三": 13, "十四": 14, "十五": 15, "十六": 16,
    "十七": 17, "十八": 18, "十九": 19, "二十": 20,
}


def season_from_title(title: str) -> int | None:
    """从番剧/发布标题里识别季数（第X季 / 第X期 / 第X部 / Season N / 2nd Season / S01）。"""
    t = title or ""
    m = re.search(r"第\s*([一二三四五六七八九十]{1,3}|\d{1,2})\s*[季期部]", t)
    if m:
        g = m.group(1)
        if g.isdigit():
            return int(g)
        return _CN_NUM.get(g)
    m = re.search(r"(?i)(\d{1,2})(?:nd|rd|th)\s*season", t)
    if m:
        return int(m.group(1))
    m = re.search(r"(?i)(?:season\s*)(\d{1,2})(?!\d)", t)
    if m:
        return int(m.group(1))
    m = re.search(r"(?i)(?:^|[\s\[\]【】])S(\d{1,2})(?:v\d)?(?:[\s\]】]|$)", t)
    if m:
        return int(m.group(1))
    return None


_SEASON_EP = re.compile(
    r"(?i)(?<![A-Za-z0-9])S(\d{1,2})[\s._-]*E(?:P)?(\d{1,4})(?:[\s._-]*(?:-|~|–|—)[\s._-]*E?(\d{1,4}))?"
)
_DASH_EP = re.compile(
    r"(?:\s-\s|\s-\s*|\s第|\sEP|\sEp|\sep|\s)(\d{1,4})(?:[.\-~](\d{1,4}))?(?:v\d)?(?=$|[\s\[\]()（）._+-])"
)
_EP_CN = re.compile(r"第\s*(\d{1,4})\s*(?:[-~–—]\s*(\d{1,4})\s*)?[话話集]")
# [12] / [11(59)] / [01-02] / [12v2] 都算集数；[1080p] 之类靠分辨率白名单排除
_BRACKET_EP = re.compile(
    r"(?i)[\[【](\d{1,4})(?:\(\d{1,4}\))?(?:[.\-~](\d{1,4}))?(?:v\d)?[\]】]"
)

_SEASON_ONLY = re.compile(r"(?i)(?:^|[\s\[\]【】])(?:S|Season\s*)(\d{1,2})(?:[\s\]】]|$)")

_ALL_CN = re.compile(r"全\s*(\d{1,4})\s*[话話集]")
_BATCH_RE = re.compile(
    r"(合集|全集|全[话話]|(?<![A-Za-z])BATCH(?![A-Za-z])|(?<![A-Za-z])COMPLETE(?![A-Za-z])|"
    r"(?<![A-Za-z])FIN(?![A-Za-z])|(?<![A-Za-z])TV\s*[.\-_ ]*\d{1,4}\s*[-~–—]\s*\d{1,4}(?!\d))",
    re.I,
)

_TECH_WORDS = (
    "webrip", "web-dl", "webdl", "bluray", "bdrip", "bd", "hdtv", "hevc", "avc",
    "aac", "flac", "10bit", "8bit", "x264", "x265", "h264", "h265", "mp4", "mkv",
    "chs", "cht", "gb", "big5", "jpn", "jap", "sc", "tc", "简", "繁", "内封",
    "字幕", "baha", "bilibili", "viutv", "cr", "netflix", "amzn", "内嵌",
)
_KNOWN_RES = {"480", "576", "720", "1080", "1440", "2160"}


@dataclass
class ReleaseInfo:
    raw: str
    group: str = ""
    season: int | None = None
    episode: int | None = None
    episode_end: int | None = None
    is_batch: bool = False
    resolution: str = ""
    subs: list[str] = field(default_factory=list)
    stem: str = ""
    ext: str = ""
    title_hint: str = ""


def _split_ext(name: str) -> tuple[str, str]:
    stem, dot, ext = name.rpartition(".")
    if not stem or not dot:
        return name, ""
    suffix = "." + ext
    if suffix.lower() in VIDEO_EXT or suffix.lower() in SUBTITLE_EXT:
        return stem, suffix.lower()
    return name, ""


def _is_tag(chunk: str) -> bool:
    low = chunk.lower()
    if any(ch.isdigit() for ch in chunk):
        return True
    return any(word in low for word in _TECH_WORDS)


def _clean_title(text: str) -> str:
    text = _BRACKET_RE.sub(" ", text)
    for word in _TECH_WORDS:
        text = re.sub(rf"(?i)(?<![A-Za-z0-9]){re.escape(word)}(?![A-Za-z0-9])", " ", text)
    text = re.sub(r"[/／|｜]", " ", text)
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip(" ._-~")


def parse_release(name: str) -> ReleaseInfo:
    """解析发布名（传入纯文件名；带目录时只保留最后一段）。"""
    raw = name.strip()
    # 只处理文件名：番剧标题里本身可能带 "/"，因此不做路径切分
    stem, ext = _split_ext(raw.rstrip("/"))

    info = ReleaseInfo(raw=raw, stem=stem, ext=ext)

    body = stem
    m = _GROUP_RE.match(body)
    if m:
        info.group = m.group(1).strip()
        body = body[m.end():].lstrip(" -_")

    m = _RES_RE.search(stem)
    if m and m.group(1) in _KNOWN_RES:
        info.resolution = f"{m.group(1)}p"
    else:
        # 1280x720 / 1920×1080 这种写法
        dim = re.search(r"(?<!\d)(\d{3,4})\s*[x×]\s*(\d{3,4})(?!\d)", stem)
        if dim and dim.group(2) in _KNOWN_RES:
            info.resolution = f"{dim.group(2)}p"

    info.subs = detect_subtitle_languages(stem)

    consumed: list[tuple[int, int]] = []
    m = _SEASON_EP.search(body)
    if m:
        info.season = int(m.group(1))
        info.episode = int(m.group(2))
        if m.group(3):
            info.episode_end = int(m.group(3))
        consumed.append((m.start(), m.end()))
    else:
        m = _EP_CN.search(body)
        if m:
            info.episode = int(m.group(1))
            if m.group(2):
                info.episode_end = int(m.group(2))
            consumed.append((m.start(), m.end()))
        else:
            m = _DASH_EP.search(body)
            if m and int(m.group(1)) < 5000:
                info.episode = int(m.group(1))
                if m.group(2):
                    info.episode_end = int(m.group(2))
                consumed.append((m.start(), m.end()))
            else:
                for bm in _BRACKET_EP.finditer(body):
                    if bm.group(1) in _KNOWN_RES:
                        continue
                    info.episode = int(bm.group(1))
                    if bm.group(2):
                        info.episode_end = int(bm.group(2))
                    consumed.append((bm.start(), bm.end()))
                    break

    if info.episode is not None and info.episode_end is not None and info.episode_end > info.episode:
        info.is_batch = True
    m_all = _ALL_CN.search(body)
    if m_all:
        # 只标记合集，不假定从第 1 集开始（跨季合集可能从 13/25 等大集号开始）
        info.is_batch = True
    if _BATCH_RE.search(stem):
        info.is_batch = True
        if info.episode is None:
            # [13-24合集] 等括号内区间不会被普通集号正则命中，补一次范围提取
            mr = re.search(r"(?<!\d)(\d{1,4})\s*[-~–—]\s*(\d{1,4})(?!\d)", stem)
            if mr:
                a, b = int(mr.group(1)), int(mr.group(2))
                if 1 <= a < b <= 5000:
                    info.episode, info.episode_end = a, b
    if info.season is None:
        info.season = season_from_title(stem)
    if info.season is None:
        m = _SEASON_ONLY.search(stem)
        if m:
            info.season = int(m.group(1))

    title_part = body
    for start, end in sorted(consumed, reverse=True):
        title_part = title_part[:start] + " " + title_part[end:]

    cleaned = []
    for chunk in _split_top_level_brackets(title_part):
        if chunk.startswith("[") or chunk.startswith("【"):
            if _is_tag(chunk.strip("[]【】 ")):
                continue
            cleaned.append(chunk.strip("[]【】 "))
        else:
            cleaned.append(chunk)
    info.title_hint = _clean_title(" ".join(cleaned))
    return info


def _split_top_level_brackets(text: str) -> list[str]:
    """把文本拆成「括号块」与「普通文本块」，用于剔除标签、保留剧名。"""
    out, buf, depth = [], "", 0
    for ch in text:
        if ch in "[(（【":
            if depth == 0 and buf.strip():
                out.append(buf)
                buf = ""
            depth += 1
            buf += ch
        elif ch in "])）】":
            depth = max(0, depth - 1)
            buf += ch
            if depth == 0:
                out.append(buf)
                buf = ""
        else:
            buf += ch
    if buf.strip():
        out.append(buf)
    return out


def _norm_subs(subs: list[str]) -> str:
    has_chs = "CHS" in subs
    has_cht = "CHT" in subs
    if has_chs and has_cht:
        return "CHS&CHT"
    if has_cht:
        return "CHT"
    return "CHS"


def build_episode_name(series_title: str, info: ReleaseInfo, season: int | None = None) -> str:
    """生成目标文件名，如 ``[Group] Series Name - S01E02-E03 [CHS-JP] [1080p].mkv``。"""
    title = (series_title or info.title_hint or "Unknown").strip()
    title = re.sub(r"[\\/:*?\"<>|]", " ", title)
    title = re.sub(r"\s{2,}", " ", title).strip()

    s = season or info.season or 1
    parts: list[str] = []
    if info.group:
        parts.append(f"[{info.group}]")
    if info.episode is None:
        parts.append(title)
    else:
        ep = f"S{s:02d}E{info.episode:02d}"
        if info.episode_end and info.episode_end > info.episode:
            ep += f"-E{info.episode_end:02d}"
        parts.append(f"{title} - {ep}")
    parts.append(f"[{_norm_subs(info.subs)}-JP]")
    if info.resolution:
        parts.append(f"[{info.resolution}]")
    return " ".join(parts) + info.ext


def is_video(name: str) -> bool:
    return any(name.lower().endswith(ext) for ext in VIDEO_EXT)


def is_subtitle(name: str) -> bool:
    return any(name.lower().endswith(ext) for ext in SUBTITLE_EXT)


def subtitle_lang_tag(name: str) -> str:
    """从字幕文件名提取简短语言标签，用于同一视频对应多条外挂字幕时区分。"""
    langs = detect_subtitle_languages(name)
    if "CHS" in langs and "CHT" in langs:
        base = "CHS&CHT"
    elif "CHS" in langs and "JP" in langs:
        base = "CHS&JP"
    elif "CHT" in langs and "JP" in langs:
        base = "CHT&JP"
    elif "CHS" in langs:
        base = "CHS"
    elif "CHT" in langs:
        base = "CHT"
    elif "JP" in langs:
        base = "JP"
    else:
        base = ""
    # 文件名可能带额外版本记号（如 特效 / v2 / 修正），保留下来减少冲突
    extra = []
    if re.search(r"特效", name or ""):
        extra.append("特效")
    m = re.search(r"(?i)(?<![A-Z0-9])v(\d)(?![A-Z0-9])", name or "")
    if m:
        extra.append(f"v{m.group(1)}")
    return "&".join([x for x in [base, *extra] if x])


def needs_rename(current: str, info: ReleaseInfo, series_title: str, season: int | None = None) -> str | None:
    """返回目标名；已经符合规则时返回 None。"""
    target = build_episode_name(series_title, info, season)
    return None if target == current else target