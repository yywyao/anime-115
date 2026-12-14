"""Bounded, persisted refreshes for the public catalogue."""
import datetime
import contextvars
import json
import re
import time
import urllib.parse
import uuid

from .bangumi_ranking import BangumiJapaneseRanking
from .errors import AppError, ProviderError
from .http_client import BANGUMI_COOLDOWN, retry_after_seconds
from .presentation import chinese
from . import tmdb_paths


HONG_KONG = datetime.timezone(datetime.timedelta(hours=8))
SEASONS = ('冬', '春', '夏', '秋')
REFRESH_INTERVAL_SETTING = 'catalog_refresh_intervals'
ARTWORK_JOB = 'tmdb:exact-artwork'
ARTWORK_CURSOR = 'tmdb:exact-artwork:cursor:v1'
CALENDAR_JOB = 'bangumi:release-calendar'
DAILY_SETTING = 'catalog_daily_schedule_v1'
DAILY_PROGRESS = 'catalog:daily-progress:v1'
DAILY_LEASE = 'catalog:daily-lease:v1'
DAILY_BUDGETS = {'bangumi': 0, 'tmdb': 0}  # No daily ceiling. Per-batch pacing and provider backoff still apply.
DAILY_BATCH_LIMIT = 24
_request_budget = contextvars.ContextVar('catalog_daily_request_budget', default=None)


def catalog_daily_schedule(store, payload=None):
    """Fixed Beijing/Hong Kong wall-clock time; settings survive restarts."""
    def valid(value):
        return isinstance(value, str) and re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', value)
    if payload is not None:
        if not isinstance(payload, dict) or set(payload) != {'time'} or not valid(payload['time']):
            raise AppError('INVALID_CATALOG_DAILY_TIME', '更新时间须为 00:00 至 23:59', 400)
        store.set_setting(DAILY_SETTING, json.dumps(payload))
    try: value = json.loads(store.setting(DAILY_SETTING, '{}'))
    except (TypeError, ValueError): value = {}
    return {'time': value['time'] if isinstance(value, dict) and valid(value.get('time')) else '03:00',
            'timezone': 'Asia/Hong_Kong'}


def daily_slot(now, schedule):
    local = datetime.datetime.fromtimestamp(now, HONG_KONG)
    hour, minute = map(int, schedule['time'].split(':'))
    threshold = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if local < threshold: threshold -= datetime.timedelta(days=1)
    return threshold.date().isoformat(), (threshold + datetime.timedelta(days=1)).timestamp()


def _json_setting(store, key):
    try: value = json.loads(store.setting(key, '{}'))
    except (ValueError, TypeError): value = {}
    return value if isinstance(value, dict) else {}


class DailyBudgetHTTP:
    """A context-local budget: page requests never spend the scheduled budget."""
    def __init__(self, http, source): self.http, self.source = http, source
    def __getattr__(self, name): return getattr(self.http, name)
    def json(self, *args, **kwargs):
        budget = _request_budget.get()
        if budget is None: return self.http.json(*args, **kwargs)
        budget.before_request(self.source)
        try: return self.http.json(*args, **kwargs)
        except ProviderError as error:
            if getattr(error, 'provider_status', None)==429:
                delay=retry_after_seconds(getattr(error, 'retry_after', None), now=budget.catalog.clock())
                key=BANGUMI_COOLDOWN if self.source=='bangumi' else 'tmdb:provider-cooldown:v1'
                budget.catalog.store.cache_set(key,budget.catalog.clock()+delay,delay)
                budget.state['sources'][self.source]['reason']='rate_limited'
            raise


