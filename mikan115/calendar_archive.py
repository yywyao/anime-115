"""Verified, local-only Bangumi Archive dates for the release calendar."""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import re
import shutil
import tempfile
import time
import urllib.request
from http.client import HTTPException
from pathlib import Path
from zipfile import ZipFile
from urllib.parse import urlsplit

from .episode_mapping import verified_date


ARCHIVE = 'bangumi-archive'
LIVE = 'bangumi-api'
ANNOUNCED = 'broadcaster-announcement'
# Bangumi Wiki administrator-designated test subjects, topic/group/366812.
SANDBOX_SUBJECTS = frozenset({184017, 363612})
SANDBOX_SUBJECT_IDS = frozenset(map(str, SANDBOX_SUBJECTS))
ASSET = 'https://github.com/bangumi/Archive/releases/download/archive/'
LATEST = 'https://raw.githubusercontent.com/bangumi/Archive/master/aux/latest.json'
JOB = 'bangumi:calendar-archive'
NAME = re.compile(r'dump-(\d{4}-\d\d-\d\d)\.(\d{6})Z\.zip')
UPSERT_DATES = '''INSERT INTO calendar_bangumi_dates VALUES(?,?,?,?,?,?)
    ON CONFLICT(subject_id,episode_id) DO UPDATE SET episode_number=excluded.episode_number,
    air_date=excluded.air_date,source=excluded.source,observed_at=excluded.observed_at
    WHERE excluded.observed_at>calendar_bangumi_dates.observed_at OR
          (excluded.observed_at=calendar_bangumi_dates.observed_at AND excluded.source='bangumi-api'
           AND calendar_bangumi_dates.source<>'bangumi-api')'''


