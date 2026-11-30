"""Read-only media inventory reconciliation.

The reconciler is deliberately separate from the media workers.  A scan never
moves, renames or removes a file; it records what was observed and produces a
reviewable plan.  This is important for existing libraries, where a path may
have been curated outside of Mikan115.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from .errors import AppError
from .library import _episodes, _is_video
from .library_paths import storage_root_name


_SCHEMA = """
CREATE TABLE IF NOT EXISTS reconcile_runs (
  id TEXT PRIMARY KEY, scope_type TEXT NOT NULL, scope_key TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL, started_at REAL NOT NULL, finished_at REAL,
  digest TEXT NOT NULL DEFAULT '', summary_json TEXT NOT NULL DEFAULT '{}',
  error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS reconcile_runs_time ON reconcile_runs(started_at DESC);
CREATE TABLE IF NOT EXISTS reconcile_entries (
  id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES reconcile_runs(id),
  entry_key TEXT NOT NULL, scope_type TEXT NOT NULL, source_id TEXT NOT NULL DEFAULT '',
  path TEXT NOT NULL, name TEXT NOT NULL, size INTEGER NOT NULL DEFAULT 0,
  mtime_ns INTEGER NOT NULL DEFAULT 0, kind TEXT NOT NULL, identity_json TEXT NOT NULL DEFAULT '{}',
  state TEXT NOT NULL, fingerprint TEXT NOT NULL, association_json TEXT NOT NULL DEFAULT '{}',
  UNIQUE(run_id,entry_key)
);
CREATE INDEX IF NOT EXISTS reconcile_entries_run ON reconcile_entries(run_id,state);
CREATE TABLE IF NOT EXISTS reconcile_plans (
  id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES reconcile_runs(id),
  status TEXT NOT NULL DEFAULT 'PREVIEW', digest TEXT NOT NULL,
  summary_json TEXT NOT NULL, items_json TEXT NOT NULL, created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS reconcile_associations (
  entry_id TEXT PRIMARY KEY REFERENCES reconcile_entries(id), run_id TEXT NOT NULL,
  work_id TEXT NOT NULL, season INTEGER, status TEXT NOT NULL DEFAULT 'CONFIRMED',
  created_at REAL NOT NULL, updated_at REAL NOT NULL
);
"""


class MediaReconciler:
    """Bounded, persistent and non-destructive media scans."""

    def __init__(self, store, library, workflow=None, catalog=None, strm=None):
        self.store, self.library = store, library
        self.workflow, self.catalog, self.strm = workflow, catalog, strm
        self.scan_lock = threading.Lock()
        with store.transaction() as db:
            db.executescript(_SCHEMA)
            columns = {row['name'] for row in db.execute('PRAGMA table_info(reconcile_associations)')}
            if 'entry_key' not in columns: db.execute("ALTER TABLE reconcile_associations ADD COLUMN entry_key TEXT NOT NULL DEFAULT ''")
            if 'scope_type' not in columns: db.execute("ALTER TABLE reconcile_associations ADD COLUMN scope_type TEXT NOT NULL DEFAULT ''")
            db.execute('CREATE INDEX IF NOT EXISTS reconcile_assoc_key ON reconcile_associations(entry_key,scope_type,status)')

    @staticmethod
    def _digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()

    @staticmethod
    def _safe_json(value):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))

    def _root(self, root_name=''):
        base = self.library.root.resolve()
        name = str(root_name or storage_root_name(self.store)).strip()
        if not name or name in {'.', '..'} or Path(name).name != name or any(c in name for c in '/\\'):
            raise AppError('INVALID_SCAN_ROOT', '扫描目录无效', 400)
        root = (base / name).resolve()
        if not root.is_relative_to(base):
            raise AppError('UNSAFE_LIBRARY_PATH', '扫描目录不安全', 409)
        return root

    def _new_run(self, scope_type, scope_key=''):
        ident = secrets.token_hex(16); now = time.time()
        with self.store.transaction() as db:
            db.execute('INSERT INTO reconcile_runs(id,scope_type,scope_key,status,started_at) VALUES(?,?,?,?,?)',
                       (ident, scope_type, str(scope_key or ''), 'RUNNING', now))
        return ident

    def _entry(self, run_id, *, scope_type, source_id='', path='', name='', size=0, mtime_ns=0,
               kind='video', identity=None, state='UNMATCHED', association=None):
        identity = identity or {}; association = association or {}
        key = self._digest([scope_type, source_id, path, name, int(size), kind])[:48]
        fp = self._digest([path, name, int(size), int(mtime_ns), kind])
        return {'id': secrets.token_hex(12), 'run_id': run_id, 'entry_key': key,
                'scope_type': scope_type, 'source_id': str(source_id or ''), 'path': str(path),
                'name': str(name), 'size': int(size or 0), 'mtime_ns': int(mtime_ns or 0),
                'kind': kind, 'identity': identity, 'state': state, 'fingerprint': fp,
                'association': association}

    def _write_entries(self, run_id, entries):
        with self.store.transaction() as db:
            for row in entries:
                db.execute('''INSERT OR REPLACE INTO reconcile_entries
                    (id,run_id,entry_key,scope_type,source_id,path,name,size,mtime_ns,kind,identity_json,state,fingerprint,association_json)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (row['id'], run_id, row['entry_key'], row['scope_type'], row['source_id'], row['path'], row['name'],
                     row['size'], row['mtime_ns'], row['kind'], self._safe_json(row['identity']), row['state'],
                     row['fingerprint'], self._safe_json(row['association'])))
                association = db.execute('''SELECT a.work_id,a.season,old.fingerprint AS association_fingerprint
                    FROM reconcile_associations a JOIN reconcile_entries old
                      ON old.entry_key=a.entry_key AND old.scope_type=a.scope_type
                    WHERE a.entry_key=? AND a.scope_type=? AND a.status='CONFIRMED'
                      AND old.run_id<>?
                    ORDER BY a.updated_at DESC LIMIT 1''',
                    (row['entry_key'], row['scope_type'], run_id)).fetchone()
                if not association and row['source_id']:
                    association = db.execute('''SELECT a.work_id,a.season,old.fingerprint AS association_fingerprint FROM reconcile_associations a
                        JOIN reconcile_entries old ON old.entry_key=a.entry_key AND old.scope_type=a.scope_type
                        WHERE a.status='CONFIRMED' AND old.source_id=? AND old.scope_type=?
                        AND old.run_id<>?
                        ORDER BY a.updated_at DESC LIMIT 1''',(row['source_id'],row['scope_type'],run_id)).fetchone()
                fingerprint_matches = (not association or not association['association_fingerprint']
                                       or str(association['association_fingerprint']) == str(row['fingerprint']))
                if association and fingerprint_matches and row['state'] in {'MANAGED','UNMATCHED','DUPLICATE'}:
                    db.execute('UPDATE reconcile_entries SET state=\'ASSOCIATED\',association_json=? WHERE id=?',
                               (self._safe_json({'work_id': association['work_id'], 'season': association['season']}), row['id']))

    def _local_entries(self, run_id, root_name=''):
        root = self._root(root_name)
        if not root.exists():
            return [], {'root': str(root.relative_to(self.library.root.resolve())), 'files': 0}
        managed = {}
        for row in self.store.all('SELECT id,file_id,name,size,target_path,status FROM library_items'):
            try:
                path = Path(row['target_path']).resolve()
                if path.is_relative_to(self.library.root.resolve()):
                    managed[str(path)] = row
            except (OSError, TypeError):
                continue
        try:
            strm_source = self.store.all("SELECT * FROM strm_items WHERE status IN ('ACTIVE','WRITING')")
        except Exception:
            # StrmManager is optional during migrations and in lightweight
            # catalog-only installations.
            strm_source = []
        strm_rows = {str(Path(row['target_path']).resolve()).replace('.strm', ''): row for row in strm_source}
        entries = []; seen = set(); limit = 5000
        for current, dirs, files in os.walk(root, followlinks=False):
            dirs[:] = [d for d in dirs if not (Path(current) / d).is_symlink()]
            for filename in files:
                if len(entries) >= limit: break
                path = Path(current) / filename
                try:
                    if path.is_symlink() or not path.is_file(): continue
                    stat = path.stat()
                except OSError:
                    continue
                suffix = path.suffix.lower()
                if not (_is_video(filename) or suffix == '.strm'): continue
                resolved = str(path.resolve()); seen.add(resolved)
                rel = path.resolve().relative_to(self.library.root.resolve()).as_posix()
                row = managed.get(resolved)
                kind = 'strm' if suffix == '.strm' else 'video'
                ident = {'episodes': sorted([list(ep) for ep in _episodes(filename)]) if kind == 'video' else []}
                assoc = {}
                if row:
                    assoc = {'library_item_id': row['id'], 'file_id': row['file_id']}
                    state = 'MANAGED' if str(row.get('status')) == 'COMPLETE' and int(row.get('size') or 0) == stat.st_size else 'DRIFT'
                elif kind == 'strm' and str(path.with_suffix('')) in strm_rows:
                    item = strm_rows[str(path.with_suffix(''))]
                    assoc = {'strm_id': item['id'], 'transfer_id': item['transfer_id'], 'file_id': item['file_id']}
                    state = 'MANAGED'
                else:
                    state = 'UNMATCHED'
                entries.append(self._entry(run_id, scope_type='local', source_id=assoc.get('file_id') or '',
                                           path=rel, name=filename, size=stat.st_size, mtime_ns=stat.st_mtime_ns,
                                           kind=kind, identity=ident, state=state, association=assoc))
            if len(entries) >= limit: break
        # A bounded walk is only a partial observation.  Do not turn files
        # outside the observed prefix into false missing records.
        limited = len(entries) >= limit
        if not limited:
            # Missing records are represented in the plan rather than silently omitted.
            for path, row in managed.items():
                if path not in seen and str(row.get('status')) == 'COMPLETE':
                    try: rel = Path(path).relative_to(self.library.root.resolve()).as_posix()
                    except ValueError: continue
                    entries.append(self._entry(run_id, scope_type='local', source_id=row['file_id'], path=rel,
                                               name=row['name'], size=row['size'], kind='video',
                                               identity={'episodes': [list(x) for x in _episodes(row['name'])]},
                                               state='MISSING', association={'library_item_id': row['id'], 'file_id': row['file_id']}))
            # A user-confirmed external file is also an inventory expectation.
            # Keep it visible as missing after a later scan without creating a
            # library_items row or touching the file system.
            confirmed = self.store.all('''SELECT a.entry_key,a.work_id,a.season,e.path,e.name,e.size,e.identity_json
                FROM reconcile_associations a JOIN reconcile_entries e
                  ON e.entry_key=a.entry_key AND e.scope_type='local'
                WHERE a.scope_type='local' AND a.status='CONFIRMED'
                  AND e.id=(SELECT newest.id FROM reconcile_entries newest
                            WHERE newest.entry_key=a.entry_key AND newest.scope_type='local'
                            ORDER BY newest.rowid DESC LIMIT 1)''')
            for row in confirmed:
                try: absolute=str((self.library.root / row['path']).resolve())
                except (OSError,TypeError): continue
                if absolute in seen or absolute in managed: continue
                try: identity=json.loads(row['identity_json'] or '{}')
                except (TypeError,ValueError): identity={}
                entries.append(self._entry(run_id,scope_type='local',source_id='',path=row['path'],name=row['name'],
                                           size=row['size'],kind='video',identity=identity,state='MISSING',
                                           association={'work_id':row['work_id'],'season':row['season']}))
        # Mark duplicate episode identities without deciding which copy to keep.
        groups = {}
        for row in entries:
            eps = tuple(tuple(x) for x in row['identity'].get('episodes', []))
            if row['kind'] == 'video' and eps and row['state'] not in {'MISSING'}:
                series = str(Path(row['path']).parent)
                groups.setdefault((series, eps), []).append(row)
        for rows in groups.values():
            if len(rows) > 1:
                for row in rows:
                    if row['state'] in {'MANAGED', 'UNMATCHED'}: row['state'] = 'DUPLICATE'
        return entries, {'root': str(root.relative_to(self.library.root.resolve())), 'files': len(entries), 'limited': limited}

    def _cloud_entries(self, run_id, series_key='', authorized_dirs=()):
        """Enumerate only the verified binding root, with bounded recursion.

        A complete directory listing is required before a known cloud file is
        reported missing. This prevents a provider timeout or a size limit
        from turning a partial scan into a destructive-looking repair plan.
        """
        if not self.workflow:
            raise AppError('CLOUD_SCAN_UNAVAILABLE', '云端扫描暂不可用', 503)
        binding = self.store.binding(False)
        if not binding or not binding.get('ready'):
            raise AppError('COOKIE_REQUIRED', '请先连接 115', 409)
        if not isinstance(authorized_dirs, (list, tuple)) or len(authorized_dirs) > 64:
            raise AppError('INVALID_SCAN_ROOT', '云端目录无效', 400)
        allowed = []
        for raw in authorized_dirs or ():
            if not isinstance(raw, str): raise AppError('INVALID_SCAN_ROOT', '云端目录无效', 400)
            parts = [part for part in raw.replace('\\', '/').split('/') if part]
            if any(part in {'.', '..'} or '\0' in part for part in parts):
                raise AppError('INVALID_SCAN_ROOT', '云端目录无效', 400)
            allowed.append('/'.join(parts))
        def selected(path):
            return not allowed or any(path == item or path.startswith(item + '/') or item.startswith(path + '/') for item in allowed)
        entries = []; visited = set(); complete = set(); queue = [(str(binding['root_cid']), '')]; incomplete = False
        max_dirs, max_files = 250, 5000
        # Keep the provider lock only around one network call.  A large cloud
        # scan must not block transfers or VPS downloads for its whole run.
        with self.workflow.connection_lock:
            bound = self.store.binding(False)
            try:
                cookie = self.store.decrypt(bound['cookie_encrypted']); pan = self.workflow.pan_factory(cookie)
            except Exception:
                raise AppError('COOKIE_REQUIRED', '请先连接 115', 409)
            pan.verify_child('0', bound['root_cid'], bound['root_name'])
        cloud_identity=self._digest([bound['account_uid'],bound['root_cid']])
        layouts = self.store.all('''SELECT l.*,s.name AS series_name,s.cid AS series_cid
                FROM cloud_layouts l JOIN cloud_series s ON s.series_key=l.series_key
                WHERE l.status='PUBLISHED' AND (?='' OR l.series_key=?)''', (series_key, series_key))
        expected = {}
        for row in self.store.all('''SELECT o.remote_id,o.file_id,o.name,o.size,o.transfer_id,l.target_cid,l.series_key
                FROM cloud_outputs o JOIN cloud_layouts l ON l.transfer_id=o.transfer_id
                WHERE o.status='DONE' AND l.status='PUBLISHED' AND o.remote_id<>'' AND (?='' OR l.series_key=?)''', (series_key, series_key)):
            expected.setdefault(str(row.get('target_cid') or ''), []).append(row)
        known = {str(row['remote_id']): row for rows in expected.values() for row in rows if row.get('remote_id')}
        while queue and len(visited) < max_dirs and len(entries) < max_files:
            cid, rel = queue.pop(0)
            if cid in visited: continue
            visited.add(cid)
            try:
                with self.workflow.connection_lock:
                    current = self.store.binding(False)
                    if (not current or not current.get('ready') or
                            str(current.get('account_uid')) != str(bound.get('account_uid')) or
                            str(current.get('root_cid')) != str(bound.get('root_cid')) or
                            str(current.get('cookie_encrypted')) != str(bound.get('cookie_encrypted'))):
                        raise AppError('CLOUD_SCOPE_CHANGED', '115 绑定已变化，请重新扫描', 409)
                    remote = pan.list_files(cid)
            except AppError:
                raise
            except Exception:
                incomplete = True
                continue
            seen = set(); complete.add(cid)
            for item in remote:
                name = str(item.get('n') or item.get('name') or '').strip()
                child = str(item.get('cid') or '')
                fid = str(item.get('fid') or '')
                child_rel = '/'.join(part for part in (rel, name) if part)
                if not fid and child.isdigit() and child != '0':
                    if selected(child_rel): queue.append((child, child_rel))
                    continue
                if not fid or not _is_video(name) or not selected(rel): continue
                seen.add(fid); size = int(item.get('s') or item.get('size') or 0); match = known.get(fid)
                if match:
                    state = 'MANAGED' if int(match['size']) == size and str(match.get('target_cid') or cid) == cid and str(match['name']) == name else 'DRIFT'
                    assoc = {'transfer_id': match['transfer_id'], 'file_id': match['file_id']}
                else:
                    by_name = next((row for row in expected.get(cid, []) if str(row['name']) == name and int(row['size']) == size), None)
                    state = 'DRIFT' if by_name else 'UNMATCHED'; assoc = ({'transfer_id': by_name['transfer_id'], 'file_id': by_name['file_id']} if by_name else {})
                entries.append(self._entry(run_id, scope_type='cloud', source_id=fid, path=child_rel, name=name,
                                           size=size, kind='video', identity={'episodes': [list(x) for x in _episodes(name)],
                                           'cloud_identity':cloud_identity}, state=state, association=assoc))
                if len(entries) >= max_files: break
            if cid in expected and cid in complete and selected(rel):
                for old in expected[cid]:
                    if str(old['remote_id']) in seen: continue
                    entries.append(self._entry(run_id,scope_type='cloud',source_id=old['remote_id'],
                        path='/'.join(part for part in (rel, str(old['name'])) if part), name=old['name'], size=old['size'],
                        kind='video', identity={'episodes': [list(x) for x in _episodes(old['name'])]}, state='MISSING',
                        association={'transfer_id': old['transfer_id'], 'file_id': old['file_id']}))
        partial = incomplete or bool(queue) or len(visited) >= max_dirs or len(entries) >= max_files
        if partial:
            entries=[entry for entry in entries if entry['state']!='MISSING']
        elif not series_key:
            present={row['entry_key'] for row in entries}
            remote_ids={row['source_id'] for row in entries if row['state']!='MISSING'}
            for old in self.store.all("""SELECT e.* FROM reconcile_associations a
                        JOIN reconcile_entries e ON e.id=a.entry_id WHERE a.scope_type='cloud' AND a.status='CONFIRMED'"""):
                identity=json.loads(old['identity_json'])
                covered=not allowed or any(old['path'].startswith(directory+'/') for directory in allowed)
                if old['entry_key'] in present or not covered or identity.get('cloud_identity')!=cloud_identity:continue
                entries.append(self._entry(run_id,scope_type='cloud',source_id=old['source_id'],path=old['path'],
                                               name=old['name'],size=old['size'],identity=identity,
                                               state='DRIFT' if old['source_id'] in remote_ids else 'MISSING'))
        return entries, {'directories': len(visited), 'files': len(entries), 'partial': partial, 'series': len(layouts)}

    def _strm_entries(self, run_id):
        # Local scanning already records sidecars. This pass adds DB rows whose
        # sidecar disappeared, including cloud STRM entries with no VPS video.
        entries = []
        root = self.library.root.resolve()
        present = set()
        for row in self.store.all("SELECT * FROM strm_items WHERE status IN ('ACTIVE','WRITING')"):
            target = Path(row['target_path']).resolve().with_suffix('.strm')
            try:
                if not target.is_relative_to(root): continue
                rel = target.relative_to(root).as_posix(); present.add(str(target))
                origin=self.store.setting('strm_origin','')
                health=self.strm.local_state(row,origin) if origin and hasattr(self.strm,'local_state') else ('OK' if target.is_file() else 'MISSING_LINK')
                if health!='OK':
                    entries.append(self._entry(run_id, scope_type='strm', source_id=row['id'], path=rel, name=target.name,
                                               size=0, kind='strm', state='MISSING' if health=='MISSING_LINK' else 'DRIFT',
                                               association={'strm_id':row['id']}))
            except (OSError, ValueError):
                continue
        return entries, {'missing': len(entries)}

    def _plan(self, run_id):
        rows = self.store.all('SELECT * FROM reconcile_entries WHERE run_id=? ORDER BY id', (run_id,))
        items = []
        for row in rows:
            try: identity = json.loads(row['identity_json'])
            except (TypeError, ValueError): identity = {}
            if row['state'] in {'MISSING', 'DRIFT', 'DUPLICATE', 'UNMATCHED'}:
                items.append({'entry_id': row['id'], 'state': row['state'], 'scope': row['scope_type'],
                              'path': row['path'], 'name': row['name'], 'size': row['size'],
                              'mtime_ns': row['mtime_ns'], 'fingerprint': row['fingerprint'],
                              'entry_key': row['entry_key'], 'source_id': row['source_id'], 'identity': identity})
        counts = {}
        for item in items: counts[item['state']] = counts.get(item['state'], 0) + 1
        payload = {'counts': counts, 'items': items}
        digest = self._digest(payload); plan_id = secrets.token_hex(16); now = time.time()
        with self.store.transaction() as db:
            db.execute('INSERT INTO reconcile_plans(id,run_id,status,digest,summary_json,items_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
                       (plan_id, run_id, 'PREVIEW', digest, self._safe_json(counts), self._safe_json(items), now, now))
            db.execute('UPDATE reconcile_runs SET status=?,finished_at=?,digest=?,summary_json=? WHERE id=?',
                       ('COMPLETE', now, digest, self._safe_json(counts), run_id))
            # Keep recent previews and every run containing a confirmed
            # association; unconfirmed historical runs are disposable.
            old = [row['id'] for row in db.execute('SELECT id FROM reconcile_runs ORDER BY started_at DESC LIMIT -1 OFFSET 20').fetchall()]
            for old_id in old:
                if db.execute('SELECT 1 FROM reconcile_associations WHERE run_id=? LIMIT 1', (old_id,)).fetchone(): continue
                db.execute('DELETE FROM reconcile_plans WHERE run_id=?', (old_id,))
                db.execute('DELETE FROM reconcile_entries WHERE run_id=?', (old_id,))
                db.execute('DELETE FROM reconcile_runs WHERE id=?', (old_id,))
        return {'id': plan_id, 'run_id': run_id, 'status': 'PREVIEW', 'digest': digest, **payload}

    def scan(self, scope='local', *, root_name='', series_key='', cloud_dirs=()):
        # The worker and the admin preview endpoint share the same persistent
        # run tables.  Do not let overlapping scans invalidate each other's
        # latest preview or consume provider capacity twice.
        if not self.scan_lock.acquire(False):
            raise AppError('RECONCILE_BUSY', '已有扫描正在进行', 409)
        try:
            return self._scan(scope, root_name=root_name, series_key=series_key, cloud_dirs=cloud_dirs)
        finally:
            self.scan_lock.release()

    def _scan(self, scope='local', *, root_name='', series_key='', cloud_dirs=()):
        if scope not in {'local', 'cloud', 'all', 'strm'}:
            raise AppError('INVALID_SCAN_SCOPE', '扫描范围无效', 400)
        run_id = self._new_run(scope, root_name or series_key)
        entries = []; summary = {}
        try:
            if scope in {'local', 'all'}:
                rows, detail = self._local_entries(run_id, root_name); entries.extend(rows); summary.update(detail)
            if scope in {'strm', 'all'}:
                rows, detail = self._strm_entries(run_id); entries.extend(rows); summary.update({'strm_missing': detail['missing']})
            if scope in {'cloud', 'all'}:
                try:
                    rows, detail = self._cloud_entries(run_id, series_key, cloud_dirs); entries.extend(rows); summary.update(detail)
                except AppError as error:
                    if scope == 'cloud': raise
                    # A local/STRM result remains useful when 115 is offline;
                    # retain the error in the run summary for the next retry.
                    summary['cloud_error'] = error.code
            self._write_entries(run_id, entries)
            result = self._plan(run_id); result['summary'] = summary
            return result
        except Exception as error:
            with self.store.transaction() as db:
                db.execute('UPDATE reconcile_runs SET status=?,finished_at=?,error=? WHERE id=?', ('FAILED', time.time(), getattr(error, 'code', 'SCAN_FAILED'), run_id))
            raise

    def latest(self):
        run = self.store.one('SELECT * FROM reconcile_runs ORDER BY started_at DESC LIMIT 1')
        if not run: return {'run': None, 'plan': None}
        plan = self.store.one('SELECT * FROM reconcile_plans WHERE run_id=?', (run['id'],))
        for key in ('summary_json',):
            try: run[key[:-5]] = json.loads(run.pop(key))
            except (TypeError, ValueError): run.pop(key, None)
        if plan:
            try: plan['summary'] = json.loads(plan.pop('summary_json')); plan['items'] = json.loads(plan.pop('items_json'))
            except (TypeError, ValueError): pass
        return {'run': run, 'plan': plan}

    def verified(self, user=None, context=None):
        """Return the last read-only verification summary for inventory UI.

        This method intentionally does not trigger a provider request.  The
        worker/scan endpoints own refresh timing; inventory can safely call it
        while rendering a page.
        """
        latest = self.latest()
        run, plan = latest.get('run'), latest.get('plan')
        if not run:
            return {'verified': False, 'run': None, 'counts': {}}
        counts = (plan or {}).get('summary') or {}
        return {'verified': run.get('status') == 'COMPLETE', 'run': run.get('id'),
                'scope': run.get('scope_type'), 'counts': counts,
                'plan_id': plan.get('id') if plan else None}

    def confirmed(self, user=None, context=None):
        """Return confirmed existing media without fabricating transfer IDs."""
        if not context: return []
        work_id = str(context.get('work_id') or '')
        season = context.get('season')
        rows = self.store.all('''SELECT a.work_id,a.season,a.entry_key,a.scope_type,e.path,e.name,e.size,e.identity_json,e.state
            FROM reconcile_associations a JOIN reconcile_entries e ON e.entry_key=a.entry_key AND e.scope_type=a.scope_type
            WHERE a.status='CONFIRMED' AND a.work_id=? AND (a.season IS ? OR a.season=?)
            AND e.id=(SELECT e2.id FROM reconcile_entries e2 JOIN reconcile_runs r2 ON r2.id=e2.run_id
                      WHERE e2.entry_key=a.entry_key AND e2.scope_type=a.scope_type ORDER BY r2.started_at DESC LIMIT 1)''',
                           (work_id, season, season))
        result = []
        binding=self.store.binding(False) if any(row['scope_type']=='cloud' for row in rows) else None
        cloud_identity=self._digest([binding['account_uid'],binding['root_cid']]) if binding else None
        for row in rows:
            if row['state'] not in {'ASSOCIATED', 'MANAGED', 'DUPLICATE'}: continue
            try: identity = json.loads(row['identity_json'])
            except (TypeError, ValueError): identity = {}
            if row['scope_type']=='cloud' and (not cloud_identity or identity.get('cloud_identity')!=cloud_identity):continue
            episodes = sorted({tuple(item) for item in identity.get('episodes', []) if isinstance(item, list) and len(item) == 2})
            if not episodes: continue
            destination = 'strm' if row['scope_type'] == 'strm' else ('cloud' if row['scope_type'] == 'cloud' else 'vps')
            item={'scope':destination,'episodes':[list(item) for item in episodes],'season':row['season']}
            if user is None or user.get('is_admin'):
                item.update(path=row['path'],name=row['name'],size=row['size'],work_id=row['work_id'])
            result.append(item)
        return result

    def confirmed_work_ids(self, user, page='1'):
        """Page through confirmed works from the latest known scan of each file."""
        if not user or not user.get('is_admin'):
            raise AppError('ADMIN_REQUIRED', '需要管理员权限', 403)
        if not re.fullmatch(r'[1-9][0-9]{0,5}', str(page)):
            raise AppError('INVALID_PAGE', '页码无效')
        page = int(page)
        limit = 50
        binding=self.store.binding(False)
        cloud_identity=self._digest([binding['account_uid'],binding['root_cid']]) if binding else None
        rows = self.store.all('''SELECT DISTINCT a.work_id
            FROM reconcile_associations a
            JOIN reconcile_entries e ON e.entry_key=a.entry_key AND e.scope_type=a.scope_type
            WHERE a.status='CONFIRMED' AND a.work_id!=''
              AND e.id=(SELECT e2.id FROM reconcile_entries e2 JOIN reconcile_runs r2 ON r2.id=e2.run_id
                        WHERE e2.entry_key=a.entry_key AND e2.scope_type=a.scope_type
                        ORDER BY r2.started_at DESC,r2.id DESC LIMIT 1)
              AND e.state IN ('ASSOCIATED','MANAGED','DUPLICATE')
              AND (a.scope_type!='cloud' OR (CASE WHEN json_valid(e.identity_json)
                       THEN json_extract(e.identity_json,'$.cloud_identity') END)=?)
            ORDER BY a.work_id LIMIT ? OFFSET ?''',(cloud_identity,limit+1,(page-1)*limit))
        return {'work_ids':[row['work_id'] for row in rows[:limit]],'page':page,'has_more':len(rows)>limit}

    def run(self, run_id):
        run = self.store.one('SELECT * FROM reconcile_runs WHERE id=?', (str(run_id),))
        if not run: raise AppError('RECONCILE_NOT_FOUND', '扫描记录不存在', 404)
        entries = self.store.all('SELECT * FROM reconcile_entries WHERE run_id=? ORDER BY id', (str(run_id),))
        for row in entries:
            for field in ('identity_json', 'association_json'):
                try: row[field[:-5]] = json.loads(row.pop(field))
                except (TypeError, ValueError): row.pop(field, None)
        return {'run': run, 'entries': entries, 'plan': self.store.one('SELECT * FROM reconcile_plans WHERE run_id=?', (str(run_id),))}

    def _validate_work(self, work_id, season):
        if not str(work_id or '').strip():
            raise AppError('WORK_REQUIRED', '请选择作品', 409)
        if not self.catalog:
            return season if isinstance(season, int) else None
        try: work = self.catalog.work(str(work_id))
        except Exception: raise AppError('WORK_NOT_FOUND', '作品不存在', 404)
        exact = {str(work.get('id') or ''), str(work.get('canonical_id') or '')}
        if str(work_id) not in exact:
            raise AppError('WORK_REQUIRED', '作品标识不匹配', 409)
        scope = self.catalog.tmdb_scope(work) if hasattr(self.catalog, 'tmdb_scope') else None
        if scope and scope[0] == 'tv':
            expected = scope[2]
            if not isinstance(season, int): season = expected
            if season != expected: raise AppError('SEASON_MISMATCH', '季度与作品不匹配', 409)
        elif season is not None:
            raise AppError('SEASON_MISMATCH', '该作品不支持季度', 409)
        return season

    def _recheck_cloud_file(self,row):
        with self.workflow.connection_lock:
            binding=self.store.binding(False)
            identity=json.loads(row['identity_json'])
            if (not binding or not binding['ready']
                    or identity.get('cloud_identity')!=self._digest([binding['account_uid'],binding['root_cid']])):
                raise AppError('RECONCILE_CHANGED','115 目录已变化，请重新扫描',409)
            pan=self.workflow.pan_factory(self.store.decrypt(binding['cookie_encrypted']))
            pan.verify_child('0',binding['root_cid'],binding['root_name'])
            _,current=pan.locate_file(binding['root_cid'],row['path'])
            if str(current.get('fid'))!=row['source_id'] or int(current.get('s',current.get('size',-1)))!=row['size']:
                raise AppError('RECONCILE_CHANGED','云端文件已变化，请重新扫描',409)

    def confirm(self, plan_id, entry_ids=(), *, work_id='', season=None):
        plan = self.store.one('SELECT * FROM reconcile_plans WHERE id=?', (str(plan_id),))
        if not plan: raise AppError('RECONCILE_NOT_FOUND', '修复预览不存在', 404)
        try: requested = {str(x) for x in entry_ids}
        except TypeError: requested = set()
        if len(requested) > 500: raise AppError('TOO_MANY_ENTRIES', '一次最多确认 500 项', 400)
        items = json.loads(plan['items_json'])
        if str(work_id or '').strip(): season = self._validate_work(work_id, season)
        allowed = {str(x['entry_id']) for x in items if x['state'] == 'UNMATCHED'}
        # An unmatched file needs an explicit work ID. A blank ID can only
        # acknowledge the preview; it must never create a guessed association.
        selected = (requested & allowed) if str(work_id or '').strip() else set()
        if requested - {str(x['entry_id']) for x in items}:
            raise AppError('RECONCILE_ENTRY_INVALID', '确认项不属于此预览', 409)
        if selected:
            # A preview is an optimistic read.  Before writing an association,
            # verify both the stored row and (for local media) the actual file
            # still have the same identity.  This prevents an old preview from
            # attaching a replacement file after a path was reused.
            by_id = {str(item['entry_id']): item for item in items}
            root = self.library.root.resolve()
            for entry_id in selected:
                expected = by_id[entry_id]
                current = self.store.one('SELECT * FROM reconcile_entries WHERE id=?', (entry_id,))
                if (not current or str(current['run_id']) != str(plan['run_id'])
                        or str(current['state']) != 'UNMATCHED'
                        or str(current['fingerprint']) != str(expected.get('fingerprint') or '')
                        or str(current['entry_key']) != str(expected.get('entry_key') or '')):
                    raise AppError('RECONCILE_CHANGED', '扫描结果已变化，请重新扫描', 409)
                episodes=json.loads(current['identity_json']).get('episodes',[])
                if season is not None and (not episodes or any(pair[0]!=season for pair in episodes)):
                    raise AppError('SEASON_MISMATCH','文件季号未确认或与作品不一致',409)
                if current['scope_type']=='cloud':
                    self._recheck_cloud_file(current)
                    continue
                if str(current['scope_type']) != 'local':
                    continue
                try:
                    target = root / str(current['path'])
                    if target.resolve()!=target or not target.is_relative_to(root) or not target.is_file():
                        raise OSError('not a regular file')
                    stat = target.stat()
                except (OSError, ValueError):
                    raise AppError('RECONCILE_CHANGED', '文件已变化，请重新扫描', 409)
                if int(stat.st_size) != int(current['size']) or int(stat.st_mtime_ns) != int(current['mtime_ns']):
                    raise AppError('RECONCILE_CHANGED', '文件已变化，请重新扫描', 409)
        now = time.time()
        with self.store.transaction() as db:
            for entry_id in selected:
                entry = db.execute('SELECT entry_key,scope_type FROM reconcile_entries WHERE id=?', (entry_id,)).fetchone()
                if not entry: continue
                db.execute('INSERT OR REPLACE INTO reconcile_associations(entry_id,run_id,entry_key,scope_type,work_id,season,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
                           (entry_id, plan['run_id'], entry['entry_key'], entry['scope_type'], str(work_id), season if isinstance(season, int) else None, 'CONFIRMED', now, now))
                db.execute('UPDATE reconcile_entries SET state=\'ASSOCIATED\',association_json=? WHERE id=?',
                           (self._safe_json({'work_id': str(work_id), 'season': season}), entry_id))
            remaining=[item for item in items if item['entry_id'] not in selected]
            summary=json.loads(plan['summary_json'])
            if selected:summary['UNMATCHED']=max(0,summary.get('UNMATCHED',0)-len(selected))
            db.execute('UPDATE reconcile_plans SET status=?,updated_at=?,items_json=?,summary_json=? WHERE id=?',
                       ('CONFIRMED' if selected else 'REVIEWED',now,self._safe_json(remaining),self._safe_json(summary),plan_id))
        return {'confirmed': len(selected), 'reviewed': len(requested & allowed) if not selected else 0,
                'plan_id': str(plan_id), 'status': 'CONFIRMED' if selected else 'REVIEWED'}

    def tick(self, *, force=False):
        """Run at most one local/STRM scan at a modest interval."""
        now = time.time(); next_at = float(self.store.setting('reconcile_next_at', '0') or 0)
        if not force and now < next_at: return None
        self.store.set_setting('reconcile_next_at', str(now + 900))
        try: return self.scan('all' if self.workflow and self.store.binding(False) else 'local')
        except Exception:
            return None
