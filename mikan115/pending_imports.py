"""Private, durable quarantine for releases whose work or episodes need review.

Candidate discovery never changes catalog mappings and never starts a transfer.
The original magnet/source data is encrypted, independently of review corrections.
"""
import hashlib
import json
import secrets
import threading
import time

from .errors import AppError
from .feed_matching import normalized
from .http_client import retry_after_seconds


SCHEMA = '''CREATE TABLE IF NOT EXISTS pending_imports (
 id TEXT PRIMARY KEY,user_id INTEGER NOT NULL REFERENCES users(id),infohash TEXT NOT NULL,
 destination TEXT NOT NULL,original_encrypted TEXT NOT NULL,title TEXT NOT NULL,
 release_json TEXT NOT NULL,reason TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'REVIEW',
 confirmation_json TEXT NOT NULL DEFAULT '{}',candidates_json TEXT NOT NULL DEFAULT '[]',
 candidate_state TEXT NOT NULL DEFAULT 'scheduled',candidate_error TEXT NOT NULL DEFAULT '',
 candidate_due REAL NOT NULL DEFAULT 0,candidate_attempts INTEGER NOT NULL DEFAULT 0,
 version INTEGER NOT NULL DEFAULT 1,transfer_id TEXT NOT NULL DEFAULT '',
 created_at REAL NOT NULL,updated_at REAL NOT NULL,UNIQUE(user_id,infohash,destination))'''


