"""Safe, deterministic filename templates for managed media files.

Templates are data only.  They are never evaluated as Python, shell, or a
path expression.  The organizer still enforces its task-directory scope.
"""
import re
import os

from .errors import AppError


MODES = {"default", "standard", "full", "original", "custom"}
DIRECTORY_MODES = {"series", "season", "custom"}
TOKENS = {
    "series_zh", "series_ja", "series_en", "year", "season", "season_number",
    "episode", "episode_range", "episode_title", "group", "subtitle", "subtitle_code",
    "resolution", "codec", "source", "ext",
}


def _text(value):
    return "" if value is None else str(value).strip()


def vps_subdirectory(value):
    """Validate one portable directory name beneath the organized library path."""
    if isinstance(value, str) and not value.strip():
        return ''
    if (not isinstance(value, str) or len(value) > 80 or value.startswith(('.', ' '))
            or value.endswith(('.', ' ')) or re.search(r'[<>:"/\\|?*\x00-\x1f\x7f]', value)
            or re.fullmatch(r'(?:CON|PRN|AUX|NUL|(?:COM|LPT)[0-9¹²³])(?:\..*)?', value, re.I)):
        raise AppError('INVALID_VPS_SUBDIRECTORY', 'VPS 下载子目录须为 1–80 个字符的安全目录名')
    return value


def validate(config=None):
    """Return a normalized template configuration or raise AppError."""
    if config is not None and not isinstance(config,dict):
        raise AppError('INVALID_RENAME_TEMPLATE','改名模板设置无效')
    value = dict(config or {})
    unknown = set(value) - {"mode", "template", "directory_mode", "directory_template"}
    if unknown:
        raise AppError("INVALID_RENAME_TEMPLATE", "改名模板设置无效")
    mode = _text(value.get("mode") or "default").lower()
    if mode not in MODES:
        raise AppError("INVALID_RENAME_TEMPLATE", "改名模式无效")
    template = value.get("template")
    if template is not None and (not isinstance(template, str) or len(template) > 240):
        raise AppError("INVALID_RENAME_TEMPLATE", "改名模板过长")
    template = template or ""
    directory_mode = _text(value.get("directory_mode") or "series").lower()
    if directory_mode not in DIRECTORY_MODES:
        raise AppError("INVALID_RENAME_TEMPLATE", "目录模式无效")
    directory_template = value.get("directory_template")
    if directory_template is not None and (not isinstance(directory_template, str) or len(directory_template) > 160):
        raise AppError("INVALID_RENAME_TEMPLATE", "目录模板过长")
    if directory_template:
        _validate_tokens(directory_template, allow_ext=False)
    if directory_mode == "custom" and not (directory_template or '').strip():
        raise AppError("INVALID_RENAME_TEMPLATE", "自定义目录需要模板")
    if mode == "custom":
        if not template.strip():
            raise AppError("INVALID_RENAME_TEMPLATE", "自定义模式需要模板")
        _validate_tokens(template, allow_ext=True)
    return {"mode": mode, "template": template, "directory_mode": directory_mode,
            "directory_template": directory_template or ""}


def _validate_tokens(template, *, allow_ext):
    if any(c in template for c in '/\\\x00\r\n'):
        raise AppError("INVALID_RENAME_TEMPLATE", "模板不能包含路径字符")
    fields = re.findall(r"\{([a-z][a-z0-9_]*)\}", template)
    if any(field not in TOKENS or (field == "ext" and not allow_ext) for field in fields):
        raise AppError("INVALID_RENAME_TEMPLATE", "模板包含不支持的变量")
    # A malformed brace must not silently become a literal filename.
    stripped = re.sub(r"\{[a-z][a-z0-9_]*\}", "", template)
    if "{" in stripped or "}" in stripped:
        raise AppError("INVALID_RENAME_TEMPLATE", "模板变量格式无效")


def _codec(title):
    match = re.search(r"(?i)(?:\b|[\[【(（])(?:x264|x265|h[ ._-]?264|h[ ._-]?265|hevc|av1|avc)(?:\b|[\]】)\)）])", _text(title))
    return match.group(0).strip("[【(（ ]") if match else ""


def subtitle_code(version):
    """Return a stable, language-explicit media filename label."""
    return {
        'chs':'CHS', 'cht':'CHT', 'chs-ja':'CHS-JP', 'cht-ja':'CHT-JP',
        'chs-cht':'CHS-CHT', 'chs-cht-ja':'CHS-CHT-JP',
        'zh-ja':'ZH-JP', 'ja':'JP', 'none':'NO-SUBS',
    }.get(str(version or '').casefold(), '')