def validate_manifest(manifest):
    if not isinstance(manifest, dict):
        raise ValueError('Bangumi 归档清单格式无效')
    name = manifest.get('name')
    digest = manifest.get('digest')
    match = NAME.fullmatch(name) if isinstance(name, str) else None
    size = manifest.get('size')
    if (not match or manifest.get('browser_download_url') != ASSET + name
            or not isinstance(digest, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', digest)
            or type(size) is not int or not 0 < size <= 1024**3):
        raise ValueError('Bangumi 归档文件与清单不一致')
    captured = datetime.strptime(' '.join(match.groups()), '%Y-%m-%d %H%M%S').replace(tzinfo=timezone.utc)
    return name, digest[7:], captured.timestamp()


def manifest_identity(manifest, archive):
    name, digest, observed = validate_manifest(manifest)
    if archive.name != name or archive.stat().st_size != manifest['size']:
        raise ValueError('Bangumi 归档文件与清单不一致')
    with archive.open('rb') as handle:
        if hashlib.file_digest(handle, 'sha256').hexdigest() != digest:
            raise ValueError('Bangumi 归档 SHA-256 校验失败')
    return name, digest, observed


def download_archive(path, size, stopped):
    """One bounded resume on transport failure. Never follow a caller-supplied URL."""
    from .catalog_sync import PublicRedirect
    opener = urllib.request.build_opener(PublicRedirect())
    deadline = time.monotonic() + 900
    for attempt in range(2):
        offset = path.stat().st_size if path.exists() else 0
        if stopped() or time.monotonic() > deadline:
            raise InterruptedError()
        headers = {'Accept-Encoding': 'identity', 'User-Agent': 'Anime115/1.0 (public calendar)'}
        if offset:
            headers['Range'] = f'bytes={offset}-'
        request = urllib.request.Request(ASSET + path.name, headers=headers)
        try:
            with opener.open(request, timeout=60) as response:
                if offset:
                    if response.status != 206 or response.headers.get('Content-Range') != f'bytes {offset}-{size-1}/{size}':
                        raise ValueError('Bangumi 归档续传位置不符')
                elif response.status != 200:
                    raise ValueError('Bangumi 归档不是完整响应')
                with path.open('ab' if offset else 'xb') as out:
                    while chunk := response.read(256*1024):
                        if stopped() or time.monotonic() > deadline:
                            raise InterruptedError()
                        if out.tell()+len(chunk) > size:
                            raise ValueError('Bangumi 归档超出清单大小')
                        out.write(chunk)
                    if out.tell() == size:
                        return
                    raise ConnectionError('Bangumi 归档未传完')
        except (TimeoutError, ConnectionError, HTTPException):
            if attempt:
                raise
            time.sleep(2)


def sync_archive(catalog, feeds):
    """Keep the previous month through next month locally, never ship an archive."""
    from .catalog_background import HONG_KONG, catalog_daily_schedule, daily_slot
    from .http_client import retry_after_seconds
    store, now = catalog.store, catalog.clock()
    if not catalog.config.catalog_auto_update or catalog._closed:
        return 'disabled'
    with store.transaction() as db:
        current = db.execute('SELECT next_due FROM catalog_sync WHERE key=?', (JOB,)).fetchone()
        if current and current['next_due'] > now:
            return 'not_due'
        # Atomic cross-process claim, expiring if the worker exits mid-download.
        db.execute('''INSERT INTO catalog_sync VALUES(?,?,?,0,?) ON CONFLICT(key) DO UPDATE SET
                   next_due=excluded.next_due,details=excluded.details''',
                   (JOB,0,now+3600,'{"status":"refreshing"}'))
    try:
        manifest = feeds.get('calendar-latest.json', LATEST, validate=validate_manifest)
        name, digest, observed = validate_manifest(manifest)
        prior = store.one('SELECT observed_at,digest FROM calendar_bangumi_imports ORDER BY observed_at DESC LIMIT 1')
        if observed > now+300 or (prior and (prior['observed_at'] > observed or
                (prior['observed_at']==observed and prior['digest']!=digest))):
            raise ValueError('Bangumi 归档版本不符')
        status = 'unchanged'
        if not prior or prior['digest'] != digest:
            first = datetime.fromtimestamp(now,HONG_KONG).date().replace(day=1)
            lo = (first-timedelta(days=1)).replace(day=1)
            hi = (first+timedelta(days=62)).replace(day=1)
            if shutil.disk_usage(feeds.folder).free < manifest['size'] + 256*1024**2:
                raise OSError('归档临时空间不足')
            with tempfile.TemporaryDirectory(dir=feeds.folder) as folder:
                path = Path(folder)/name
                download_archive(path, manifest['size'], lambda: catalog._closed)
                load_archive(store, path, manifest, lo, hi)
            status = 'updated'
        _, due = daily_slot(catalog.clock(), catalog_daily_schedule(store))
        catalog.sync_result(JOB, {'status':status,'snapshot':name}, max(60,due-catalog.clock()))
        return status
    except Exception as error:
        delay = 3600
        if getattr(error,'code',None)==429:
            delay = max(delay,retry_after_seconds(error.headers.get('Retry-After')))
        catalog.sync_result(JOB, {'status':'failed','reason':type(error).__name__}, delay, True, backoff=True)
        return 'failed'


def partial_date(value):
    """A newer stated year/month can contradict an old day. Blank responses cannot."""
    if isinstance(value, str) and re.fullmatch(r'(?:19|20)\d{2}(?:-(?:0[1-9]|1[0-2]))?', value):
        return value


def remember_revisions(db, revisions):
    db.executemany('''INSERT INTO calendar_date_revisions VALUES(?,?,?,?)
        ON CONFLICT(subject_id,episode_id) DO UPDATE SET
        partial_date=excluded.partial_date,observed_at=excluded.observed_at
        WHERE excluded.observed_at>calendar_date_revisions.observed_at''', revisions)


def number(row):
    value = row.get('sort')
    if type(value) in (int, float) and 1 <= value <= 9999 and value == int(value):
        return int(value)
    return None


def positive_id(value):
    return type(value) is int and 0 < value < 10 ** 12


def bounds(store, first, last):
    return store.one('''SELECT name, digest, observed_at, first_day,last_day FROM calendar_bangumi_imports
        WHERE first_day<? AND last_day>? ORDER BY observed_at DESC LIMIT 1''', (last.isoformat(), first.isoformat()))


def load_archive(store, archive, manifest, first, last):
    """Verify first, then atomically import only the requested slice and known corrections."""
    if not isinstance(first, date) or not isinstance(last, date) or not 0 < (last - first).days <= 100:
        raise ValueError('Bangumi 归档导入须指定不超过 100 天的范围')
    name, digest, observed = manifest_identity(manifest, archive)
    lo, hi = first.isoformat(), last.isoformat()
    prior = store.one('SELECT * FROM calendar_bangumi_imports WHERE digest=? AND first_day=? AND last_day=?', (digest, lo, hi))
    if prior:
        return {**json.loads(prior['counts']), 'archive': name, 'sha256': digest, 'unchanged': True}
    tracked = {row['episode_id']: row['subject_id'] for row in store.all(
        'SELECT subject_id,episode_id FROM calendar_bangumi_dates WHERE air_date>=? AND air_date<?', (lo, hi))}
    counts = Counter()
    selected = {}
    revisions = []
    with ZipFile(archive) as z:
        for member, limit in [('subject.jsonlines', 2_000_000_000), ('episode.jsonlines', 800_000_000)]:
            if z.namelist().count(member) != 1 or z.getinfo(member).file_size > limit:
                raise ValueError('Bangumi 归档成员不符合预期')
        with z.open('episode.jsonlines') as handle:
            for raw in handle:
                row = json.loads(raw)
                eid, sid = row.get('id'), row.get('subject_id')
                if not positive_id(eid) or not positive_id(sid):
                    continue
                day = verified_date(row.get('airdate'))
                inside = day is not None and lo <= day < hi
                if not inside and tracked.get(eid) != sid:
                    continue
                if sid in SANDBOX_SUBJECTS:
                    counts['excluded_sandbox_episodes'] += 1
                    continue
                if type(row.get('type')) is not int or row['type'] != 0 or not (episode := number(row)):
                    counts['non_main_or_non_integral'] += 1
                    continue
                if not day:
                    if partial := partial_date(row.get('airdate')):
                        revisions.append((sid, eid, partial, observed))
                    continue
                if eid in selected:
                    raise ValueError('Bangumi 归档有重复章节 ID')
                selected[eid] = (sid, eid, episode, day, ARCHIVE, observed)
        subjects = {}
        selected_ids = {row[0] for row in selected.values()}
        with z.open('subject.jsonlines') as handle:
            for raw in handle:
                row = json.loads(raw)
                sid = row.get('id')
                if not positive_id(sid) or sid in SANDBOX_SUBJECTS or row.get('type') != 2 or row.get('nsfw') is not False:
                    continue
                premiere = verified_date(row.get('date'))
                if sid not in selected_ids and not (premiere and lo <= premiere < hi):
                    continue
                title = row.get('name_cn') or row.get('name')
                if isinstance(title, str) and title.strip():
                    subjects[sid] = (sid, title.strip()[:400], premiere, observed)
    episodes = [row for row in selected.values() if row[0] in subjects]
    counts.update({'works': len(subjects), 'dated_works': len({row[0] for row in episodes}),
                   'episodes': len(episodes), 'excluded_subject_or_policy': len(selected) - len(episodes)})
    with store.transaction() as db:
        db.executemany('''INSERT INTO calendar_bangumi_subjects VALUES(?,?,?,?) ON CONFLICT(subject_id) DO UPDATE SET
            title=excluded.title,premiere_date=excluded.premiere_date,observed_at=excluded.observed_at
            WHERE excluded.observed_at>calendar_bangumi_subjects.observed_at''', subjects.values())
        db.executemany(UPSERT_DATES, episodes)
        remember_revisions(db, revisions)
        db.execute('INSERT OR IGNORE INTO calendar_bangumi_imports VALUES(?,?,?,?,?,?)',
                   (digest,lo,hi,name,observed,json.dumps(counts,sort_keys=True)))
    return {**counts, 'archive': name, 'sha256': digest, 'unchanged': False}


def dated_rows(store, first, last, known_subjects):
    parameters = first.isoformat(), last.isoformat()
    table = 'SELECT * FROM calendar_bangumi_dates'
    result = {(row['subject_id'], row['episode_id']): row for row in
              store.all(table + ' WHERE air_date>=? AND air_date<?', parameters)}
    # A correction may move a previously dated episode outside this window.
    # Load authoritative dates for the relevant existing subjects before merging.
    announced = store.all('SELECT * FROM calendar_announced_dates WHERE air_date>=? AND air_date<?', parameters)
    subjects = list(dict.fromkeys([*known_subjects, *(r[0] for r in result), *(row['subject_id'] for row in announced)]))
    for start in range(0, len(subjects), 400):
        batch = subjects[start:start + 400]
        result.update({(row['subject_id'], row['episode_id']): row for row in store.all(
            table + ' WHERE subject_id IN (' + ','.join('?' for _ in batch) + ')', batch)})
    by_subject = defaultdict(list)
    revised = {(row['subject_id'],row['episode_id']): row for row in store.all(
        'SELECT * FROM calendar_date_revisions')}
    official_numbers = {(row['subject_id'], row['episode_number']) for row in result.values()}
    for row in result.values():
        if row['subject_id'] not in SANDBOX_SUBJECTS:
            revision = revised.get((row['subject_id'],row['episode_id']))
            if (revision and revision['observed_at'] > row['observed_at']
                    and not row['air_date'].startswith(revision['partial_date'])):
                row = {**row, 'air_date': None, 'withdrawn_day': True, 'observed_at': revision['observed_at']}
            by_subject[str(row['subject_id'])].append({**row, 'bangumi_episode_id': row['episode_id']})
    for row in announced:
        if (row['subject_id'] not in SANDBOX_SUBJECTS
                and (row['subject_id'], row['episode_number']) not in official_numbers
                and (row['subject_id'], row['bangumi_episode_id']) not in result):
            by_subject[str(row['subject_id'])].append({**row, 'source': ANNOUNCED})
    return by_subject


def write_announced(store, subject, season, source_url, entries):
    """Store locally reviewed episode dates without inventing Bangumi chapter IDs."""
    source = urlsplit(source_url)
    if (not positive_id(subject) or subject in SANDBOX_SUBJECTS or type(season) is not int or not 0 <= season <= 9999
            or source.scheme != 'https' or not source.hostname or source.username or source.password or not source.path.startswith('/')
            or not store.one('SELECT subject_id FROM calendar_bangumi_subjects WHERE subject_id=?', (subject,))):
        raise ValueError('放送公告缺少已确认的作品、季号或来源')
    seen = set()
    rows = []
    now = time.time()
    for n, eid, raw in entries:
        day = verified_date(raw)
        if (not day or type(n) is not int or not 1 <= n <= 9999 or n in seen
                or (eid is not None and not positive_id(eid))):
            raise ValueError('放送公告的集号或日期无效')
        seen.add(n)
        rows.append((subject, n, season, eid, day, source_url, now))
    with store.transaction() as db:
        before = db.total_changes
        db.executemany('''INSERT INTO calendar_announced_dates VALUES(?,?,?,?,?,?,?) ON CONFLICT(subject_id,episode_number)
            DO UPDATE SET bangumi_episode_id=excluded.bangumi_episode_id,air_date=excluded.air_date,
                source_url=excluded.source_url,observed_at=excluded.observed_at
            WHERE calendar_announced_dates.season=excluded.season AND
                (calendar_announced_dates.air_date<>excluded.air_date OR calendar_announced_dates.source_url<>excluded.source_url
                OR calendar_announced_dates.bangumi_episode_id IS NOT excluded.bangumi_episode_id)''', rows)
        return db.total_changes - before


def local_works(store, subjects, first, last):
    query = 'SELECT subject_id,title,premiere_date FROM calendar_bangumi_subjects '
    rows = store.all(query + 'WHERE premiere_date>=? AND premiere_date<?', (first.isoformat(), last.isoformat()))
    ids = list(subjects)
    for start in range(0, len(ids), 400):
        batch = ids[start:start + 400]
        rows += store.all(query + 'WHERE subject_id IN (' + ','.join('?' for _ in batch) + ')', batch)
    return {str(row['subject_id']): row for row in rows if row['subject_id'] not in SANDBOX_SUBJECTS}


def write_live(store, subject, episodes):
    if str(subject) in SANDBOX_SUBJECT_IDS:
        return
    ranges = store.all('SELECT first_day,last_day FROM calendar_bangumi_imports')
    if not ranges:
        return
    tracked = {row['episode_id'] for row in store.all('SELECT episode_id FROM calendar_bangumi_dates WHERE subject_id=?', (subject,))}
    announced = {row['episode_number']: row['bangumi_episode_id'] for row in store.all(
        'SELECT episode_number,bangumi_episode_id FROM calendar_announced_dates WHERE subject_id=?', (subject,))}
    observed = time.time()
    rows = []
    revisions = []
    for episode in episodes:
        eid, n = episode.get('bangumi_episode_id'), episode.get('episode_number')
        if positive_id(eid) and eid in tracked and (partial := partial_date(episode.get('air_date'))):
            revisions.append((int(subject), eid, partial, observed))
        day = verified_date(episode.get('air_date'))
        announced_episode = n in announced and announced[n] in (None, eid)
        if day and positive_id(eid) and (eid in tracked or announced_episode or any(r['first_day'] <= day < r['last_day'] for r in ranges)):
            rows.append((int(subject), eid, n, day, LIVE, observed))
    if rows or revisions:
        with store.transaction() as db:
            db.executemany(UPSERT_DATES, rows)
            remember_revisions(db, revisions)