class _DailyBudget:
    def __init__(self, catalog, state, owner):
        self.catalog, self.state, self.owner = catalog, state, owner
        self.batch = {'bangumi': 0, 'tmdb': 0}
        self.last_request = {}
    def save(self):
        with self.catalog.store.transaction() as db:
            lease = db.execute('SELECT value FROM settings WHERE key=?', (DAILY_LEASE,)).fetchone()
            if not lease or json.loads(lease['value']).get('owner') != self.owner:
                raise ProviderError('DAILY_INTERRUPTED', '更新任务已交接')
            db.execute('UPDATE settings SET value=? WHERE key=?', (json.dumps(self.state), DAILY_PROGRESS))
            db.execute('UPDATE settings SET value=? WHERE key=?', (json.dumps({
                'owner': self.owner, 'until': self.catalog.clock() + 600}), DAILY_LEASE))
    def before_request(self, source):
        row = self.state['sources'][source]
        if source=='bangumi' and self.catalog.store.cache_get(BANGUMI_COOLDOWN):
            raise ProviderError('BANGUMI_RATE_LIMITED','Bangumi 请求已延后')
        if self.catalog._update_stop.is_set(): raise ProviderError('DAILY_INTERRUPTED', '更新已暂停')
        if (row['budget'] > 0 and row['requests'] >= row['budget']) or self.batch[source] >= {'bangumi': 12, 'tmdb': 2}[source]:
            row['reason'] = 'request_budget'
            raise ProviderError('DAILY_REQUEST_BUDGET', '本批请求额度已用完')
        delay = max(0, self.last_request.get(source, 0) + 1 - time.monotonic())
        if delay and self.catalog._update_stop.wait(delay): raise ProviderError('DAILY_INTERRUPTED', '更新已暂停')
        self.last_request[source] = time.monotonic()
        # Commit before sending: a crash cannot reset spent request allowance.
        row['requests'] += 1
        self.batch[source] += 1
        self.save()