def values(*, series_zh, work, season, episodes, episode_title="", parsed=None,
           release=None, extension="", source="Mikan"):
    parsed = parsed or {}
    release = release or {}
    work = work or {}
    episodes = list(episodes or [])
    first = episodes[0] if episodes else 0
    last = episodes[-1] if episodes else first
    season_number = f"S{int(season):02d}" if season is not None else ""
    episode = f"E{int(first):02d}" if first else ""
    episode_range = episode if first == last else f"E{int(first):02d}-E{int(last):02d}"
    title = _text(parsed.get("title") or release.get("title") or work.get("title"))
    version = parsed.get("version") or release.get("version")
    from .releases import VERSIONS
    return {
        "series_zh": _text(series_zh),
        "series_ja": _text(work.get("title_original") or work.get("original_title") or work.get("title_japanese")),
        "series_en": _text(work.get("title_english") or work.get("english_title")),
        "year": _text(work.get("year") or work.get("first_air_date") or work.get("air_date"))[:4],
        "season": str(int(season)) if season is not None else "",
        "season_number": season_number,
        "episode": episode,
        "episode_range": episode_range,
        "episode_title": _text(episode_title),
        "group": _text(parsed.get("group") or release.get("group")),
        "subtitle": _text(parsed.get("version_label") or VERSIONS.get(version, "未标注")),
        "subtitle_code": subtitle_code(version),
        "resolution": next((r['resolution'] for r in (parsed,release) if r.get('resolution') not in {None,'','unknown'}),''),
        "codec": next((r['codec'] for r in (parsed,release) if r.get('codec') not in {None,'','unknown'}),_codec(title)),
        "source": _text(parsed.get("source") or release.get("source") or source),
        "ext": _text(extension).lstrip(".").lower(),
    }


def render(config, *, original_name, values_map):
    """Render a basename while keeping extension and path handling external."""
    config = validate(config)
    if config["mode"] == "original":
        return os.path.splitext(original_name)[0]
    if config["mode"] == "custom":
        template = config["template"]
        if template.endswith('.{ext}'):
            template=template[:-6]
    elif config["mode"] in {"standard", "full"}:
        template = "{series_zh} - {season_number}{episode_range}" if values_map.get('episode_range') else '{series_zh}'
        if config["mode"] == "full":
            template += " [{group}] [{subtitle}] [{resolution}] [{codec}] [{source}]"
    else:
        template = "{series_zh} - {season_number}{episode_range} [{group}] [{subtitle_code}] [{resolution}]"
    try:
        result = template.format_map({k: _text(v) for k, v in values_map.items()})
    except (KeyError, ValueError):
        raise AppError("INVALID_RENAME_TEMPLATE", "模板变量格式无效")
    # Each field is cleaned independently by organizer.clean after rendering.
    result = re.sub(r"\s+", " ", result).strip()
    result = re.sub(r"\[\s*\]", "", result)
    result = re.sub(r"\s+", " ", result).strip()
    if not result:
        raise AppError("INVALID_RENAME_TEMPLATE", "模板生成的文件名为空")
    return result


def render_directory(config, *, values_map):
    """Render one safe child directory below the canonical series folder."""
    config = validate(config)
    if config["directory_mode"] == "series":
        return ""
    if config["directory_mode"] == "season":
        season=str(values_map.get('season') or '')
        if not season.isdigit():raise AppError('DIRECTORY_SEASON_REQUIRED','季目录需要已确认的季号',409)
        return f'Season {int(season):02d}'
    template = config["directory_template"]
    if not template:
        template = "Season {season_number}"
    try:
        result = template.format_map({k: _text(v) for k, v in values_map.items()})
    except (KeyError, ValueError):
        raise AppError("INVALID_RENAME_TEMPLATE", "目录模板变量格式无效")
    result = re.sub(r"\s+", " ", result).strip()
    if not result or result in {".", ".."} or len(result) > 100:
        raise AppError("INVALID_RENAME_TEMPLATE", "目录模板生成的名称无效")
    # _validate_tokens has already rejected separators.  Keep a second guard
    # here because values are user metadata and may contain filesystem chars.
    if any(c in result for c in '/\\\x00\r\n'):
        raise AppError("INVALID_RENAME_TEMPLATE", "目录模板不能包含路径字符")
    return result


SAMPLE={'series_zh':'示例作品','series_ja':'サンプル','series_en':'Sample',
        'year':'2026','season':'1','season_number':'S01','episode':'E01',
        'episode_range':'E01-E03','episode_title':'第一集','group':'字幕组',
        'subtitle':'简中','resolution':'1080p','codec':'h265','source':'Mikan','ext':'mkv'}


def preview(config, *, values_map=None):
    config = validate(config)
    values_map=values_map or SAMPLE
    sample = render(config, original_name="原始文件.mkv", values_map=values_map)+'.'+values_map['ext']
    folder=render_directory(config,values_map=values_map)
    return {"mode": config["mode"], "directory_mode": config["directory_mode"], "filename": sample,
            "directory": "/".join(part for part in (values_map['series_zh'],folder) if part)}
