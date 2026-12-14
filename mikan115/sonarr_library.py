"""Associate verified VPS files with exact episodes on the managed Sonarr."""
import contextlib
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import time

from .episode_mapping import verified_date
from .errors import AppError, ProviderError
from .library import _is_video
from .library_paths import contained_directory, resolve_root
from .notifications import emit
from .sonarr import match_tvdb_episode, sonarr_id, sonarr_path, tvdb_season_for, unmonitored_series


SCHEMA = '''CREATE TABLE IF NOT EXISTS sonarr_library_jobs (
 task_id TEXT PRIMARY KEY REFERENCES library_tasks(id), state TEXT NOT NULL,
 fingerprint TEXT NOT NULL, series_id INTEGER, command_id INTEGER,
 attempts INTEGER NOT NULL DEFAULT 0, due_at REAL NOT NULL DEFAULT 0,
 error_code TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL,
 snapshot TEXT NOT NULL DEFAULT '{}', service_key TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS sonarr_library_due ON sonarr_library_jobs(state,due_at);
CREATE TABLE IF NOT EXISTS sonarr_library_series (
 service_key TEXT NOT NULL, tvdb_id INTEGER NOT NULL, series_id INTEGER, added TEXT,
 series_path TEXT NOT NULL, directory_identity TEXT NOT NULL,
 initial_name TEXT NOT NULL, initial_identity TEXT NOT NULL,
 PRIMARY KEY(service_key,tvdb_id));'''
_ACTIVE_COMMANDS = {'queued', 'started'}