def run_daily_increment(catalog, jobs):
    """One bounded tick, latest missed slot only; SQLite lease serializes instances.

    jobs contains synchronous bangumi callbacks and one tmdb callback. Per-source
    cooldowns/cursors are owned by the existing importers; no data is deleted.
    """
    store, now = catalog.store, catalog.clock()
    owner = uuid.uuid4().hex
    slot, next_due = daily_slot(now, catalog_daily_schedule(store))
    with store.transaction() as db:
        def read(key):
            row = db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
            try: value = json.loads(row['value']) if row else {}
            except (ValueError, TypeError): value = {}
            return value if isinstance(value, dict) else {}
        lease, state = read(DAILY_LEASE), read(DAILY_PROGRESS)
        if lease.get('until', 0) > now: return {'state': 'busy'}
        # Keep the existing cursor and allowances, coalescing missed dates into
        # the latest slot rather than replaying each day of downtime.
        if state.get('state') == 'running' and state.get('slot', '') < slot:
            state['slot'] = slot
        # The short daily discovery pass finishes first. Let artwork alone
        # drain its remaining allowance without re-running discovery jobs.
        for source, entry in state.get('sources', {}).items():
            if source in DAILY_BUDGETS:entry['budget'] = DAILY_BUDGETS[source]
        continuation = (state.get('state') == 'complete' and state.get('slot') == slot
                        and jobs.get('backfill') and state.get('next_backfill', 0) <= now
                        and any((not r['budget'] or r['requests'] < r['budget']) and not r.get('queue_drained') and r.get('reason') != 'no_key'
                                for r in state.get('sources', {}).values()))
        if state.get('state') != 'running' and not continuation:
            if state.get('slot', '') >= slot: return state
            state = {'slot': slot, 'state': 'running', 'last_started': now,
                     'last_completed': state.get('last_completed', 0), 'next_due': next_due,
                     'batches': 0, 'sources': {source: {'requests': 0, 'budget': budget,
                         'processed_batches': 0, 'reason': 'pending'} for source, budget in DAILY_BUDGETS.items()}}
        db.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                   (DAILY_LEASE, json.dumps({'owner': owner, 'until': now + 600})))
        db.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                   (DAILY_PROGRESS, json.dumps(state)))
    budget = _DailyBudget(catalog, state, owner)
    # Wrappers are permanent, but only this synchronous worker context spends
    # allowances. Keep separately injected clients usable in tests and retries.
    for target, attribute, source in ((catalog.public_overview, 'http', 'bangumi'),
                                      (catalog.public_overview, '_index_http', 'bangumi'),
                                      (catalog.metadata, 'http', 'tmdb')):
        http = getattr(target, attribute)
        if not isinstance(http, DailyBudgetHTTP): setattr(target, attribute, DailyBudgetHTTP(http, source))
    token = _request_budget.set(budget)
    try:
        for source in ('bangumi', 'tmdb'):
            row = state['sources'][source]
            if source == 'tmdb' and not catalog.tmdb_artwork_configured():
                row['reason'] = 'no_key'
                continue
            elif source == 'tmdb' and store.cache_get('tmdb:provider-cooldown:v1'):
                row['reason'] = 'rate_limited'
                continue
            elif source == 'bangumi' and store.cache_get(BANGUMI_COOLDOWN):
                row['reason'] = 'rate_limited'
                continue
            if (row['budget'] > 0 and row['requests'] >= row['budget']):
                row['reason'] = 'request_budget'
                continue
            callbacks = list((jobs['backfill'] if continuation else jobs).get(source, ()))
            if not callbacks: continue
            if continuation and row.get('queue_drained'): continue
            row['reason'] = 'checking'
            if source == 'bangumi' and callbacks:
                offset = state['batches'] % len(callbacks)
                callbacks = callbacks[offset:] + callbacks[:offset]
            before = row['requests']
            for callback in callbacks:
                if source == 'bangumi' and store.cache_get(BANGUMI_COOLDOWN):
                    row['reason']='rate_limited'
                    break
                try:
                    outcome = callback()
                    if isinstance(outcome, dict) and 'artwork_result' in outcome:
                        row['artwork_result'] = outcome['artwork_result']
                        if outcome.get('drained'): row['queue_drained']=True
                        if outcome.get('artwork_result') in ('request_failed','rate_limited','no_poster','missing_subject','no_mapping'):
                            reasons=row.setdefault('gaps',{})
                            name=outcome['artwork_result']
                            reasons[name]=reasons.get(name,0)+1
                        row['last_artwork_check'] = now
                        row['added_paths'] = row.get('added_paths', 0) + outcome.get('added_paths', 0)
                        if outcome.get('added_paths'): row['last_write'] = now
                except Exception as error:
                    row['reason'] = 'request_budget' if getattr(error, 'code', '') == 'DAILY_REQUEST_BUDGET' else 'temporary_failure'
                    # Never log request URLs, payloads, credentials or IDs.
                    store.log('warning', 'server', 'WORKER_FAILED', code='CATALOG_DAILY_FAILED', source=source)
            row['processed_batches'] += 1
            row['last_attempt'] = now
            if row['requests'] > before and row['reason'] not in ('request_budget', 'temporary_failure','rate_limited'):
                row['reason'] = 'updated_or_checked'
            elif row['requests'] == before and row['reason'] not in ('no_key', 'temporary_failure', 'rate_limited'):
                row['reason'] = 'not_due_or_no_eligible_mapping'
        if continuation:
            state['backfill_batches'] = state.get('backfill_batches', 0) + 1
        else:
            state['batches'] += 1
        state['next_backfill'] = now + 180
        state['last_batch'] = now
        state['next_due'] = next_due
        if not continuation and (state['batches'] >= DAILY_BATCH_LIMIT or all(
                (row['budget'] > 0 and row['requests'] >= row['budget']) or row['reason'] == 'no_key' for row in state['sources'].values())):
            state.update(state='complete', last_completed=now)
        budget.save()
        return state
    finally:
        _request_budget.reset(token)
        with store.transaction() as db:
            row = db.execute('SELECT value FROM settings WHERE key=?', (DAILY_LEASE,)).fetchone()
            if row and json.loads(row['value']).get('owner') == owner:
                db.execute('DELETE FROM settings WHERE key=?', (DAILY_LEASE,))
REFRESH_INTERVAL_BOUNDS = {
    'bangumi_season_hours': (24, 168),
    'bangumi_ranking_hours': (6, 72),
    'reference_hours': (24, 168),
}


def catalog_refresh_intervals(store, payload=None):
    """Read or change the successful refresh cadence, in whole hours."""
    def values(raw):
        try:source = json.loads(raw or '{}')
        except (TypeError, ValueError):source = {}
        if not isinstance(source, dict):source = {}
        return {key: source[key] if type(source.get(key)) is int and minimum<=source[key]<=maximum else minimum
                for key,(minimum,maximum) in REFRESH_INTERVAL_BOUNDS.items()}
    if payload is None:
        return values(store.setting(REFRESH_INTERVAL_SETTING))
    if not isinstance(payload,dict) or not payload or any(
        key not in REFRESH_INTERVAL_BOUNDS or type(value) is not int or
        not REFRESH_INTERVAL_BOUNDS[key][0]<=value<=REFRESH_INTERVAL_BOUNDS[key][1] for key,value in payload.items()):
        raise AppError('INVALID_CATALOG_REFRESH_INTERVALS','刷新间隔超出范围，请填写允许范围内的整小时',400)
    with store.transaction() as db:
        row=db.execute('SELECT value FROM settings WHERE key=?',(REFRESH_INTERVAL_SETTING,)).fetchone()
        result={**values(row['value'] if row else None),**payload}
        db.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                   (REFRESH_INTERVAL_SETTING,json.dumps(result)))
    return result


