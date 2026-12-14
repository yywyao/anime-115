"""Optional, bounded exact-scope poster maintenance for an initialized instance."""
import argparse
import datetime
import json
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mikan115 import tmdb_paths
from mikan115.catalog import Catalog
from mikan115.catalog_background import HONG_KONG
from mikan115.errors import AppError
from mikan115.http_client import retry_after_seconds
from mikan115.metadata import Metadata
from mikan115.store import Store

PREFIX = 'poster-maintenance:v1:'


def plan(db, years, now):
    """Read only the runtime catalogue. Never initialize a seed or change mappings."""
    has_cache = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='artwork_cache'").fetchone()
    groups = {}
    for year in sorted(set(years), reverse=True):
        for payload, override in db.execute("""
                SELECT w.payload,o.work_id FROM catalog_works w
                LEFT JOIN catalog_metadata_overrides o ON o.work_id=w.id
                WHERE w.year=? ORDER BY w.id""", (year,)):
            work = json.loads(payload)
            scope = Catalog.tmdb_scope(work)
            mapping = work.get('tmdb_mapping') or {}
            if not scope:
                continue
            target = (*scope[:3], None)
            subjects, first_year = groups.setdefault(target, (set(), year))
            subject = str((work.get('provider_ids') or {}).get('bangumi') or '')
            if (override or mapping.get('status') != 'linked' or not subject.isdigit()
                    or int(subject) <= 0 or scope[3] is not None or Catalog.tmdb_part_start(work) > 1):
                subjects.add(None)
            subjects.add(subject)
    for scope, (subjects, year) in groups.items():
        name = Catalog._artwork_scope_string(scope)
        if None in subjects or len(subjects) != 1:
            yield year, scope, 'ambiguous'
            continue
        if has_cache and db.execute("""SELECT 1 FROM artwork_cache WHERE cache_key=?
                AND verified_textless=1 AND state IN ('ready','stale')""", ('poster:'+name,)).fetchone():
            yield year, scope, 'approved'
            continue
        row = db.execute('SELECT payload FROM catalog_cache WHERE key=? AND expires_at>?',
                         (tmdb_paths.cache_key(scope), now)).fetchone()
        record = json.loads(row[0]) if row else {}
        if record.get('scope') == list(scope) and tmdb_paths.gallery(record, 'poster', neutral_only=True):
            yield year, scope, 'candidate'
            continue
        check = db.execute('SELECT payload FROM catalog_cache WHERE key=? AND expires_at>?',
                           (PREFIX+name, now)).fetchone()
        yield year, scope, json.loads(check[0])['status'] if check else 'pending'


def fill(store, api, scope):
    key = tmdb_paths.cache_key(scope)
    name = Catalog._artwork_scope_string(scope)
    old = tmdb_paths.load(store, scope)
    if tmdb_paths.gallery(old, 'poster', neutral_only=True):
        return 'candidate'
    media, ident, season, _ = scope
    path = f'/{media}/{ident}' + (f'/season/{season}' if season is not None else '')
    data = api.call(path, {'append_to_response':'images','include_image_language':'null'})
    entity = data.get('id')
    if (type(entity) is not int or entity < 1 or (season is None and str(entity) != ident)
            or (season is not None and (type(data.get('season_number')) is not int
                or data['season_number'] != season or old.get('tmdb_season_id') not in (None,entity)))):
        raise AppError('TMDB_ID_MISMATCH', '季别不一致')
    now = time.time()
    rows = tmdb_paths._gallery(data, 'poster', now)
    if not rows:
        store.cache_set(PREFIX+name, {'status':'no_candidate'}, 86400)
        return 'no_candidate'
    with store.transaction() as db:
        prior = db.execute('SELECT payload FROM catalog_cache WHERE key=? AND expires_at>?',(key,now)).fetchone()
        if (json.loads(prior[0]) if prior else {}) != old:
            return 'changed'
        # Keep historical posters and all unrelated fields. Do not mark episode
        # or backdrop refreshes complete, or automatically approve any pixels.
        paths = {row['file_path'] for row in rows}
        record = {**old, 'scope':list(scope), 'posters':rows+[
            row for row in old.get('posters',[]) if row.get('file_path') not in paths]}
        if season is not None:
            record['tmdb_season_id'] = entity
        db.execute("""INSERT INTO catalog_cache VALUES(?,?,?) ON CONFLICT(key)
                      DO UPDATE SET payload=excluded.payload,expires_at=excluded.expires_at""",
                   (key,json.dumps(record),now+tmdb_paths.MAX_AGE))
    return 'saved'


def run(store, api, queue, limit, interval, sleep=time.sleep):
    for index, (year, scope) in enumerate(queue[:limit]):
        if index:
            sleep(interval)
        if store.cache_get(Metadata.RATE_LIMIT_KEY):
            print('cooldown')
            return 2
        name = Catalog._artwork_scope_string(scope)
        try:
            result = fill(store, api, scope)
        except AppError as error:
            status = getattr(error,'provider_status',None)
            if status == 429:
                delay = retry_after_seconds(getattr(error,'retry_after',None))
                store.cache_set(Metadata.RATE_LIMIT_KEY,time.time()+delay,delay)
                print(year,name,'rate_limited',delay)
                return 2
            if status in (401,403) or error.code in ('TMDB_NOT_CONFIGURED','TMDB_AUTH_FAILED'):
                print('check_tmdb_settings')
                return 2
            result = 'missing' if status == 404 else 'retry'
            store.cache_set(PREFIX+name,{'status':result},86400 if status == 404 else 3600)
        print(year,name,result,flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    parser.add_argument('--data',type=Path,required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--years',type=int,nargs='+')
    mode.add_argument('--daily',action='store_true')
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--limit',type=int,default=8)
    parser.add_argument('--interval',type=int,default=15)
    args = parser.parse_args()
    current = datetime.datetime.now(HONG_KONG).year
    years = [current] if args.daily else args.years or [2026,2025,2024]
    if not 1 <= args.limit <= 24 or not 10 <= args.interval <= 3600 or not all(2000 <= y <= current for y in years):
        parser.error('check years, limit and interval')
    dbfile = args.data.resolve()/'mikan115.sqlite'
    if not dbfile.is_file() or dbfile.is_symlink():
        parser.error('expected initialized data directory')
    with closing(sqlite3.connect(dbfile.as_uri()+'?mode=ro',uri=True)) as db:
        rows = list(plan(db,years,time.time()))
    for year in sorted(set(years),reverse=True):
        counts = {}
        for y,scope,state in rows:
            if year == y:
                counts[state] = counts.get(state,0)+1
        print(year,json.dumps(counts,sort_keys=True))
    pending = [(year,scope) for year,scope,state in rows if state == 'pending']
    if not args.apply or not pending:
        return 0
    if not (dbfile.parent/'secret.key').is_file():
        parser.error('expected initialized instance')
    store = Store(dbfile.parent)
    return run(store,Metadata(store),pending,args.limit,args.interval)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        sys.exit('poster maintenance stopped; check local database and provider settings')