class PendingImports:
    def __init__(self, store, catalog, inventory):
        self.store, self.catalog, self.inventory = store, catalog, inventory
        with self.store.transaction() as db:
            db.execute(SCHEMA)
            db.execute('CREATE INDEX IF NOT EXISTS pending_imports_due ON pending_imports(status,candidate_due)')
        self._next_tick = 0
        self.review_lock = threading.RLock()

    def get(self, user, ident):
        row = self.store.one('SELECT * FROM pending_imports WHERE id=? AND user_id=?', (ident, user['id']))
        if not row:
            raise AppError('PENDING_IMPORT_NOT_FOUND', '待确认资源不存在', 404)
        return row

    @staticmethod
    def public(row):
        confirmation = json.loads(row['confirmation_json'])
        confirmation.pop('magnet_encrypted', None)
        return {key: row[key] for key in ('id', 'title', 'reason', 'status', 'destination', 'version',
                                         'created_at', 'updated_at', 'candidate_state', 'candidate_error', 'transfer_id')} | {
            'release': json.loads(row['release_json']), 'confirmation': confirmation,
            'requires_magnet': row['infohash'].startswith('rss:') and not confirmation.get('infohash'),
            'candidates': json.loads(row['candidates_json'])}

    def list(self, user):
        rows = self.store.all("SELECT * FROM pending_imports WHERE user_id=? AND status!='SUBMITTED' ORDER BY created_at LIMIT 200", (user['id'],))
        count = self.store.one("SELECT count(*) n FROM pending_imports WHERE user_id=? AND status!='SUBMITTED'", (user['id'],))['n']
        return {'items': [self.public(row) for row in rows],
                'count': count, 'has_more': count > len(rows)}

    def save(self, user, item, destination, reason, *, source_reference=None):
        if destination not in {'cloud', 'vps'}:
            raise AppError('INVALID_DESTINATION', '请选择保存位置')
        now = time.time()
        original = {'item': item, 'source_reference': source_reference or {}}
        with self.store.transaction() as db:
            existing = db.execute('SELECT id FROM pending_imports WHERE user_id=? AND infohash=? AND destination=?',
                                  (user['id'], item['infohash'], destination)).fetchone()
            if existing:
                return existing['id']  # A repeated feed/paste never resets a review or replays a task.
            ident = secrets.token_hex(16)
            db.execute('''INSERT INTO pending_imports(id,user_id,infohash,destination,original_encrypted,title,
                release_json,reason,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)''',
                       (ident, user['id'], item['infohash'], destination, self.store.encrypt(json.dumps(original, ensure_ascii=False)),
                        item['title'][:500], json.dumps(item['release'], ensure_ascii=False), reason[:200], now, now))
        return ident

    def ingest_rss(self, user, item, reason, *, destination='cloud', source_reference=None):
        """Called only for an uncertain RSS release; never fetch torrent metadata here.

        Missing magnets remain durable review entries too. The encrypted original
        retains the RSS item; submitting requires the original validated magnet.
        """
        from .magnet_import import describe
        from .workflow import normalize_magnet
        raw = str(item.get('magnet') or item.get('magnetUrl') or '')
        ident, magnet = '', ''
        if raw:
            try:
                ident, magnet = normalize_magnet(raw)
            except AppError:
                pass
        reference = dict(source_reference or {})
        if not ident:
            # Scope non-BTIH identities to a stable feed entry. Titles are mutable,
            # so only use them when the source provides neither a key nor a URL.
            item_key = item.get('key') or reference.get('item_key')
            fingerprint = {'source_reference': reference, 'item_key': item_key}
            if not item_key:
                fingerprint['torrent'] = item.get('torrent')
                if not fingerprint['torrent']:
                    fingerprint['title'] = item.get('title')
            ident = 'rss:' + hashlib.sha256(json.dumps(fingerprint, ensure_ascii=False,
                                                       sort_keys=True).encode()).hexdigest()
        parsed = describe(ident, magnet, str(item.get('title') or '')[:500])
        if isinstance(item.get('release'), dict):
            parsed['release'] = item['release']
        reference['rss_item'] = item
        return self.save(user, parsed, destination, reason, source_reference=reference)

    def original(self, row):
        return json.loads(self.store.decrypt(row['original_encrypted']))['item']

    def confirm(self, user, ident, body):
        row = self.get(user, ident)
        if (set(body)-{'version', 'work_id', 'season', 'episodes', 'magnet'}
                or not {'version', 'work_id', 'season', 'episodes'} <= set(body)
                or type(body.get('version')) is not int):
            raise AppError('INVALID_PENDING_CONFIRMATION', '请确认作品、季度和集号')
        if row['status'] == 'SUBMITTED':
            raise AppError('PENDING_ALREADY_SUBMITTED', '该资源已提交，不能更改关联', 409)
        work_id, season, episodes = body['work_id'], body['season'], body['episodes']
        if not isinstance(work_id, str) or not 1 <= len(work_id) <= 150 or type(season) is not int or not 0 <= season <= 99:
            raise AppError('INVALID_PENDING_CONFIRMATION', '请确认作品和季度')
        if (not isinstance(episodes, list) or not 1 <= len(episodes) <= 500
                or any(type(ep) is not int or not 0 <= ep <= 9999 for ep in episodes)):
            raise AppError('INVALID_PENDING_CONFIRMATION', '请填写明确的集号，合集需逐集确认')
        context = self.inventory.context(work_id)
        if context['season'] is not None and context['season'] != season:
            raise AppError('PENDING_SEASON_MISMATCH', '所选作品季度与确认季号不符', 409)
        confirmation = {'work_id': context['work_id'], 'scope_key': context['scope_key'],
                        'season': season, 'episodes': sorted(set(episodes)), 'confirmed_by': user['id']}
        previous = json.loads(row['confirmation_json'])
        if 'magnet' in body and not isinstance(body['magnet'], str):
            raise AppError('INVALID_MAGNET', '磁力链接格式不正确')
        if body.get('magnet'):
            from .workflow import normalize_magnet
            infohash, magnet = normalize_magnet(body['magnet'])
            if not row['infohash'].startswith('rss:') and infohash != row['infohash']:
                raise AppError('PENDING_MAGNET_MISMATCH', '磁力链接与原始资源不一致', 409)
            confirmation.update(infohash=infohash, magnet_encrypted=self.store.encrypt(magnet))
        elif previous.get('magnet_encrypted'):
            confirmation.update(infohash=previous['infohash'], magnet_encrypted=previous['magnet_encrypted'])
        if not self.original(row).get('magnet') and not confirmation.get('magnet_encrypted'):
            raise AppError('PENDING_MAGNET_REQUIRED', '此 RSS 项未提供磁力，请核对来源后补充有效磁力链接', 409)
        with self.store.transaction() as db:
            changed = db.execute('''UPDATE pending_imports SET confirmation_json=?,status='CONFIRMED',version=version+1,
                updated_at=? WHERE id=? AND user_id=? AND version=? AND status!='SUBMITTED' ''',
                                 (json.dumps(confirmation), time.time(), ident, user['id'], body['version'])).rowcount
            if not changed:
                raise AppError('PENDING_REVIEW_CHANGED', '待确认资源已变化，请刷新后重试', 409)
        return self.public(self.get(user, ident))

    def request_candidates(self, user, ident):
        row = self.get(user, ident)
        # Do not bypass a provider cooldown or retry delay by clicking repeatedly.
        if row['candidate_state'] not in {'scheduled', 'retry'}:
            with self.store.transaction() as db:
                db.execute("UPDATE pending_imports SET candidate_state='scheduled',candidate_due=? WHERE id=? AND user_id=?",
                           (time.time(), ident, user['id']))
        return self.public(self.get(user, ident))

    def tick(self):
        """One bounded background lookup per tick, resume queued work after restart."""
        now = time.time()
        if now < self._next_tick:
            return
        self._next_tick = now + 30
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM pending_imports WHERE status='REVIEW' AND candidate_due<=? ORDER BY created_at LIMIT 1", (now,)).fetchone()
            if not row:
                return
            row = dict(row)
            db.execute('UPDATE pending_imports SET candidate_due=? WHERE id=?', (now + 300, row['id']))
        original = self.original(row)
        query = str(original.get('series_label') or '')[:150]
        if query == '未命名资源':
            query = ''
        candidates = []
        try:
            # Local candidates are suggestions only, even for identical names.
            token = normalized(query)
            if token:
                for entry in self.catalog.all_works():
                    names = [entry.get(key) for key in ('title', 'homeTitle', 'title_romaji', 'title_native', 'series_title')]
                    if not any(token == normalized(name or '') for name in names):
                        continue
                    scope = self.catalog.tmdb_scope(entry)
                    candidates.append({'work_id': str(entry['id']), 'title': entry.get('homeTitle') or entry.get('title'),
                                       'source': 'local', 'season': scope[2] if scope and scope[0] == 'tv' else None})
                    if len(candidates) >= 12:
                        break
            metadata = getattr(self.catalog, 'metadata', None)
            configured = metadata and metadata.status().get('tmdb_configured')
            if configured and query:
                results = metadata.call('/search/multi', {'query': query, 'language': 'zh-CN', 'page': 1})
                if (not isinstance(results, dict) or not isinstance(results.get('results'), list)
                        or (not results['results'] and results.get('total_results') != 0)
                        or any(not isinstance(entry, dict) for entry in results['results'])):
                    raise AppError('TMDB_CANDIDATES_INCOMPLETE', '候选响应不完整')
                for entry in results.get('results', [])[:20]:
                    kind, tmdb_id = entry.get('media_type'), entry.get('id')
                    if kind not in {'tv', 'movie'} or type(tmdb_id) is not int:
                        continue
                    candidates.append({'tmdb_id': tmdb_id, 'media_type': kind,
                                       'title': str(entry.get('name') or entry.get('title') or '')[:200],
                                       'date': str(entry.get('first_air_date') or entry.get('release_date') or '')[:10],
                                       'source': 'TMDB', 'url': f'https://www.themoviedb.org/{kind}/{tmdb_id}'})
            state = 'success' if configured and query else 'local_only'
            if state == 'local_only':
                # Removing a key must not discard previous public suggestions.
                old = json.loads(row['candidates_json'])
                candidates += [entry for entry in old if entry not in candidates]
            error, attempts, due = '', 0, now + 86400
        except AppError as exc:
            # Do not persist provider messages, URLs, or credentials.
            attempts = row['candidate_attempts'] + 1
            delay = min(86400, 60 * 2 ** min(attempts, 10))
            if getattr(exc, 'retry_after', None):
                delay = max(delay, retry_after_seconds(exc.retry_after, maximum=31536000))
            state, error, due = 'retry', '候选来源暂不可用，已安排重试', now + delay
            # A failed refresh must retain previously verified suggestions.
            candidates = json.loads(row['candidates_json']) or candidates
        with self.store.transaction() as db:
            db.execute('''UPDATE pending_imports SET candidates_json=?,candidate_state=?,candidate_error=?,
                candidate_attempts=?,candidate_due=? WHERE id=?''',
                       (json.dumps(candidates, ensure_ascii=False), state, error, attempts, due, row['id']))