def next_configured_due(row, ttl):
    if not row:return 0
    return row['next_due'] if row['failures'] or not row['last_success'] else row['last_success']+ttl


def bangumi_months(now):
    date = datetime.datetime.fromtimestamp(now, HONG_KONG)
    first = date.year * 12 + (date.month - 1) // 3 * 3
    return [(month // 12, month % 12 + 1) for month in range(first, first + 6)]


def update_bangumi_month(catalog):
    """Update one month of the current and next Hong Kong quarters per tick."""
    if catalog.store.cache_get(BANGUMI_COOLDOWN):
        return
    now = catalog.clock()
    ttl = catalog_refresh_intervals(catalog.store)['bangumi_season_hours'] * 3600
    months = bangumi_months(now)
    start = months[0][0]*12 + months[0][1]-1
    for year, month in months + [(m//12, m%12+1) for m in range(start-3, start)]:
        key = f'bangumi:month:{year}-{month:02}'
        prior = catalog.store.one('SELECT last_success,next_due,failures FROM catalog_sync WHERE key=?', (key,))
        if next_configured_due(prior, ttl) > now:
            continue
        try:
            works = fetch_bangumi_month(catalog, year, month)
            catalog.save_works(works)
        except ProviderError as error:
            if getattr(error, 'provider_status', None) == 429:
                delay = retry_after_seconds(getattr(error, 'retry_after', None), now=now)
                catalog.store.cache_set(BANGUMI_COOLDOWN, now + delay, delay)
                catalog.sync_result(key, {'status': 'rate_limited'}, delay, True)
            else:
                catalog.sync_result(key, {'status': 'retry'}, 15 * 60, True, backoff=True)
        else:
            catalog.sync_result(key, {'status': 'ready', 'works': len(works)}, ttl)
        return year, month


def fetch_bangumi_month(catalog, year, month):
    subjects = {}
    limit = 100
    for offset in range(0, 1000, limit):
        if offset and catalog._update_stop.wait(1):
            raise ProviderError('BANGUMI_MONTH_INTERRUPTED', 'Bangumi 目录更新已中断')
        if catalog.store.cache_get(BANGUMI_COOLDOWN):
            raise ProviderError('BANGUMI_RATE_LIMITED', 'Bangumi 请求已延后')
        query = urllib.parse.urlencode({'type': 2, 'year': year, 'month': month, 'sort': 'date',
                                        'limit': limit, 'offset': offset})
        data = catalog.public_overview.http.json('GET', BangumiJapaneseRanking.endpoint + '?' + query,
                                                  headers={'User-Agent': 'Anime115/1.0 (public catalog)'})
        rows = data.get('data')
        total = data.get('total')
        if (not isinstance(rows, list) or type(total) is not int or total < 0 or len(rows) > limit
                or len(rows) < min(limit, max(0, total - offset))):
            raise ProviderError('BANGUMI_MONTH_INVALID', 'Bangumi 季度资料格式不正确')
        for row in rows:
            if not isinstance(row, dict) or row.get('type') != 2 or row.get('nsfw') is True:
                continue
            ident = catalog.public_overview.valid_id(row.get('id'))
            date = catalog._verified_date(row.get('date'))
            if ident and date and date.startswith(f'{year}-{month:02}-'):
                subjects[ident] = row
        if offset + len(rows) >= total:
            break
    else:
        raise ProviderError('BANGUMI_MONTH_INCOMPLETE', 'Bangumi 季度资料暂不完整')

    if not subjects:
        return []
    identities = ','.join('?' for _ in subjects)
    matches = {}
    for work in catalog.seed_rows("WHERE CAST(json_extract(payload,'$.provider_ids.bangumi') AS TEXT) IN ("
                                  + identities + ')', list(subjects), 1500):
        ident = catalog.public_overview.valid_id((work.get('provider_ids') or {}).get('bangumi'))
        matches.setdefault(ident, []).append(work)
    result = []
    for ident, row in subjects.items():
        candidates = matches.get(ident, [])
        if len(candidates) > 1:
            continue
        work_id = f'public:bangumi:{ident}'
        original = row.get('name') if isinstance(row.get('name'), str) else ''
        title_zh = chinese(row.get('name_cn'))
        if not (title_zh or original):
            continue
        work = dict(candidates[0]) if candidates else {'id': work_id, 'provider_ids': {'bangumi': ident}}
        work.update(title=title_zh or original, year=year, release_season=SEASONS[(month - 1) // 3],
                    air_date=row['date'], bangumi_air_date=row['date'])
        if cover:=catalog.public_overview.subject_cover(row):work['bangumi_cover']=cover
        if title_zh:work['title_zh_cn'] = title_zh
        if original:work['title_original'] = original
        if overview := chinese(row.get('summary'), overview=True):work['overview_zh'] = overview
        fmt = {'TV':'TV','剧场版':'MOVIE','OVA':'OVA','WEB':'ONA','MV':'MUSIC'}.get(row.get('platform'))
        if fmt:
            work.setdefault('format',fmt)
            work.setdefault('media_type','movie' if fmt=='MOVIE' else 'tv')
        tags = [t['name'] for t in (row.get('tags') or []) if isinstance(t,dict) and isinstance(t.get('name'),str)]
        if tags:
            work.update(bangumi_country_subject=ident,bangumi_country_tags=tags)
        rating = row.get('rating')
        score = rating.get('score') if isinstance(rating, dict) else None
        if type(score) in (int, float) and 0 < score <= 10:
            work['ratings'] = {**(work.get('ratings') or {}), 'bangumi': score}
            work['rating_details'] = {**(work.get('rating_details') or {}), 'bangumi': {'provider_id': ident}}
        if type(row.get('eps')) is int and row['eps'] > 0:work['bangumi_episode_count'] = row['eps']
        collection = row.get('collection')
        count = collection.get('collect') if isinstance(collection, dict) else None
        if type(count) is int and count > 0:
            work['popularity'] = {**(work.get('popularity') or {}), 'bangumi_collections': count}
        result.append(catalog._references.enrich(work) if not candidates and catalog._references else work)
    return result


def update_subject_details(catalog, limit=1, *, synchronous=False):
    """Use the detail and episode caches already read by work and calendar APIs."""
    if catalog.store.cache_get(BANGUMI_COOLDOWN):
        return 0
    months = bangumi_months(catalog.clock())
    recent = {(year, SEASONS[(month-1) // 3]) for year, month in months}
    now = catalog.clock()
    due = {row['key'] for row in catalog.store.all('SELECT key FROM catalog_sync '
                                                   "WHERE key LIKE 'bangumi:detail:%' AND next_due>?", (now,))}
    quarters = ' OR '.join('(year=? AND season=?)' for _ in recent)
    works = catalog.seed_rows('WHERE '+quarters, [value for quarter in sorted(recent) for value in quarter], 1000)
    works.extend(catalog.seed_rows('WHERE year IS NOT NULL ORDER BY year DESC, '
                                   "CASE season WHEN '秋' THEN 4 WHEN '夏' THEN 3 WHEN '春' THEN 2 ELSE 1 END DESC", (), 1000))
    submitted = 0
    for ident in dict.fromkeys(catalog.browse_subject(work) for work in works):
        key = 'bangumi:detail:'+ident
        if not ident or key in due or not catalog.public_overview.should_refresh_detail(ident):
            continue

        def refresh(subject=ident, status_key=key):
            detail = catalog.public_overview.refresh_detail(subject)
            key = catalog.public_overview.detail_key(subject)
            fresh = catalog.store.cache_get(key) or {}
            failed = (not fresh or bool(catalog.store.cache_get(catalog.public_overview.detail_retry_key(subject)))
                      or not detail.get('complete') or bool(detail.get('actors_pending')))
            catalog.sync_result(status_key, {'status': 'retry' if failed else 'ready'},
                                15 * 60 if failed else 86400, failed, backoff=True)
            catalog.sync_result('bangumi:presentation', {'status': 'retry' if failed else 'ready'},
                                15 * 60 if failed else 60, failed)

        if synchronous:
            refresh()
            submitted += 1
        elif catalog.pending_refresh('bangumi:subject:'+ident, refresh, queue_subject=True):
            submitted += 1
        if submitted >= limit:
            break
    return submitted


def update_missing_cover(catalog):
    """One official Bangumi subject, only after earlier sources have no usable portrait."""
    store, now = catalog.store, catalog.clock()
    if store.cache_get(BANGUMI_COOLDOWN):
        return {'artwork_result': 'rate_limited'}
    key = 'bangumi:cover-cursor:v1'
    marker = _json_setting(store, key)
    year = datetime.datetime.fromtimestamp(now, HONG_KONG).year
    if marker.get('year') != year: marker = {'year': year}
    # Keyset pages bound work even in a large local catalogue.
    historical = bool(marker.get('history'))
    cursor = marker.get('after', '')
    last_year = marker.get('after_year', 9999)
    rows = catalog.seed_rows('WHERE year >= 2000 AND year ' + ('<' if historical else '>=') +
                             ' ? AND (year<? OR (year=? AND id>?)) ORDER BY year DESC,id',
                             (year, last_year, last_year, cursor), 32)
    if not rows:
        store.set_setting(key, json.dumps({'year': year, 'history': not historical}))
        return {'artwork_result':'page_complete','drained':historical}
    values = catalog.browse_cache_values(rows)
    for work in rows:
        marker['after'] = work['id']
        marker['after_year'] = work.get('year') or year
        subject = catalog.bangumi_poster_subject(work)
        if not subject or store.cache_get('bangumi:cover-check:'+subject): continue
        if catalog.home_presentation(work,cache_values=values,touch=False)['poster_candidates']: continue
        if not catalog.public_overview.should_refresh(subject,need_overview=False,need_poster=True): continue
        try:
            result = catalog.public_overview.fetch(subject)
        except ProviderError as error:
            if getattr(error,'provider_status',None)==429:
                delay=retry_after_seconds(getattr(error,'retry_after',None),now=now)
                store.cache_set(BANGUMI_COOLDOWN,now+delay,delay)
                return {'artwork_result':'rate_limited'}
            if error.code == 'DAILY_REQUEST_BUDGET': raise
            state='missing_subject' if getattr(error,'provider_status',None)==404 else 'request_failed'
            store.cache_set('bangumi:cover-check:'+subject,state,7*86400 if state=='missing_subject' else 3600)
        else:
            posters=result.get('poster_urls') or []
            if posters:
                store.cache_set(catalog.public_overview.poster_key(subject),posters,catalog.public_overview.ttl)
            state='poster_saved' if posters else 'no_poster'
            store.cache_set('bangumi:cover-check:'+subject,state,7*86400)
        store.set_setting(key,json.dumps(marker))
        return {'artwork_result':state,'added_paths':int(state=='poster_saved')}
    store.set_setting(key,json.dumps(marker))
    return {'artwork_result':'no_eligible_gap'}


def update_exact_artwork(catalog):
    """Run one exact artwork scope on the catalogue worker, with a durable cursor."""
    now = catalog.clock()
    store = catalog.store
    if not catalog.tmdb_artwork_configured() or store.cache_get('tmdb:provider-cooldown:v1'):
        return
    if store.one('SELECT 1 FROM catalog_sync WHERE key=? AND next_due>?', (ARTWORK_JOB, now)):
        return
    current, next_quarter = bangumi_months(now)[::3]
    recent = {(year, SEASONS[(month - 1) // 3]) for year, month in (current, next_quarter)}
    try:
        progress = json.loads(store.setting(ARTWORK_CURSOR, '{}'))
    except ValueError:
        progress = {}
    if not isinstance(progress, dict):
        progress = {}
    season_marker = f'{current[0]}-{current[1]}'
    if progress.get('quarter') != season_marker:
        progress['quarter'] = season_marker
        progress['active'] = ''
    groups = {'active': [], 'year': [], 'history': []}
    grouped_scopes = {}
    for work in catalog.all_works():
        scope, subject = catalog.tmdb_scope(work), catalog.browse_subject(work)
        status = (work.get('tmdb_mapping') or {}).get('status')
        if not scope or not subject or status not in ('linked', 'episode_scope'):
            continue
        grouped_scopes.setdefault((*scope[:3], None), set()).add(subject)
        if status != 'linked' or scope[3] is not None:
            continue
        if str(work.get('year') or '').isdigit() and int(work['year']) < 2000:
            continue
        bucket = ('active' if (work.get('year'), work.get('release_season')) in recent else
                  'year' if work.get('year') == current[0] else 'history')
        groups[bucket].append((work['id'], scope, subject, work))
    lanes = ('active', 'year', 'history')
    start = (lanes.index(progress['last_lane']) + 1) % 3 if progress.get('last_lane') in lanes else 0
    lane = next((lanes[(start + index) % 3] for index in range(3) if groups[lanes[(start + index) % 3]]), 'active')
    progress['last_lane'] = lane
    def queue_key(item):
        year = str(item[3].get('year') or '')
        return (-(int(year) if year.isdigit() else 0), item[0])
    rows = sorted(groups[lane], key=queue_key)
    cursor = progress.get(lane) or ''
    if not isinstance(cursor, str):
        cursor = ''
    offset = next((i+1 for i,row in enumerate(rows) if row[0]==cursor),0)
    pending = rows[offset:offset+24]
    if not pending and rows:
        pending = rows[:24]
    for ident, scope, subject, work in pending:
        progress[lane] = ident
        first_part = catalog.tmdb_part_start(work) <= 1
        gallery_allowed = first_part and len(grouped_scopes[scope]) == 1
        window = catalog.tmdb_part_window(work, subject) if scope[0] == 'tv' else None
        if scope[0] == 'tv' and not window and gallery_allowed:
            window = (1, 24)
        if window:
            window = (window[0], min(window[1], window[0] + 23))
        if not gallery_allowed and not window:
            continue
        key = tmdb_paths.cache_key(scope)
        check_key = key + ':checked:' + ('' if gallery_allowed else subject)
        if store.cache_get(check_key) is not None:
            continue
        old = tmdb_paths.load(store, scope)
        # A recently verified local result is reused even when the provider had
        # no eligible gallery candidate. Longer historical gaps retry less often.
        age = 7 * 86400 if lane == 'active' else 21 * 86400
        refreshed = old.get('refreshed_at')
        if (gallery_allowed and type(refreshed) in (int, float) and refreshed > now - age
                and (scope[0] == 'movie' or old.get('episode_paths_checked'))):
            continue
        try:
            result = tmdb_paths.refresh_exact(catalog.metadata, scope, old, gallery_allowed=gallery_allowed,
                                               window=window, cancelled=catalog._update_stop)
        except AppError as error:
            status = getattr(error, 'provider_status', None)
            if status == 429:
                # Leave this cursor unchanged so recovery retries the same scope.
                delay = retry_after_seconds(getattr(error, 'retry_after', None), now=now)
                catalog.sync_result(ARTWORK_JOB, {'status': 'rate_limited'}, delay, True)
                return {'artwork_result':'rate_limited'}
            cooldown = 21 * 86400 if status == 404 else 3600
            store.cache_set(check_key, {'status': 'missing' if status == 404 else 'retry'}, cooldown)
            outcome={'artwork_result':'missing_subject' if status==404 else 'request_failed'}
            catalog.sync_result(ARTWORK_JOB, outcome, 900, True, backoff=True)
        else:
            if catalog._closed:
                return
            result['episode_paths_checked'] = bool(window)
            store.cache_set(key, result, tmdb_paths.MAX_AGE)
            store.cache_set(check_key, {'status': 'checked'}, age)
            def references(data):
                return {item['file_path'] for item in [*data.get('posters',[]),*data.get('backdrops',[]),
                        *(ep.get('still') for ep in data.get('episodes',[]) if isinstance(ep,dict))]
                        if isinstance(item,dict) and item.get('file_path')}
            added=len(references(result)-references(old))
            outcome={'artwork_result':'paths_saved' if added else 'no_new_paths','added_paths':added}
            catalog.sync_result(ARTWORK_JOB, outcome, 180)
        break
    else:
        outcome={'artwork_result':'no_eligible_gap' if rows else 'no_mapping','drained':not rows}
        catalog.sync_result(ARTWORK_JOB, outcome, 180)
    store.set_setting(ARTWORK_CURSOR, json.dumps(progress, ensure_ascii=False))
    return outcome


def metadata_source_status(store, config):
    """Public provider state for the existing administrator diagnostics, without subject IDs."""
    background = bool(getattr(config, 'catalog_auto_update', False))
    tmdb = bool(store.setting('tmdb_credentials'))
    intervals=catalog_refresh_intervals(store)
    tmdb_sources = ('tmdb:details', 'tmdb:artwork', 'tmdb:posters', ARTWORK_JOB)
    tokyo = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))
    current = tokyo.year*4+(tokyo.month-1)//3
    mikan_quarters = tuple(f'quarter:{quarter//4}:{SEASONS[quarter%4]}' for quarter in (current,current+1))
    rows = store.all("SELECT key,last_success,next_due,failures FROM catalog_sync WHERE key LIKE 'feed:%' "
                     "OR key LIKE 'bangumi:month:%' OR key IN ('bangumi:ranking','bangumi:presentation','bangumi:calendar-archive','references',?,?,?,?,?,?,?)",
                     (CALENDAR_JOB,*tmdb_sources,*mikan_quarters))
    sources = {row['key']: {name: row[name] for name in ('last_success', 'next_due', 'failures')} for row in rows}
    months={f'bangumi:month:{year}-{month:02}' for year,month in bangumi_months(time.time())}
    for key in list(sources):
        if key.startswith('bangumi:month:') and key not in months:del sources[key]
    for key in ('feed:bangumi-data', 'feed:fribb', 'feed:extlinker', 'feed:open-ani', 'bangumi:ranking',
                'bangumi:presentation', 'bangumi:calendar-archive', CALENDAR_JOB, 'references', *tmdb_sources, *mikan_quarters, *sorted(months)):
        sources.setdefault(key, {'last_success': 0, 'next_due': 0, 'failures': 0})
    for key,row in sources.items():
        enabled = background and (key not in tmdb_sources or tmdb)
        row['state'] = ('disabled' if not enabled else 'retrying' if row['failures'] else
                        'ready' if row['last_success'] else 'initializing')
        if key.startswith('bangumi:month:'):row['next_due']=next_configured_due(row,intervals['bangumi_season_hours']*3600)
        elif key=='bangumi:ranking':row['next_due']=next_configured_due(row,intervals['bangumi_ranking_hours']*3600)
        elif key.startswith('feed:') or key=='references':row['next_due']=next_configured_due(row,intervals['reference_hours']*3600)
    for key in mikan_quarters:sources['mikan:'+key]=sources.pop(key)
    if store.one("SELECT name FROM sqlite_master WHERE name='artwork_retries'"):
        retries=store.one('SELECT COUNT(*) failures,COALESCE(MIN(next_retry),0) next_due FROM artwork_retries')
        available=store.one("SELECT COALESCE(MAX(fetched_at),0) last_success FROM artwork_cache WHERE state IN ('ready','stale')")
        sources['artwork:cache']={**available,**retries,'state':'disabled' if not background else
                                  'retrying' if retries['failures'] else 'ready'}
    sources['anilist'] = {'state': 'on-demand' if getattr(config, 'anilist_catalog_enabled', False) else 'disabled'}
    sources['anilist:incremental'] = {'state': 'disabled', 'reason': 'no_eligible_source',
                                     'requests': 0, 'next_due': 0}
    schedule = catalog_daily_schedule(store)
    progress = _json_setting(store, DAILY_PROGRESS)
    sources['daily'] = {**progress, **schedule, 'state': progress.get('state', 'initializing') if background else 'disabled',
                        'next_due': daily_slot(time.time(), schedule)[1], 'budgets': dict(DAILY_BUDGETS),
                        'batch_limit': DAILY_BATCH_LIMIT}
    queue = _json_setting(store, ARTWORK_CURSOR)
    last = store.one('SELECT details FROM catalog_sync WHERE key=?',(ARTWORK_JOB,))
    sources[ARTWORK_JOB]['lane']=queue.get('last_lane','')
    sources[ARTWORK_JOB]['cursor']=queue.get(queue.get('last_lane',''),'')
    if last:
        try: sources[ARTWORK_JOB]['result']=json.loads(last['details']).get('artwork_result','')
        except (TypeError,ValueError,AttributeError): pass
    sources['external_episode_artwork'] = {'state': 'on-demand' if getattr(config, 'external_episode_artwork_enabled', False) else 'disabled'}
    return sources