class ManagedSonarrLibrary:
    def __init__(self, store, sonarr, library, catalog):
        self.store, self.sonarr, self.library, self.catalog = store, sonarr, library, catalog
        self.lock = threading.Lock()
        with store.transaction() as db:
            db.executescript(SCHEMA)
            columns = {row['name'] for row in db.execute('PRAGMA table_info(sonarr_library_jobs)')}
            for name in ('snapshot', 'service_key'):
                if name not in columns:
                    db.execute("ALTER TABLE sonarr_library_jobs ADD COLUMN " + name + " TEXT NOT NULL DEFAULT ''")

    def _canonical_dates(self, work, scope, pairs):
        """Resolve dates independently of the Sonarr filenames and episode numbers."""
        tmdb = scope[1]
        detail = self.catalog.enrich(work)
        public = self.catalog.public_tmdb_data('tv', tmdb)
        dates = {}
        for pair in pairs:
            season, episode = pair
            for source in (detail, public):
                for item in source.get('episodes') or []:
                    if not isinstance(item, dict) or item.get('season_number') != season or item.get('episode_number') != episode:
                        continue
                    if item.get('tmdb_id') and str(item['tmdb_id']) != tmdb:
                        continue
                    if air_date := verified_date(item.get('air_date')):
                        dates.setdefault(pair, set()).add(air_date)
                if pair in dates:
                    break
        # An exact Bangumi episode-to-TMDB record can supply a date when the
        # canonical metadata is available without a TMDB season response.
        if len(dates) != len(pairs):
            self._bangumi_dates(work, tmdb, pairs - dates.keys(), dates)
        if any(len(dates.get(pair, ())) != 1 for pair in pairs):
            raise AppError('SONARR_EPISODE_REQUIRED', '缺少唯一可核验的剧集播出日期', 409)
        return {pair: next(iter(values)) for pair, values in dates.items()}

    def _bangumi_dates(self, work, tmdb, needed, dates):
        subject = sonarr_id((work.get('provider_ids') or {}).get('bangumi'))
        if not subject or not work.get('id'):
            return
        mappings = self.store.all('''SELECT bangumi_episode_id,tmdb_season_number,tmdb_episode_number
            FROM episode_mappings WHERE work_id=? AND bangumi_subject_id=? AND tmdb_id=?
            AND (confidence='verified' OR manual=1)''', (work['id'], str(subject), tmdb))
        wanted = {}
        for row in mappings:
            pair = (row['tmdb_season_number'], row['tmdb_episode_number'])
            if pair in needed and sonarr_id(row['bangumi_episode_id']):
                wanted.setdefault(pair, set()).add(str(row['bangumi_episode_id']))
        if not wanted:
            return
        cached = self.store.all("SELECT payload FROM catalog_cache WHERE key GLOB ?", (f'bangumi:episodes:{subject}:*',))
        payloads = [self.catalog.public_overview.cached_detail(str(subject))]
        payloads.extend(json.loads(row['payload']) for row in cached)
        episode_dates = {}
        for payload in payloads:
            if isinstance(payload, dict) and str(payload.get('id')) == str(subject):
                for episode in payload.get('episodes') or []:
                    if not isinstance(episode, dict):continue
                    if date := verified_date(episode.get('air_date')):
                        ident = str(episode.get('bangumi_episode_id') or episode.get('id') or '')
                        episode_dates.setdefault(ident, set()).add(date)
        for pair, identifiers in wanted.items():
            if len(identifiers) == 1:
                dates[pair] = episode_dates.get(next(iter(identifiers)), set())

    def _remote_path(self, path):
        config = getattr(self.sonarr, 'runtime_config', None)
        mount = getattr(config, 'sonarr_library_path', '')
        root = self.library.root
        remote_root = sonarr_path(mount or str(root))
        relative = path.relative_to(root)
        if remote_root is None:
            raise AppError('SONARR_PATH_INVALID', 'Sonarr 媒体挂载路径无效', 409)
        result = remote_root.joinpath(*relative.parts)
        if not result.is_relative_to(remote_root) or result.relative_to(remote_root).parts != relative.parts:
            raise AppError('SONARR_PATH_INVALID', 'Sonarr 路径与 VPS 目录层级不一致', 409)
        return result

    def _context(self, row):
        if row['cloud_state'] != 'FILES_READY':
            raise AppError('SONARR_CLOUD_NOT_READY', '115 转存尚未完成', 409)
        layout = self.library.workflow.layout
        published = layout.row(row['transfer_id']) if layout else None
        if not published or published['status'] != 'PUBLISHED':
            raise AppError('SONARR_LAYOUT_REQUIRED', '文件整理完成后再登记 Sonarr', 409)
        work = self.catalog.local_work(row['work_id']) or self.catalog.work(row['work_id'], include_episodes=False)
        tvdb = sonarr_id((work.get('provider_ids') or {}).get('tvdb'))
        if not tvdb:
            raise AppError('SONARR_TVDB_REQUIRED', '作品缺少明确的 TVDB 关联', 409)
        scope = self.catalog.tmdb_scope(work)
        if not scope or scope[0] != 'tv':
            raise AppError('SONARR_EPISODE_REQUIRED', '作品缺少可核验的标准季集映射', 409)
        metadata = json.loads(row['metadata'] or '{}')
        task_path = self.library._destination(row['transfer_id'], row['id'], metadata.get('vps_subdirectory') or '',
                                              metadata.get('vps_root_id') or '')
        base = resolve_root(self.library, metadata.get('vps_root_id') or '')
        series_path = contained_directory(self.library.root, base / published['series_name'])
        if task_path != Path(row['root_path']) or not series_path.is_dir():
            raise AppError('SONARR_LAYOUT_REQUIRED', 'Sonarr 系列目录与当前 VPS 入库记录不符', 409)
        items = self.store.all('''SELECT i.*,v.identity AS verified_identity,e.season AS canonical_season,
            e.episodes AS canonical_episodes FROM library_items i
            LEFT JOIN library_verified v ON v.item_id=i.id
            LEFT JOIN transfer_files f ON f.id=i.file_id AND f.transfer_id=?
            LEFT JOIN transfer_episode_numbers e ON e.file_id=f.id
            WHERE i.library_task_id=? AND i.status='COMPLETE' ORDER BY i.id''', (row['transfer_id'], row['id']))
        files = []
        for item in items:
            if not _is_video(item['name']):
                continue
            path = Path(item['target_path'])
            contained_directory(self.library.root, path.parent)
            identity = self.library._file_identity(path)
            if (not path.is_relative_to(task_path) or path.resolve() != path or not identity
                or identity != item['verified_identity'] or path.stat().st_size != item['size']):
                raise AppError('SONARR_FILE_CHANGED', '媒体文件未通过身份校验', 409)
            season = item['canonical_season']
            episodes = json.loads(item['canonical_episodes'] or '[]')
            if (type(season) is not int or season != scope[2] or not episodes
                or any(type(number) is not int or not 1 <= number <= 9999 for number in episodes)
                or (scope[3] is not None and set(episodes) != {scope[3]})):
                raise AppError('SONARR_EPISODE_REQUIRED', '季集尚未确认，停止 Sonarr 登记', 409)
            files.append({'path': str(path), 'remote_path': str(self._remote_path(path)),
                          'size': item['size'], 'identity': identity,
                          'episodes': [[season, number] for number in sorted(set(episodes))]})
        if not files:
            raise AppError('SONARR_MEDIA_REQUIRED', '没有已完成的动画文件', 409)
        pairs = {tuple(pair) for file in files for pair in file['episodes']}
        dates = self._canonical_dates(work, scope, pairs)
        for file in files:
            file['dates'] = [dates[tuple(pair)] for pair in file['episodes']]
        value = {'tvdb': tvdb, 'tvdb_season': tvdb_season_for(work, scope[2]),
                 'series_path': str(series_path), 'remote_series_path': str(self._remote_path(series_path)),
                 'directory_identity': self._directory_identity(series_path), 'task_path': str(task_path), 'files': files}
        encoded = json.dumps(value, sort_keys=True, ensure_ascii=False)
        return {**value, 'fingerprint': hashlib.sha256(encoded.encode()).hexdigest()}

    @staticmethod
    def _directory_identity(path):
        info = path.stat()
        if not info.st_ino:
            raise AppError('SONARR_PATH_INVALID', '无法核验 Sonarr 系列目录身份', 409)
        return f'{info.st_dev}:{info.st_ino}'

    @staticmethod
    def _rows(value):
        if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
            raise ProviderError('SONARR_INVALID', 'Sonarr 返回的列表无效')
        return value

    @staticmethod
    def _id(row):
        value = row.get('id') if isinstance(row, dict) else None
        if type(value) is not int or not sonarr_id(value):
            raise ProviderError('SONARR_INVALID', 'Sonarr 未返回有效标识')
        return value

    def _filesystem(self, path, *, files):
        value = self.sonarr.managed_call('GET', '/filesystem', query={
            'path': str(path), 'includeFiles': 'true' if files else 'false',
            'allowFoldersWithoutTrailingSlashes': 'true'})
        if not isinstance(value, dict):
            raise ProviderError('SONARR_INVALID', 'Sonarr 目录结果无效')
        return value

    def _visible_directory(self, remote_path, *, empty=False):
        parent = self._filesystem(remote_path.parent, files=False)
        if not any(sonarr_path(row.get('path')) == remote_path for row in self._rows(parent.get('directories'))):
            raise AppError('SONARR_PATH_INVISIBLE', 'Sonarr 无法读取已登记的媒体挂载', 409)
        if empty:
            directory = self._filesystem(remote_path, files=True)
            if self._rows(directory.get('directories')) or self._rows(directory.get('files')):
                raise AppError('SONARR_PATH_CONFLICT', 'Sonarr 初始化目录非空', 409)

    def _visible_files(self, files):
        directories = {}
        for file in files:
            path = sonarr_path(file['remote_path'])
            if path.parent not in directories:
                rows = self._rows(self._filesystem(path.parent, files=True).get('files'))
                directories[path.parent] = {sonarr_path(row.get('path')): row.get('size') for row in rows}
            if directories[path.parent].get(path) != file['size']:
                raise AppError('SONARR_PATH_INVISIBLE', 'Sonarr 未看到与 VPS 记录一致的文件', 409)

    def _receipt(self, service, tvdb):
        return self.store.one('SELECT * FROM sonarr_library_series WHERE service_key=? AND tvdb_id=?', (service, tvdb))

    def _initial_directory(self, context, service, receipt):
        if receipt is None:
            path = Path(tempfile.mkdtemp(prefix='.anime115-sonarr-', dir=self.library.root))
            with self.store.transaction() as db:
                db.execute('''INSERT INTO sonarr_library_series
                    (service_key,tvdb_id,series_path,directory_identity,initial_name,initial_identity)
                    VALUES(?,?,?,?,?,?)''', (service, context['tvdb'], str(self._remote_path(path)),
                    context['directory_identity'], path.name, self._directory_identity(path)))
            receipt = self._receipt(service, context['tvdb'])
        path = contained_directory(self.library.root, self.library.root / receipt['initial_name'])
        if (path.parent != self.library.root or not path.name.startswith('.anime115-sonarr-')
            or self._directory_identity(path) != receipt['initial_identity'] or any(path.iterdir())):
            raise AppError('SONARR_PATH_CONFLICT', 'Sonarr 初始化目录身份已变化', 409)
        remote = self._remote_path(path)
        if sonarr_path(receipt['series_path']) != remote:
            raise AppError('SONARR_PATH_CONFLICT', 'Sonarr 初始化目录的容器挂载已变化', 409)
        self._visible_directory(remote, empty=True)
        return remote

    def _claim_series(self, service, tvdb, series):
        added = series.get('added')
        if not isinstance(added, str) or not added:
            raise ProviderError('SONARR_INVALID', 'Sonarr 系列登记缺少稳定标识')
        with self.store.transaction() as db:
            db.execute('UPDATE sonarr_library_series SET series_id=?,added=? WHERE service_key=? AND tvdb_id=?',
                       (self._id(series), added, service, tvdb))

    def _create_series(self, context, service, receipt):
        if receipt and receipt['series_id']:
            raise AppError('SONARR_SERIES_CONFLICT', '原受管 Sonarr 作品不存在，请核对服务状态', 409)
        path = self._initial_directory(context, service, receipt)
        tvdb = context['tvdb']
        lookup = self._rows(self.sonarr.managed_call('GET', '/series/lookup', query={'term': f'tvdb:{tvdb}'}))
        exact = [row for row in lookup if row.get('tvdbId') == tvdb]
        if len(exact) != 1 or not isinstance(exact[0].get('title'), str) or not exact[0]['title'].strip():
            raise AppError('SONARR_WORK_NOT_FOUND', 'Sonarr 未找到明确的 TVDB 作品', 409)
        profiles = self._rows(self.sonarr.managed_call('GET', '/qualityprofile'))
        profile = next((row for row in profiles if row.get('name') == 'Any'), None)
        if not profile and len(profiles) == 1:
            profile = profiles[0]
        if not profile:
            raise AppError('SONARR_PROFILE_REQUIRED', 'Sonarr 缺少可自动选用的质量配置', 409)
        seasons = self._rows(exact[0].get('seasons') or [])
        series = {'tvdbId': tvdb, 'title': exact[0]['title'], 'path': str(path),
                  'qualityProfileId': self._id(profile), 'monitored': False, 'monitorNewItems': 'none',
                  'seasonFolder': True, 'seriesType': 'anime',
                  'seasons': [{**season, 'monitored': False} for season in seasons],
                  'addOptions': {'monitor': 'none', 'searchForMissingEpisodes': False,
                                 'searchForCutoffUnmetEpisodes': False}}
        created = self.sonarr.managed_call('POST', '/series', series)
        if (not isinstance(created, dict) or created.get('tvdbId') != tvdb
            or sonarr_path(created.get('path')) != path or not unmonitored_series(created)):
            raise ProviderError('SONARR_INVALID', 'Sonarr 作品登记结果无效')
        self._claim_series(service, tvdb, created)

    def _busy(self, series_id):
        commands = self._rows(self.sonarr.managed_call('GET', '/command'))
        for command in commands:
            if command.get('status') not in _ACTIVE_COMMANDS:
                continue
            body = command.get('body')
            if not isinstance(body, dict):
                raise ProviderError('SONARR_INVALID', 'Sonarr 命令内容无效')
            name = command.get('name')
            if name in {'RefreshSeries', 'RescanSeries'}:
                ids = body.get('seriesIds') or ([body['seriesId']] if body.get('seriesId') else [])
                if not ids or series_id in ids:
                    return True
            if name == 'ManualImport' and any(isinstance(file, dict) and file.get('seriesId') == series_id
                                               for file in body.get('files') or []):
                return True
        return False

    def _move_registration(self, series, context, service, receipt):
        expected = sonarr_path(context['remote_series_path'])
        current = sonarr_path(series.get('path'))
        if (not receipt or receipt['series_id'] != self._id(series) or receipt['added'] != series.get('added')
            or sonarr_path(receipt['series_path']) != current
            or receipt['directory_identity'] != context['directory_identity']):
            raise AppError('SONARR_PATH_CONFLICT', 'Sonarr 已有作品使用其他目录', 409)
        self._visible_directory(expected)
        self._visible_files(context['files'])
        body = {**series, 'path': str(expected)}
        body.pop('rootFolderPath', None)
        result = self.sonarr.managed_call('PUT', '/series/' + str(series['id']), body, query={'moveFiles': 'false'})
        if (self._id(result) != series['id'] or result.get('tvdbId') != context['tvdb']
            or sonarr_path(result.get('path')) != expected or not unmonitored_series(result)):
            raise ProviderError('SONARR_INVALID', 'Sonarr 系列路径更新结果无效')
        return result

    def _series(self, context, service):
        tvdb = context['tvdb']
        expected = sonarr_path(context['remote_series_path'])
        self._visible_directory(expected)
        series_list = self._rows(self.sonarr.managed_call('GET', '/series'))
        exact = [row for row in series_list if row.get('tvdbId') == tvdb]
        if len(exact) > 1 or any(sonarr_path(row.get('path')) == expected for row in series_list if row.get('tvdbId') != tvdb):
            raise AppError('SONARR_SERIES_CONFLICT', 'Sonarr 作品或目录已存在冲突', 409)
        receipt = self._receipt(service, tvdb)
        if not exact:
            self._create_series(context, service, receipt)
            return None
        series = exact[0]
        series_id = self._id(series)
        current = sonarr_path(series.get('path'))
        if current is None or not unmonitored_series(series):
            raise AppError('SONARR_SERIES_POLICY', 'Sonarr 已有作品的目录或监控设置不符合受管要求', 409)
        if receipt and not receipt['series_id'] and current == sonarr_path(receipt['series_path']):
            self._initial_directory(context, service, receipt)
            self._claim_series(service, tvdb, series)
            receipt = self._receipt(service, tvdb)
        if current != expected and (not receipt or receipt['series_id'] != series_id
                                    or receipt['added'] != series.get('added')):
            raise AppError('SONARR_PATH_CONFLICT', 'Sonarr 已有作品使用其他目录', 409)
        episodes = self._rows(self.sonarr.managed_call('GET', '/episode', query={'seriesId': series_id}))
        if not episodes or self._busy(series_id):
            return None
        if current != expected:
            series = self._move_registration(series, context, service, receipt)
        if (receipt and receipt['series_id'] == series_id and receipt['added'] == series.get('added')
            and receipt['directory_identity'] == context['directory_identity'] and receipt['series_path'] != str(expected)):
            with self.store.transaction() as db:
                db.execute('UPDATE sonarr_library_series SET series_path=? WHERE service_key=? AND tvdb_id=?',
                           (str(expected), service, tvdb))
            initial = contained_directory(self.library.root, self.library.root / receipt['initial_name'])
            if initial.is_dir() and self._directory_identity(initial) == receipt['initial_identity']:
                with contextlib.suppress(OSError):
                    initial.rmdir()
        return series_id, episodes

    def _import_plan(self, context, series_id, episodes):
        rows = self._rows(self.sonarr.managed_call('GET', '/episodefile', query={'seriesId': series_id}))
        paths = {sonarr_path(row.get('path')): row for row in rows if row.get('seriesId') == series_id}
        pending, used = [], set()
        for file in context['files']:
            matches = [match_tvdb_episode(episodes, series_id, pair[0], date, context['tvdb_season'])
                       for pair, date in zip(file['episodes'], file['dates'], strict=True)]
            if any(row is None for row in matches):
                raise AppError('SONARR_EPISODE_MISMATCH', 'Sonarr 季集缺少唯一匹配的 TVDB 剧集', 409)
            ids = {self._id(row) for row in matches}
            if len(ids) != len(matches) or ids & used:
                raise AppError('SONARR_EPISODE_MISMATCH', '多个文件或集号指向同一 TVDB 剧集', 409)
            used.update(ids)
            remote = paths.get(sonarr_path(file['remote_path']))
            if remote:
                episode_file = self._id(remote)
                linked = {self._id(row) for row in episodes if row.get('seriesId') == series_id
                          and row.get('episodeFileId') == episode_file}
                if remote.get('size') != file['size'] or linked != ids:
                    raise AppError('SONARR_FILE_CONFLICT', 'Sonarr 现有文件或季集记录与核验结果冲突', 409)
            elif any(row.get('episodeFileId') or row.get('hasFile') for row in matches):
                raise AppError('SONARR_FILE_CONFLICT', 'TVDB 剧集已关联 Sonarr 中的其他文件', 409)
            else:
                pending.append((file, sorted(ids)))
        return pending

    @staticmethod
    def _compatible_snapshot(previous, current):
        if previous.get('tvdb') != current['tvdb'] or not previous.get('files'):
            return False
        def records(snapshot):
            base = Path(snapshot['series_path'])
            return {Path(item['path']).relative_to(base): (item['identity'], item['size'], item['episodes'])
                    for item in snapshot['files']}
        try:
            now = records(current)
            return all(now.get(path) == identity for path, identity in records(previous).items())
        except (KeyError, ValueError):
            return False

    def _update(self, task_id, **values):
        values['updated_at'] = time.time()
        with self.store.transaction() as db:
            db.execute('UPDATE sonarr_library_jobs SET ' + ','.join(name + '=?' for name in values) + ' WHERE task_id=?',
                       (*values.values(), task_id))

    def _process(self, row, service):
        context = self._context(row)
        task = row['id']
        snapshot = context
        if row['sonarr_state'] is None:
            with self.store.transaction() as db:
                db.execute('''INSERT INTO sonarr_library_jobs(task_id,state,fingerprint,updated_at,snapshot,service_key)
                    VALUES(?,'PENDING',?,?,?,?)''', (task, context['fingerprint'], time.time(), json.dumps(snapshot), service))
        elif row['fingerprint'] != context['fingerprint'] or row['service_key'] != service:
            previous=json.loads(row['snapshot'] or '{}')
            if previous and (row['service_key']!=service or not self._compatible_snapshot(previous, context)):
                raise AppError('SONARR_FILE_CHANGED', '媒体记录在 Sonarr 登记期间发生变化', 409)
            active=bool(previous and row['sonarr_state'] in {'SUBMITTING','IMPORTING'})
            command_id=row['command_id'] if active else None
            state=row['sonarr_state'] if active else 'PENDING'
            preserved={**snapshot,'pending_import':previous.get('pending_import')} if active else snapshot
            row['snapshot']=json.dumps(preserved);row['command_id']=command_id;row['sonarr_state']=state
            self._update(task,state=state,fingerprint=context['fingerprint'],snapshot=row['snapshot'],
                         service_key=service,command_id=command_id)
        self.sonarr.enforce_scan_policy()
        series = self._series(context, service)
        if series is None:
            self._update(task, due_at=time.time() + 5)
            return
        series_id, episodes = series
        pending = self._import_plan(context, series_id, episodes)
        if not pending:
            self._update(task, series_id=series_id, state='DONE', command_id=None, error_code='')
            emit(self.store,'sonarr_ready',row['transfer_id'])
            return
        if row['sonarr_state']=='SUBMITTING' and not row['command_id']:
            receipt=json.loads(row['snapshot'] or '{}').get('pending_import')
            commands=self._rows(self.sonarr.managed_call('GET','/command'))
            matches=[command for command in commands if command.get('name')=='ManualImport'
                     and self._import_receipt((command.get('body') or {}).get('files'))==receipt]
            if not receipt or len(matches)!=1:
                raise AppError('SONARR_IMPORT_UNCERTAIN','Sonarr 导入结果待确认，请核对已有命令',409)
            row['command_id']=self._id(matches[0]);row['series_id']=series_id
            self._update(task,state='IMPORTING',series_id=series_id,command_id=row['command_id'])
        if row['command_id'] and row['series_id'] == series_id:
            command = self.sonarr.managed_call('GET', '/command/' + str(row['command_id']))
            if command.get('status') in _ACTIVE_COMMANDS:
                self._update(task, due_at=time.time() + 5)
                return
            if command.get('status') == 'completed' and not self._submitted_files_verified(command, pending):
                raise AppError('SONARR_IMPORT_UNMATCHED', 'Sonarr 未确认已提交的文件登记', 409)
            if command.get('status') not in {'completed','failed','aborted'}:
                raise AppError('SONARR_IMPORT_UNCERTAIN','Sonarr 导入命令状态待确认',409)
        batch = pending[:50]
        self._visible_files([item for item, _ in batch])
        files = [{'path': item['remote_path'], 'seriesId': series_id, 'episodeIds': ids,
                  'quality': {'quality': {'id': 0, 'name': 'Unknown'}, 'revision': {'version': 1, 'real': 0}},
                  'languages': [{'id': 0, 'name': 'Unknown'}]} for item, ids in batch]
        self._update(task,state='SUBMITTING',series_id=series_id,command_id=None,
                     snapshot=json.dumps({**snapshot,'pending_import':self._import_receipt(files)}))
        command = self.sonarr.managed_call('POST', '/command', {'name': 'ManualImport', 'importMode': 'copy', 'files': files},
                                          series_path=context['remote_series_path'])
        self._update(task, state='IMPORTING', series_id=series_id, command_id=self._id(command),
                     due_at=time.time() + 5, error_code='')

    @staticmethod
    def _import_receipt(files):
        if not isinstance(files,list):return None
        if any(not isinstance(row,dict) or not isinstance(row.get('path'),str) or type(row.get('seriesId')) is not int
               or not isinstance(row.get('episodeIds'),list) or any(type(ident) is not int for ident in row['episodeIds']) for row in files):return None
        return sorted([row['path'],row['seriesId'],sorted(row['episodeIds'])] for row in files)

    @staticmethod
    def _submitted_files_verified(command, pending):
        submitted = {sonarr_path(file.get('path')) for file in (command.get('body') or {}).get('files', []) if isinstance(file, dict)}
        return bool(submitted and None not in submitted and submitted.isdisjoint(sonarr_path(file['remote_path']) for file, _ in pending))

    def tick(self):
        if not self.sonarr.config().get('managed') or self.store.setting('update_maintenance') == '1':
            return
        if not self.lock.acquire(blocking=False):
            return
        if not self.sonarr.lock.acquire(blocking=False):
            self.lock.release()
            return
        try:
            config = self.sonarr.config()
            if not config.get('managed'):
                return
            service = hashlib.sha256((str(config.get('url') or '') + '/' +
                                      str(config.get('api_version') or 'v3')).encode()).hexdigest()
            candidates = self.store.all('''SELECT t.*,x.work_id,x.state AS cloud_state,j.state AS sonarr_state,
                j.fingerprint,j.series_id,j.command_id,j.attempts,j.snapshot,j.service_key
                FROM library_tasks t JOIN transfers x ON x.id=t.transfer_id
                LEFT JOIN sonarr_library_jobs j ON j.task_id=t.id WHERE t.status='COMPLETE' AND x.work_id<>''
                AND (j.task_id IS NULL OR (j.state<>'DONE' AND j.due_at<=?) OR t.updated_at>j.updated_at
                    OR j.service_key<>? OR (j.state='DONE' AND COALESCE(json_extract(j.snapshot,'$.task_path'),'')<>t.root_path))
                ORDER BY t.updated_at LIMIT 2''', (time.time(), service))
            for row in candidates:
                connection = getattr(self.library.workflow, 'connection_lock', None)
                try:
                    with connection if connection is not None else contextlib.nullcontext():
                        if self.store.setting('update_maintenance') == '1':
                            return
                        current = self.store.one('SELECT status,root_path,updated_at FROM library_tasks WHERE id=?', (row['id'],))
                        if current and current['status'] == 'COMPLETE' and current['root_path'] == row['root_path'] and current['updated_at'] == row['updated_at']:
                            self._process(row, service)
                except (AppError, OSError) as error:
                    attempts = int(row['attempts'] or 0) + 1
                    code = getattr(error, 'code', 'SONARR_FILE_CHANGED')
                    with self.store.transaction() as db:
                        db.execute('''INSERT OR IGNORE INTO sonarr_library_jobs(task_id,state,fingerprint,updated_at,service_key)
                            VALUES(?,'PENDING','',?,?)''', (row['id'], time.time(), service))
                    self._update(row['id'], attempts=attempts,
                                 due_at=time.time() + min(3600, 30 * 2 ** min(attempts, 7)), error_code=code)
                    emit(self.store,'sonarr_import_failed',row['transfer_id'])
                    self.store.log('warning', 'library', 'TASK_ERROR', row['transfer_id'], code=code)
        finally:
            self.sonarr.lock.release()
            self.lock.release()
