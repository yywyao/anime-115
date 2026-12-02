"""Search tolerance never establishes work or season identity."""
import difflib
import re
import unicodedata


FORMAT_ALIASES = {
    'tv': 'TV', 'tvseries': 'TV', 'series': 'TV', '动画': 'TV',
    'movie': 'MOVIE', '剧场版': 'MOVIE', 'film': 'MOVIE',
    'ova': 'OVA', 'ona': 'ONA', 'special': 'SPECIAL', 'sp': 'SPECIAL',
    'music': 'MUSIC',
}
STATUS_ALIASES = {
    'notyetreleased': 'NOT_YET_RELEASED', '未开播': 'NOT_YET_RELEASED',
    'releasing': 'RELEASING', 'airing': 'RELEASING', '播出中': 'RELEASING',
    'finished': 'FINISHED', 'finishedairing': 'FINISHED', '已完结': 'FINISHED',
    'delayed': 'DELAYED', '延期': 'DELAYED', 'paused': 'PAUSED', '休播': 'PAUSED',
    'unknown': 'UNKNOWN', '未知': 'UNKNOWN',
}
SEASON_ALIASES = {
    'spring': '春', 'summer': '夏', 'autumn': '秋', 'fall': '秋', 'winter': '冬',
}
NON_ALPHANUMERIC = re.compile(r'[\W_]+')

def normalize(value):
    return NON_ALPHANUMERIC.sub('', unicodedata.normalize('NFKC', str(value)).casefold())

def strings(value):
    if isinstance(value,str):yield value
    elif isinstance(value,list):
        for item in value:yield from strings(item)
    elif isinstance(value,dict):
        for item in value.values():yield from strings(item)

def names(work):
    values=[]
    for field in ['title','tmdbTitle','title_zh','title_original','original_title','title_english','title_romaji','aliases','synonyms','titles']:
        values.extend(strings(work.get(field)))
    return tuple(dict.fromkeys(normalize(v) for v in values if v))[:80]

def score(query,target):
    if not query or not target:return 0
    if query==target:return 100
    if query in target:return 95 if target.startswith(query) else 90
    if len(query)<2 or len(target)>240:return 0
    # Ordered fragments support e.g. 冰城墙 and missing particles/spaces.
    it=iter(target)
    if all(char in it for char in query) and len(query)/len(target)>=.35:return 72+12*len(query)/len(target)
    if len(set(query)&set(target))/max(1,len(set(query)))<.5:return 0
    if max(len(query),len(target))>2.2*min(len(query),len(target)):return 0
    ratio=difflib.SequenceMatcher(None,query,target,autojunk=False).ratio()
    return ratio*85 if ratio>=.70 else 0

def build_index(works):
    return [(work,names(work)) for work in works if work.get('title')]

def _list_values(work, *keys):
    values = []
    for key in keys:
        value = work.get(key)
        if isinstance(value, (list, tuple, set)):
            values.extend(value)
        elif value not in (None, ''):
            values.append(value)
    return tuple(str(value.get('name') if isinstance(value, dict) else value).strip()
                 for value in values if (value.get('name') if isinstance(value, dict) else value))


def _year(work):
    value = work.get('year')
    if value in (None, ''):
        value = str(work.get('air_date') or work.get('first_air_date') or '')[:4]
    try:
        value = int(value)
    except (TypeError, ValueError):
        return None
    return value if 1900 <= value <= 3000 else None


def _score(work):
    ratings = work.get('ratings') if isinstance(work.get('ratings'), dict) else {}
    value = ratings.get('bangumi')
    if value in (None, '') and isinstance(work.get('rating_details'), dict):
        value = (work['rating_details'].get('bangumi') or {}).get('score')
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if 0 < value <= 10 else None


def _canonical(value, aliases):
    raw = str(value or '').strip()
    return aliases.get(normalize(raw), raw.upper() if raw else '')


def matches(work, options=None):
    """Apply exact catalogue filters; never turns a fuzzy title into identity."""
    options = options or {}
    fmt = _canonical(options.get('format'), FORMAT_ALIASES)
    if fmt and str(work.get('format') or '').upper() != fmt:
        return False
    year = options.get('year')
    if year not in (None, ''):
        try: year = int(year)
        except (TypeError, ValueError): return False
        if _year(work) != year: return False
    season = _canonical(options.get('season'), SEASON_ALIASES)
    if season:
        value = str(work.get('release_season') or work.get('season') or '').strip()
        if value not in {season, str(options.get('season')).strip()}:
            return False
    status = _canonical(options.get('status'), STATUS_ALIASES)
    if status and str(work.get('status') or '').upper() != status:
        return False
    genre = normalize(options.get('genre') or '')
    if genre:
        values = [normalize(value) for value in _list_values(work, 'genres', 'genre')]
        # Combination labels such as “科幻与奇幻” are not exposed as a
        # separate filter; matching a selected standard genre is sufficient.
        if not any(genre == value or genre in value for value in values):
            return False
    tag = normalize(options.get('tag') or '')
    if tag:
        values = [normalize(value) for value in _list_values(work, 'tags', 'tag', 'aliases')]
        if not any(tag in value for value in values):
            return False
    value = _score(work)
    for key, minimum in (('min_score', 0), ('max_score', 10)):
        requested = options.get(key)
        if requested in (None, ''): continue
        try: requested = float(requested)
        except (TypeError, ValueError): return False
        if value is None or (requested > value if key == 'min_score' else requested < value):
            return False
    return True


def _sort_key(item, mode):
    relevance, work = item
    score_value = _score(work)
    # Only explicit local/provider metrics are accepted as popularity/trend.
    popularity = work.get('popularity') or work.get('bangumi_collects') or work.get('collection')
    trend = work.get('trend_score') or work.get('trend_rank')
    try: popularity = float(popularity)
    except (TypeError, ValueError): popularity = None
    try: trend = float(trend)
    except (TypeError, ValueError): trend = None
    if mode in ('rating', 'score'):
        return (score_value is not None, score_value or 0, relevance, str(work.get('title') or ''))
    if mode == 'popularity':
        return (popularity is not None, popularity or 0, relevance, str(work.get('title') or ''))
    if mode == 'trend':
        return (trend is not None, trend or 0, relevance, str(work.get('title') or ''))
    if mode == 'year':
        return (_year(work) or 0, relevance, str(work.get('title') or ''))
    return (relevance, str(work.get('title') or ''))


def search(index,term,limit=100,options=None):
    query=normalize(str(term).strip()[:100])
    if not query and not options:
        return []
    matches=[]
    for work,aliases in index:
        value=max((score(query,alias) for alias in aliases),default=0) if query else 1
        if value and matches_filter(work, options):
            matches.append((value, work))
    mode = str((options or {}).get('sort') or 'match').strip().lower()
    if mode == 'match':
        matches.sort(key=lambda item: (-item[0], -bool(item[1].get('mikan_id')), str(item[1].get('title'))))
    else:
        matches.sort(key=lambda item: _sort_key(item, mode), reverse=True)
    return [work for _,work in matches[:max(1, int(limit))]]


# Keep the public name readable for callers and tests while allowing the
# internal variable to remain distinct from the ``matches`` result list.
matches_filter = matches
