"""Bounded, disposable storage for public first-page display snapshots only.

This database has no acquisition authority. In particular, it never stores a
magnet, torrent, session, inventory, or a user's selection. Callers must still
resolve and recheck a release through the normal acquisition path.
"""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
import zlib

from .http_client import retry_after_seconds


class PublicPreviewCache:
    TTL = 7 * 86400
    EMPTY_TTL = 86400
    AUDIT_INTERVAL = 6 * 3600
    DEFAULT_BUDGET = 256 * 1024 * 1024
    MAX_RAW = 512 * 1024
    SOURCES = ('mikan', 'garden')
    ITEM_FIELDS = frozenset(('resourceHash', 'infohash', 'title', 'size_bytes', 'pubDate',
                            'provider', 'sources', 'seeders', 'mikan_reference', 'quality_score',
                            'size','sizeBytes','isBatch','subgroupId','subgroupName','preview_page','preview_group'))
    RELEASE_FIELDS = frozenset(('group_id', 'group', 'version', 'version_label', 'resolution',
        'subtitle_mode', 'codec', 'profile', 'season', 'episodes', 'explicit_season', 'batch',
        'revision', 'episode_review_reason'))

    def __init__(self, path, *, budget=DEFAULT_BUDGET, interval=2, clock=time.time):
        self.path = Path(path)
        self.budget = max(64 * 1024, int(budget) // 4096 * 4096)
        self.interval = max(0, float(interval))
        self.clock = clock
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute('PRAGMA journal_mode=DELETE')
            db.execute('PRAGMA auto_vacuum=FULL')
            db.execute('PRAGMA journal_size_limit=0')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS snapshots (
                    key TEXT PRIMARY KEY, source TEXT NOT NULL, source_id TEXT NOT NULL,
                    verified REAL NOT NULL, payload BLOB NOT NULL, raw_bytes INTEGER NOT NULL,
                    item_count INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS targets (
                    key TEXT PRIMARY KEY, source TEXT NOT NULL, source_id TEXT NOT NULL,
                    work_id TEXT NOT NULL DEFAULT '', priority INTEGER NOT NULL DEFAULT 0,
                    dirty INTEGER NOT NULL DEFAULT 1, due REAL NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0, last_outcome TEXT NOT NULL DEFAULT 'pending',
                    fingerprint TEXT NOT NULL DEFAULT '',generation INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS providers (
                    source TEXT PRIMARY KEY, next_allowed REAL NOT NULL DEFAULT 0,
                    failures INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS control (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS episode_targets (
                    key TEXT PRIMARY KEY, source TEXT NOT NULL, source_id TEXT NOT NULL,
                    work_id TEXT NOT NULL, scope TEXT NOT NULL, cursor INTEGER NOT NULL DEFAULT 1,
                    complete INTEGER NOT NULL DEFAULT 0, due REAL NOT NULL DEFAULT 0,
                    last_outcome TEXT NOT NULL DEFAULT 'pending', generation INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS targets_due ON targets(source,dirty,due,priority);
                CREATE INDEX IF NOT EXISTS snapshots_verified ON snapshots(verified);
            ''')
            if 'generation' not in {r['name'] for r in db.execute('PRAGMA table_info(targets)')}:
                db.execute('ALTER TABLE targets ADD COLUMN generation INTEGER NOT NULL DEFAULT 0')

    @contextmanager
    def _db(self):
        with self._lock:
            db = sqlite3.connect(self.path, timeout=5)
            db.row_factory = sqlite3.Row
            try:
                db.execute('PRAGMA max_page_count=' + str(self.budget // 4096))
                yield db
                db.commit()
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()

    @classmethod
    def key(cls, source, source_id, scope=None):
        if source not in cls.SOURCES or not re.fullmatch(r'[1-9]\d{0,11}', str(source_id)):
            raise ValueError('invalid public source identity')
        # Work aliases share one public page. Provider remaps always get a new key.
        identity = json.dumps([3, source, str(source_id), 25] + ([scope] if scope is not None else []), separators=(',', ':'))
        return 'resource-preview:v3:' + hashlib.sha256(identity.encode()).hexdigest()

    @staticmethod
    def _scalar(value):
        if value is None or type(value) in (bool, int, float):
            return value
        if isinstance(value, str):
            return value[:600]
        if isinstance(value, list):
            return [v[:120] if isinstance(v, str) else v for v in value[:501]
                    if type(v) in (str, int, bool)]
        return None

    @classmethod
    def compact(cls, result, source):
        """Positive allowlist: unknown/private nested fields cannot reach disk."""
        if result.get('status') or not isinstance(result.get('items'), list):
            raise ValueError('only verified successful pages can be cached')
        items = []
        seen = set()
        for item in result['items'][:25]:
            if not isinstance(item, dict) or item.get('provider') != source:
                raise ValueError('invalid public item provider')
            identity = item.get('infohash') or item.get('resourceHash')
            if not isinstance(identity, str) or not re.fullmatch(r'[a-fA-F0-9]{40}', identity):
                raise ValueError('invalid public release identity')
            if identity.lower() in seen:
                continue
            seen.add(identity.lower())
            clean = {k: cls._scalar(v) for k, v in item.items() if k in cls.ITEM_FIELDS}
            release=item.get('release') or {}
            if not isinstance(release,dict):raise ValueError('invalid public release labels')
            clean['release'] = {k: cls._scalar(v) for k, v in release.items()
                                if k in cls.RELEASE_FIELDS}
            items.append(clean)
        groups = [{k: cls._scalar(g[k]) for k in ('id', 'name', 'more') if k in g}
                  for g in result.get('groups', [])[:500] if isinstance(g, dict)]
        data = {'items': items, 'page': 1, 'more': bool(result.get('more')), 'status': {},
                'source': source, 'groups': groups}
        for flag in ('preview_rss','preview_incomplete'):
            if flag in result:data[flag]=bool(result[flag])
        if 'episode_scope' in result:
            data.update(episode_scope=result['episode_scope'], preview_complete=bool(result.get('preview_complete')))
            for name in ('episode_current_items','episode_previous_items'):
                if name in result:
                    data[name]=cls.compact({'items':result[name],'status':{},'source':source},source)['items']
        return data

    def get(self, source, source_id, *, stale=False, scope=None):
        key = self.key(source, source_id, scope)
        with self._db() as db:
            row = db.execute('SELECT * FROM snapshots WHERE key=?', (key,)).fetchone()
        lifetime=self.TTL if row and row['item_count'] else self.EMPTY_TTL
        if not row or (not stale and self.clock() - row['verified'] >= lifetime):
            return None
        try:
            decoder = zlib.decompressobj()
            raw = decoder.decompress(row['payload'], self.MAX_RAW + 1)
            if (len(raw) > self.MAX_RAW or len(raw)!=row['raw_bytes'] or not decoder.eof or decoder.unused_data
                    or row['source']!=source or row['source_id']!=str(source_id)):
                return None
            data = json.loads(raw)
            if not isinstance(data,dict) or data.get('source')!=source or data.get('page')!=1:
                return None
            data=self.compact(data,source)
            if data.get('episode_scope') != scope:
                return None
        except (ValueError, zlib.error):
            return None
        data['preview_verified_at'] = int(row['verified'])
        data['preview_outcome'] = 'ready' if data['items'] else ('pending' if scope is not None and not data.get('preview_complete') else 'empty')
        data['preview_cached'] = True
        data['preview_stale'] = self.clock() - row['verified'] >= lifetime
        return data

    def generation(self, source, source_id):
        with self._db() as db:
            row=db.execute('SELECT generation FROM targets WHERE key=?',(self.key(source,source_id),)).fetchone()
        return row['generation'] if row else 0

    def put(self, source, source_id, result, *, generation=None, scope=None):
        data = self.compact(result, source)
        if data.get('episode_scope') != scope:
            raise ValueError('public snapshot scope mismatch')
        raw = json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
        payload = zlib.compress(raw, 6)
        if len(raw) > self.MAX_RAW or len(payload) > min(256 * 1024, self.budget // 4):
            return False
        key = self.key(source, source_id, scope)
        # Reserve enough space before the transaction, including rollback journal.
        # Each evicted row is committed; auto_vacuum returns its pages to the OS.
        reserve = len(payload) * 2 + 32768
        while self.disk_bytes() + reserve > self.budget:
            with self._db() as db:
                oldest = db.execute('SELECT key FROM snapshots WHERE key<>? ORDER BY verified LIMIT 1', (key,)).fetchone()
                if not oldest:
                    return False
                db.execute('DELETE FROM snapshots WHERE key=?', (oldest['key'],))
        try:
            with self._db() as db:
                if scope is not None and generation is not None:
                    target=db.execute('SELECT generation FROM episode_targets WHERE key=?',(key,)).fetchone()
                    if not target or target['generation']!=generation:return False
                db.execute('INSERT OR REPLACE INTO snapshots VALUES(?,?,?,?,?,?,?)',
                           (key, source, str(source_id), self.clock(), payload, len(raw), len(data['items'])))
                db.execute("UPDATE targets SET dirty=0,due=?,attempts=0,last_outcome=? WHERE key=? AND (? IS NULL OR generation=?)",
                           (self.clock() + (self.TTL if data['items'] else self.EMPTY_TTL),
                            'ready' if data['items'] else 'empty', key,generation,generation))
                db.execute('UPDATE providers SET failures=0 WHERE source=?', (source,))
            return True
        except sqlite3.OperationalError as error:
            if 'full' not in str(error).lower():
                raise
            return False

    def reconcile(self, candidates):
        """Add new verified identities; a partial index never deletes prior success."""
        with self._db() as db:
            entries={self.key(e['source'],e['source_id']):e for e in candidates}
            existing={r['key']:r for r in db.execute('SELECT key,work_id,priority FROM targets')}
            for key,row in existing.items():
                if row['work_id'] and key not in entries:
                    db.execute("UPDATE targets SET work_id='' WHERE key=?",(key,))
            for key,entry in entries.items():
                prior=existing.get(key)
                if prior:
                    if prior['work_id']!=entry['work_id'] or prior['priority']!=entry.get('priority',0):
                        db.execute('UPDATE targets SET work_id=?,priority=? WHERE key=?',
                            (entry['work_id'],entry.get('priority',0),key))
                    continue
                key = self.key(entry['source'], entry['source_id'])
                saved=db.execute('SELECT verified,item_count FROM snapshots WHERE key=?',(key,)).fetchone()
                due=(saved['verified']+(self.TTL if saved['item_count'] else self.EMPTY_TTL)) if saved else 0
                outcome=('ready' if saved['item_count'] else 'empty') if saved else 'pending'
                db.execute('''INSERT INTO targets(key,source,source_id,work_id,priority,dirty,due,last_outcome)
                    VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET
                    work_id=excluded.work_id,priority=excluded.priority''',
                    (key, entry['source'], str(entry['source_id']), entry['work_id'], entry.get('priority', 0),
                     0 if saved else 1,due,outcome))

    def mark_dirty(self, source, source_id):
        key = self.key(source, source_id)
        with self._db() as db:
            db.execute('''INSERT INTO targets(key,source,source_id,generation) VALUES(?,?,?,1)
                ON CONFLICT(key) DO UPDATE SET dirty=1,due=0,last_outcome='pending',generation=generation+1 ''',
                (key, source, str(source_id)))
            db.execute("UPDATE episode_targets SET cursor=1,complete=0,due=0,last_outcome='pending',generation=(SELECT generation FROM targets WHERE key=?) WHERE source=? AND source_id=?",
                       (key,source,str(source_id)))

    def observe(self, source, source_id, hashes, *, dirty=True):
        """Only new hashes invalidate a source; incomplete lists never remove evidence."""
        key = self.key(source, source_id)
        values = sorted({v.lower() for v in hashes if isinstance(v, str) and re.fullmatch(r'[a-fA-F0-9]{40}', v)})
        if not values:
            return False
        # Keep a bounded set of individual hash digests. Unlike a list fingerprint,
        # a temporarily incomplete page cannot trigger a spurious replacement.
        with self._db() as db:
            row = db.execute('SELECT fingerprint FROM targets WHERE key=?', (key,)).fetchone()
            prior = set(json.loads(row['fingerprint'])) if row and row['fingerprint'] else set()
            merged = prior | set(values)
            changed = bool(set(values) - prior)
            if changed:
                # At most 2,000 public release IDs per source, no payload or URLs.
                merged = sorted(merged)[-2000:]
                db.execute('''INSERT INTO targets(key,source,source_id,fingerprint) VALUES(?,?,?,?)
                    ON CONFLICT(key) DO UPDATE SET fingerprint=excluded.fingerprint''',
                    (key, source, str(source_id), json.dumps(merged, separators=(',', ':'))))
                if dirty:
                    db.execute("UPDATE targets SET dirty=1,due=0,last_outcome='pending',generation=generation+1 WHERE key=?",(key,))
                    db.execute("UPDATE episode_targets SET cursor=1,complete=0,due=0,last_outcome='pending',generation=(SELECT generation FROM targets WHERE key=?) WHERE source=? AND source_id=?",
                               (key,source,str(source_id)))
        return changed

    def due(self, *, limit=4, source=None, include_expired=False):
        with self._db() as db:
            return [dict(row) for row in db.execute('''SELECT t.* FROM targets t
                LEFT JOIN providers p ON p.source=t.source
                WHERE t.work_id<>'' AND t.due<=? AND COALESCE(p.next_allowed,0)<=?
                AND (? IS NULL OR t.source=?)
                AND (t.dirty=1 OR (? AND t.last_outcome='ready' AND t.priority>=2000000))
                ORDER BY t.priority DESC,t.dirty DESC,t.due,t.key LIMIT ?''',
                (self.clock(), self.clock(), source, source, bool(include_expired), max(1, min(int(limit), 100))))]

    def episode_target(self, source, source_id, work_id, scope):
        """Persist only public identity/coordinates; cursor survives application restarts."""
        key = self.key(source, source_id, scope)
        with self._db() as db:
            # Bound queue metadata as well as payloads; aliases share this key.
            db.execute('''DELETE FROM snapshots WHERE key IN (SELECT key FROM episode_targets
                ORDER BY due,key LIMIT -1 OFFSET 2048)''')
            db.execute('''DELETE FROM episode_targets WHERE key IN (SELECT key FROM episode_targets
                ORDER BY due,key LIMIT -1 OFFSET 2048)''')
            row = db.execute('SELECT generation FROM targets WHERE key=?', (self.key(source, source_id),)).fetchone()
            generation = row['generation'] if row else 0
            db.execute('''INSERT INTO episode_targets(key,source,source_id,work_id,scope,generation)
                VALUES(?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET work_id=excluded.work_id''',
                (key, source, str(source_id), str(work_id), json.dumps(scope,separators=(',', ':')), generation))
            db.execute('''UPDATE episode_targets SET cursor=1,complete=0,due=0,last_outcome='pending',generation=?
                WHERE key=? AND generation<>?''', (generation,key,generation))
            target = dict(db.execute('SELECT * FROM episode_targets WHERE key=?', (key,)).fetchone())
        return target

    def episode_progress(self, target, *, complete=False, outcome='pending', advance=False, delay=0):
        with self._db() as db:
            db.execute('''UPDATE episode_targets SET cursor=cursor+?,complete=?,due=?,last_outcome=?
                WHERE key=? AND cursor=? AND generation=?''',
                (int(advance), int(complete), self.clock()+delay, outcome,
                 target['key'], target['cursor'], target['generation']))

    def episode_due(self, source=None):
        with self._db() as db:
            return [dict(r) for r in db.execute('''SELECT e.* FROM episode_targets e
                LEFT JOIN providers p ON p.source=e.source
                WHERE e.complete=0 AND e.due<=? AND COALESCE(p.next_allowed,0)<=?
                AND (? IS NULL OR e.source=?) ORDER BY e.due,e.key LIMIT 1''',
                (self.clock(),self.clock(),source,source))]

    def episode_restart(self, target):
        with self._db() as db:
            db.execute("UPDATE episode_targets SET cursor=1,complete=0,due=0,last_outcome='pending' WHERE key=? AND generation=?",
                       (target['key'],target['generation']))

    def audit_due(self, source):
        """One old nonempty page per source per six hours, never a periodic sweep."""
        with self._db() as db:
            name='audit:'+source
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT value FROM control WHERE key=?',(name,)).fetchone()
            if row and float(row['value'])>self.clock():return []
            rows=[dict(r) for r in db.execute('''SELECT t.* FROM targets t
                LEFT JOIN providers p ON p.source=t.source WHERE t.work_id<>'' AND t.source=?
                AND t.dirty=0 AND t.last_outcome='ready' AND t.due<=? AND COALESCE(p.next_allowed,0)<=?
                ORDER BY t.due,t.key LIMIT 1''',(source,self.clock(),self.clock()))]
            if not rows:return []
            db.execute('INSERT OR REPLACE INTO control VALUES(?,?)',(name,str(self.clock()+self.AUDIT_INTERVAL)))
            return rows

    def promote_mikan_rss_refresh(self, *, seconds=900, bid=None):
        with self._db() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mikan_rss_index'").fetchone():return
            db.execute('''UPDATE targets AS t SET due=MIN(t.due,(SELECT ts+? FROM mikan_rss_index r WHERE r.bid=CASE WHEN t.source='garden' THEN 'garden:'||t.source_id ELSE t.source_id END))
                WHERE t.source IN ('mikan','garden') AND t.work_id<>'' AND t.priority>=2000000 AND t.last_outcome='ready' AND t.dirty=0
                AND (? IS NULL OR t.source_id=?) AND EXISTS (SELECT 1 FROM mikan_rss_index r WHERE r.bid=CASE WHEN t.source='garden' THEN 'garden:'||t.source_id ELSE t.source_id END)''',
                (max(900,int(seconds)),bid,bid))

    def budget_skipped(self, source, source_id, *, generation=None):
        with self._db() as db:
            db.execute("UPDATE targets SET dirty=0,due=?,last_outcome='budget_skipped' WHERE key=? AND (? IS NULL OR generation=?)",
                (self.clock()+self.TTL,self.key(source,source_id),generation,generation))

    def permit(self, source):
        if source not in self.SOURCES:
            raise ValueError('invalid public source')
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT next_allowed FROM providers WHERE source=?', (source,)).fetchone()
            if row and row['next_allowed'] > self.clock():
                return False
            db.execute('''INSERT INTO providers(source,next_allowed) VALUES(?,?)
                ON CONFLICT(source) DO UPDATE SET next_allowed=excluded.next_allowed''',
                       (source, self.clock() + self.interval))
            return True

    def retry_delay(self, source):
        with self._db() as db:
            row=db.execute('SELECT next_allowed FROM providers WHERE source=?',(source,)).fetchone()
        return max(0, row['next_allowed']-self.clock()) if row else 0

    def failed(self, source, source_id, error=None):
        key = self.key(source, source_id) if source_id is not None else None
        with self._db() as db:
            row = db.execute('SELECT failures,next_allowed FROM providers WHERE source=?', (source,)).fetchone()
            failures = min(10, (row['failures'] if row else 0) + 1)
            delay = min(3600, 30 * 2 ** (failures - 1))
            if getattr(error, 'provider_status', None) == 429:
                delay = max(delay, retry_after_seconds(getattr(error, 'retry_after', None), now=self.clock(), maximum=2147483647))
            until = max(self.clock() + delay, row['next_allowed'] if row else 0)
            db.execute('''INSERT INTO providers VALUES(?,?,?) ON CONFLICT(source)
                DO UPDATE SET next_allowed=excluded.next_allowed,failures=excluded.failures''',
                (source, until, failures))
            db.execute("UPDATE targets SET attempts=attempts+1,due=?,last_outcome='fetch_failed' WHERE key=?", (until, key))

    def set_paused(self, paused):
        if type(paused) is not bool:
            raise ValueError('paused must be boolean')
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO control VALUES('paused',?)", ('1' if paused else '0',))

    def is_paused(self):
        with self._db() as db:
            row=db.execute("SELECT value FROM control WHERE key='paused'").fetchone()
        return bool(row and row['value']=='1')

    def status(self):
        with self._db() as db:
            paused = db.execute("SELECT value FROM control WHERE key='paused'").fetchone()
            counts = {row['last_outcome']: row['n'] for row in db.execute(
                "SELECT last_outcome,COUNT(*) n FROM targets WHERE work_id<>'' GROUP BY last_outcome")}
            observed=db.execute('SELECT COUNT(*) FROM targets').fetchone()[0]
            providers = {row['source']: {'next_allowed': row['next_allowed'], 'failures': row['failures']}
                         for row in db.execute('SELECT * FROM providers')}
        return {'paused': bool(paused and paused['value'] == '1'), 'queue': counts,
                'eligible_targets':sum(counts.values()),'observed_sources':observed,'providers': providers, **self.stats()}

    def disk_bytes(self):
        return sum(p.stat().st_size for p in (self.path, Path(str(self.path) + '-journal'),
                   Path(str(self.path) + '-wal'), Path(str(self.path) + '-shm')) if p.exists())

    def stats(self):
        with self._db() as db:
            row = db.execute('''SELECT COUNT(*) snapshots,COALESCE(SUM(item_count),0) items,
                COALESCE(SUM(length(payload)),0) compressed_bytes,COALESCE(SUM(raw_bytes),0) raw_bytes,
                SUM(CASE WHEN (item_count>0 AND verified>?) OR (item_count=0 AND verified>?) THEN 1 ELSE 0 END) fresh,
                SUM(CASE WHEN item_count>0 THEN 1 ELSE 0 END) nonempty_snapshots,
                SUM(CASE WHEN item_count=0 THEN 1 ELSE 0 END) empty_markers FROM snapshots''',
                (self.clock() - self.TTL,self.clock()-self.EMPTY_TTL)).fetchone()
            by_source = {r['source']: r['n'] for r in db.execute('SELECT source,COUNT(*) n FROM snapshots GROUP BY source')}
            ready_by_source={r['source']:r['n'] for r in db.execute('SELECT source,COUNT(*) n FROM snapshots WHERE item_count>0 GROUP BY source')}
            rss={'rss_snapshots':0,'rss_compressed_bytes':0}
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mikan_rss_index'").fetchone():
                rss=dict(db.execute('SELECT COUNT(*) rss_snapshots,COALESCE(SUM(size),0) rss_compressed_bytes FROM mikan_rss_index').fetchone())
        return {**dict(row), 'fresh': row['fresh'] or 0,'nonempty_snapshots':row['nonempty_snapshots'] or 0,
                'empty_markers':row['empty_markers'] or 0, 'by_source': by_source,'ready_by_source':ready_by_source,
                'disk_bytes': self.disk_bytes(), 'budget_bytes': self.budget,**rss}
