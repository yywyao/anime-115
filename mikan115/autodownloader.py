"""Seanime-style rules and profiles backed by the existing following worker."""
import hashlib
import json
import re
import secrets
import time
import unicodedata
from functools import lru_cache

from . import naming_templates, releases
from .errors import AppError
from .inventory import work_scope


PROVIDERS = ('mikan', 'garden')


def observed_providers(item):
    names = {s.get('provider') for s in item.get('sources') or [item]}
    return names.union(item.get('observed_providers', ())).intersection(PROVIDERS)


DEFAULTS = {'enabled': False, 'interval': 15, 'mode': 'review', 'providers': list(PROVIDERS), 'strict_season': False}
RULE_KEYS = {'name', 'enabled', 'work_ids', 'profile_id', 'mode', 'priority', 'include_existing',
             'episode_mode', 'episodes', 'comparison_title', 'naming_template', 'vps_subdirectory',
             'cloud_directory_id', 'vps_root_id', 'revision'}
FILTER_KEYS = {'rules', 'providers', 'min_size', 'max_size', 'min_seeders', 'conditions',
               'minimum_score', 'skip_delay_score'}
RULE_LIMIT = 250
PROFILE_LIMIT = 50


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def shape(value, keys):
    if not isinstance(value, dict) or set(value) - keys:
        raise AppError('INVALID_AUTO_DOWNLOADER', '自动下载参数无效')
    return value


def bounded(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise AppError('INVALID_AUTO_DOWNLOADER', '数值超出允许范围')
    return value


def boolean(value):
    if type(value) is not bool:
        raise AppError('INVALID_AUTO_DOWNLOADER', '开关无效')
    return value


def label(value, limit=100, *, required=False):
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise AppError('INVALID_AUTO_DOWNLOADER', '文字格式无效')
    value = value.strip()
    if required and not value:
        raise AppError('INVALID_AUTO_DOWNLOADER', '请填写名称或关键词')
    return value


def providers(value, *, empty=False):
    if (not isinstance(value, list) or len(value) > len(PROVIDERS) or (not value and not empty)
            or any(not isinstance(item, str) or item not in PROVIDERS for item in value)):
        raise AppError('INVALID_AUTO_DOWNLOADER_SOURCE', '请选择蜜柑计划或 Anime Garden')
    return list(dict.fromkeys(value))


def size_bytes(value):
    if value in ('', None):
        return None
    if not isinstance(value, str) or len(value) > 30:
        raise AppError('INVALID_AUTO_DOWNLOADER_SIZE', '大小格式无效，例如 500 MB 或 2 GiB')
    found = re.fullmatch(r'(\d{1,7}(?:\.\d{1,3})?)\s*(B|[KMGT]I?B)', value.strip(), re.I)
    if not found:
        raise AppError('INVALID_AUTO_DOWNLOADER_SIZE', '大小格式无效，例如 500 MB 或 2 GiB')
    unit = found[2].upper()
    exponent = 'BKMGT'.index(unit[0])
    return min(10**15, int(float(found[1]) * (1024 if 'I' in unit else 1000) ** exponent))


@lru_cache(maxsize=512)
def regex_pattern(term):
    # Keep title conditions linear on untrusted feed text. A single repeat is
    # sufficient for common format/codec patterns. Groups and references are excluded.
    if not re.fullmatch(r'(?:(?:\\[dDsSwWbB])|(?:\[[A-Za-z0-9 ._+^\-]+\])|[^\\[\](){}|])*', term):
        raise AppError('INVALID_AUTO_DOWNLOADER_REGEX', '正则支持字符集、锚点与单个量词')
    without_sets = re.sub(r'\[[^\]]*\]', '', term)
    if sum(without_sets.count(token) for token in ('*', '+', '?')) > 1:
        raise AppError('INVALID_AUTO_DOWNLOADER_REGEX', '正则支持字符集、锚点与单个量词')
    try:
        return re.compile(term, re.I)
    except re.error:
        raise AppError('INVALID_AUTO_DOWNLOADER_REGEX', '正则格式无效') from None


def filters(data):
    result = {}
    if 'rules' in data:
        supplied = shape(data['rules'], set(releases.DEFAULT_RULES) - {'season'})
        normalized = releases.rules(supplied)
        result['rules'] = {key: normalized[key] for key in supplied}
    if 'providers' in data:
        result['providers'] = providers(data['providers'], empty=True)
    for key in ('min_size', 'max_size'):
        if key in data:
            size_bytes(data[key])
            result[key] = data[key] or ''
    for key in ('min_seeders', 'minimum_score', 'skip_delay_score'):
        if key in data:
            result[key] = bounded(data[key], 0, 100000)
    if 'conditions' in data:
        if not isinstance(data['conditions'], list) or len(data['conditions']) > 20:
            raise AppError('INVALID_AUTO_DOWNLOADER', '格式条件最多为 20 条')
        conditions = []
        for row in data['conditions']:
            shape(row, {'term', 'action', 'regex', 'score'})
            term = label(row.get('term', ''), 100, required=True)
            action = row.get('action', 'score')
            if action not in ('score', 'block', 'require'):
                raise AppError('INVALID_AUTO_DOWNLOADER', '格式条件无效')
            regex = boolean(row.get('regex', False))
            if regex:
                regex_pattern(term)
            conditions.append({'term': term, 'action': action, 'regex': regex,
                               'score': bounded(row.get('score', 0), -1000, 1000)})
        result['conditions'] = conditions
    return result


def condition_match(title, row):
    if row['regex']:
        return regex_pattern(row['term']).search(title) is not None
    return unicodedata.normalize('NFKC', row['term']).casefold() in title.casefold()


def combined_score(item, rule, config):
    title = unicodedata.normalize('NFKC', item['title'])
    return releases.quality_score(item['release'], rule['quality_weights']) + sum(
        row['score'] for row in config['conditions'] if row['action'] == 'score' and condition_match(title, row))


def extra_reason(item, rule, config):
    if not config:
        return ''
    if item.get('provider') not in config['providers']:
        return '资源来源已停用'
    release = item['release']
    if config.get('strict_season') and rule['season'] is not None and release['season'] is None:
        return '资源未标注季号'
    if config['episode_mode'] == 'selected':
        episodes = releases.normalized_episodes(release, rule)
        if not episodes or not set(episodes) <= set(config['episodes']):
            return '不在所选集数内'
    title = unicodedata.normalize('NFKC', item['title'])
    if config.get('comparison_title') and not condition_match(title, {'term': config['comparison_title'], 'regex': False}):
        return '标题不包含指定词'
    size = item.get('size')
    lower, upper = config['size_bounds']
    if (lower is not None or upper is not None) and size is None:
        return '资源未标注大小'
    if (lower is not None and size < lower) or (upper is not None and size > upper):
        return '资源大小超出范围'
    if config.get('min_seeders') and (item.get('seeders') is None or item['seeders'] < config['min_seeders']):
        return '做种数不足或未标注'
    for row in config['conditions']:
        if row['action'] == 'require' and not condition_match(title, row):
            return '缺少必需格式'
        if row['action'] == 'block' and condition_match(title, row):
            return '命中排除格式'
    if config.get('minimum_score') and combined_score(item, rule, config) < config['minimum_score']:
        return '格式分数不足'
    return ''


def candidate_priority(item, rule, config):
    standard = releases.priority(item, rule)
    if not config:
        return standard
    source = item.get('provider')
    order = config['providers']
    return (*standard[:6], -combined_score(item, rule, config),
            order.index(source) if source in order else len(order), *standard[6:])


def release_wait(item, rule, config):
    if config and config.get('skip_delay_score') and combined_score(item, rule, config) >= config['skip_delay_score']:
        return 0
    return rule['wait_minutes'] * 60


class AutomaticDownloader:
    def __init__(self, following):
        self.following = following
        self.store, self.catalog = following.store, following.catalog
        with self.store.transaction() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS auto_downloader_rules (
                subscription_id TEXT PRIMARY KEY REFERENCES subscriptions(id), input TEXT NOT NULL,
                options TEXT NOT NULL, priority INTEGER NOT NULL DEFAULT 0)''')
            db.execute('''CREATE TABLE IF NOT EXISTS auto_downloader_profiles (
                id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), name TEXT NOT NULL,
                is_global INTEGER NOT NULL, filters TEXT NOT NULL)''')
            db.execute('''CREATE INDEX IF NOT EXISTS auto_downloader_profiles_owner
                ON auto_downloader_profiles(user_id, id)''')
            db.execute('''CREATE TABLE IF NOT EXISTS auto_downloader_seen_sources (
                subscription_id TEXT NOT NULL REFERENCES subscriptions(id), source_key TEXT NOT NULL,
                PRIMARY KEY(subscription_id,source_key))''')
            db.execute('''CREATE TABLE IF NOT EXISTS auto_downloader_checks (
                id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
                subscription_id TEXT NOT NULL REFERENCES subscriptions(id),
                checked_at REAL NOT NULL, found INTEGER NOT NULL, error TEXT NOT NULL)''')
            db.execute('CREATE INDEX IF NOT EXISTS auto_downloader_check_owner ON auto_downloader_checks(user_id,id)')

    @staticmethod
    def settings_key(owner):
        return 'auto_downloader:' + str(owner)

    def settings(self, owner, db=None):
        key = self.settings_key(owner)
        if db is not None:
            row = db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
            raw = row['value'] if row else '{}'
        else:
            raw = self.store.setting(key, '{}')
        return {**DEFAULTS, **json.loads(raw)}

    def profiles(self, owner, db=None):
        query = 'SELECT * FROM auto_downloader_profiles WHERE user_id=? ORDER BY rowid'
        rows = db.execute(query, (owner,)).fetchall() if db is not None else self.store.all(query, (owner,))
        return [{'id': row['id'], 'name': row['name'], 'global': bool(row['is_global']), **json.loads(row['filters'])} for row in rows]

    @staticmethod
    def row_sql():
        return '''SELECT s.*,a.input AS auto_input,a.options AS auto_options FROM subscriptions s
                  JOIN auto_downloader_rules a ON a.subscription_id=s.id'''

    def row(self, owner, rule_id):
        row = self.store.one(self.row_sql() + ' WHERE s.user_id=? AND s.id=? AND s.removed=0', (owner, rule_id))
        if not row:
            raise AppError('AUTO_DOWNLOADER_RULE_NOT_FOUND', '下载规则不存在', 404)
        return row

    def options_for(self, sub):
        if sub.get('source_kind') != 'automatic':
            return None
        row = self.store.one('SELECT options FROM auto_downloader_rules WHERE subscription_id=?', (sub['id'],))
        if row:
            return json.loads(row['options'])
        return None

    def active(self, sub):
        return sub.get('source_kind') != 'automatic' or self.settings(sub['user_id'])['enabled']

    def rule_input(self, data):
        shape(data, RULE_KEYS | FILTER_KEYS)
        ids = data.get('work_ids')
        if not isinstance(ids, list) or not 1 <= len(ids) <= 20:
            raise AppError('INVALID_AUTO_DOWNLOADER_WORK', '请选择 1–20 部动漫')
        ids = list(dict.fromkeys(label(ident, 150, required=True) for ident in ids))
        mode = data.get('mode', 'default')
        episode_mode = data.get('episode_mode', 'recent')
        if mode not in ('default', 'auto', 'review') or episode_mode not in ('recent', 'selected'):
            raise AppError('INVALID_AUTO_DOWNLOADER', '下载方式或集数范围无效')
        episodes = data.get('episodes', [])
        if not isinstance(episodes, list) or len(episodes) > 500 or (episode_mode == 'selected' and not episodes):
            raise AppError('INVALID_AUTO_DOWNLOADER', '请填写指定集数')
        result = {**filters(data), 'name': label(data.get('name', '')), 'work_ids': ids, 'mode': mode,
                  'profile_id': label(data.get('profile_id', '')), 'episode_mode': episode_mode,
                  'enabled': boolean(data.get('enabled', True)), 'priority': bounded(data.get('priority', 0), -100, 100),
                  'include_existing': boolean(data.get('include_existing', False)),
                  'episodes': sorted({bounded(n, 1, 9999) for n in episodes}),
                  'comparison_title': label(data.get('comparison_title', ''), 150)}
        if data.get('naming_template'):
            result['naming_template'] = naming_templates.validate(data['naming_template'])
        if subdirectory := naming_templates.vps_subdirectory(data.get('vps_subdirectory', '')):
            result['vps_subdirectory'] = subdirectory
        for key, pattern, rows in (('cloud_directory_id',r'[1-9][0-9]{0,23}','cloud'),
                                   ('vps_root_id',r'[a-f0-9]{32}','vps')):
            value=data.get(key,'')
            if value=='':continue
            if not isinstance(value,str) or not re.fullmatch(pattern,value) or not any(row['id']==value for row in self.targets()[rows]):
                raise AppError('AUTO_DOWNLOADER_TARGET_REQUIRED','请选择管理员批准的媒体库目录',409)
            result[key]=value
        return result

    def targets(self):
        tables={row['name'] for row in self.store.all("SELECT name FROM sqlite_master WHERE name IN ('cloud_media_roots','library_roots')")}
        binding=self.store.binding(False)
        cloud=self.store.all('SELECT id,name FROM cloud_media_roots WHERE root_cid=? ORDER BY name',(binding['root_cid'],)) if binding and 'cloud_media_roots' in tables else []
        vps=self.store.all("SELECT id,coalesce(nullif(path,''),'/') AS name FROM library_roots ORDER BY path") if 'library_roots' in tables else []
        return {'cloud':cloud,'vps':vps}

    def effective(self, spec, work, settings, profiles):
        selected = next((p for p in profiles if p['id'] == spec['profile_id']), None)
        if spec['profile_id'] and selected is None:
            raise AppError('AUTO_DOWNLOADER_PROFILE_NOT_FOUND', '所选配置方案不存在', 404)
        layers = [p for p in profiles if p['global'] and p != selected] + ([selected] if selected else []) + [spec]
        merged = {'providers': settings['providers'], 'conditions': [], 'rules': {'storage_target': 'cloud'}}
        delays = []
        for layer in layers:
            layer_rule = layer.get('rules', {})
            merged['rules'].update(layer_rule)
            if layer.get('providers'):
                merged['providers'] = layer['providers']
            merged['conditions'].extend(layer.get('conditions', []))
            delays.append(layer_rule.get('wait_minutes', 0))
            for key in ('min_size', 'max_size', 'min_seeders', 'minimum_score', 'skip_delay_score'):
                if key in layer:
                    merged[key] = layer[key]
        bounds = [size_bytes(merged.get(key)) for key in ('min_size', 'max_size')]
        if all(value is not None for value in bounds) and bounds[0] > bounds[1]:
            raise AppError('INVALID_AUTO_DOWNLOADER_SIZE', '最小大小不能超过最大大小')
        scope = self.catalog.tmdb_scope(work)
        identity = work_scope(self.catalog, work)
        if not identity:
            raise AppError('INVALID_AUTO_DOWNLOADER_WORK', '作品来源尚未确认', 409)
        rule = releases.rules({**merged.pop('rules'), 'season': scope[2] if scope and scope[0] == 'tv' else None,
                               'wait_minutes': max(delays)})
        if releases.storage_target(rule) not in ('cloud', 'vps'):
            raise AppError('INVALID_DESTINATION', '请选择 115 或 115 后下载到 VPS')
        sources = []
        for provider in merged['providers']:
            try:
                sources.append(self.following.feeds.search(work, provider))
            except AppError as error:
                if error.code not in ('MIKAN_SOURCE_REQUIRED', 'BANGUMI_SOURCE_REQUIRED'):
                    raise
        if not sources:
            raise AppError('INVALID_AUTO_DOWNLOADER_SOURCE', '所选来源尚未关联此作品', 409)
        options = {**merged, 'providers': [source.provider for source in sources],
                   'strict_season': settings['strict_season'], 'size_bounds': bounds,
                   'mode': settings['mode'] if spec['mode'] == 'default' else spec['mode'],
                   **{k: spec[k] for k in ('episode_mode', 'episodes', 'comparison_title', 'include_existing')}}
        if spec.get('naming_template'):
            options['naming_template'] = spec['naming_template']
        if releases.storage_target(rule) == 'vps' and spec.get('vps_subdirectory'):
            options['vps_subdirectory'] = spec['vps_subdirectory']
        if spec.get('cloud_directory_id'):options['cloud_directory_id']=spec['cloud_directory_id']
        if releases.storage_target(rule)=='vps' and spec.get('vps_root_id'):options['vps_root_id']=spec['vps_root_id']
        return rule, options, sources

    def prepared(self, owner, current, spec):
        settings, profiles = self.settings(owner), self.profiles(owner)
        result, scopes = [], set()
        for ident in spec['work_ids']:
            work = self.catalog.work(ident)
            canonical = str(work.get('canonical_id') or work.get('id') or ident)
            scope = work_scope(self.catalog, work)
            if scope in scopes:
                continue
            scopes.add(scope)
            if current and scope != current['scope_key']:
                raise AppError('AUTO_DOWNLOADER_WORK_CHANGED', '更换动漫请新建规则', 409)
            rule, options, sources = self.effective(spec, work, settings, profiles)
            title = work.get('homeTitle') or work.get('title') or work.get('series_title') or canonical
            result.append({'id': current['id'] if current else secrets.token_hex(16), 'user_id': owner,
                           'work_id': canonical, 'title': title[:300], 'scope_key': scope,
                           'bangumi_id': str(work.get('mikan_id') or work.get('bangumiId') or ''),
                           'source_kind': 'automatic', 'rules_json': encode(rule),
                           '_auto_sources': sources, '_auto_options': options,
                           'auto_input': encode({**spec, 'work_ids': [canonical]})})
        return result

    def preview(self, user, data, rule_id=''):
        current = self.row(user['id'], rule_id) if rule_id else None
        spec = self.rule_input(data)
        if current and len(spec['work_ids']) != 1:
            raise AppError('INVALID_AUTO_DOWNLOADER_WORK', '请选择一部动漫')
        plans = self.prepared(user['id'], current, spec)
        contents = []
        for plan in plans:
            preview = self.following.preview_rows(user, plan, json.loads(plan['rules_json']), rule_id or None)
            contents.append({'title': plan['title'], 'work_id': plan['work_id'],
                             'providers': [source.provider for source in plan['_auto_sources']], 'items': preview['items'],
                             'source_errors': plan.get('_source_errors', [])})
        token = secrets.token_hex(16)
        signature = self.signature(plans)
        self.store.cache_set('auto-downloader:preview:' + token,
                             {'owner': user['id'], 'id': rule_id, 'revision': current['revision'] if current else 0,
                              'input': spec, 'signature': signature}, 600)
        return {'token': token, 'series': contents}

    @staticmethod
    def signature(plans):
        return hashlib.sha256(encode([(plan['scope_key'], plan['rules_json'], plan['_auto_options'],
                                      [source.key for source in plan['_auto_sources']]) for plan in plans]).encode()).hexdigest()

    def persist_sources(self, db, sid, sources, now):
        keys = (sid, *(source.key for source in sources))
        where = ' WHERE subscription_id=? AND source_key NOT IN (' + ','.join('?' for _ in sources) + ')'
        db.execute('DELETE FROM subscription_sources' + where, keys)
        db.execute('DELETE FROM auto_downloader_seen_sources' + where, keys)
        for source in sources:
            db.execute('INSERT OR IGNORE INTO subscription_sources VALUES(?,?,?,?,?)',
                       (sid, source.key, source.provider, self.store.encrypt(source.url), now))

    def write_rule(self, db, current, prepared, spec, *, reset=True):
        sid, now = prepared['id'], time.time()
        options = encode(prepared['_auto_options'])
        lifecycle = 'following' if spec['enabled'] else 'paused'
        if current:
            before = releases.storage_target(json.loads(current['rules_json']))
            after = releases.storage_target(json.loads(prepared['rules_json']))
            db.execute('''UPDATE subscriptions SET title=?,enabled=?,lifecycle=?,revision=revision+1,
                          rules_json=?,last_polled=0,last_error=NULL WHERE id=?''',
                       (prepared['title'], int(spec['enabled']), lifecycle, prepared['rules_json'], sid))
            db.execute('UPDATE auto_downloader_rules SET input=?,options=?,priority=? WHERE subscription_id=?',
                       (prepared['auto_input'], options, spec['priority'], sid))
            self.following.revise_delivery(db, sid, current['revision'], before == after)
            if reset:
                db.execute('''UPDATE subscription_releases SET status='WAITING',reason='' WHERE subscription_id=?
                              AND status IN ('FILTERED','DUPLICATE','REVIEW','APPROVED','APPROVED_ERROR','ERROR')''', (sid,))
                if spec['include_existing'] and not json.loads(current['auto_input'])['include_existing']:
                    db.execute("UPDATE subscription_releases SET status='WAITING',reason='' WHERE subscription_id=? AND status='BASELINE'", (sid,))
        else:
            db.execute('''INSERT INTO subscriptions (id,user_id,work_id,bangumi_id,subgroup_id,title,enabled,
                          initialized,rules_json,source_kind,scope_key,lifecycle,accept_after)
                          VALUES (?,?,?,?,?,?,?,1,?,'automatic',?,?,?)''',
                       (sid, prepared['user_id'], prepared['work_id'], prepared['bangumi_id'], 'auto:' + sid,
                        prepared['title'], int(spec['enabled']), prepared['rules_json'], prepared['scope_key'], lifecycle,
                        0 if spec['include_existing'] else now))
            db.execute('INSERT INTO auto_downloader_rules VALUES(?,?,?,?)', (sid, prepared['auto_input'], options, spec['priority']))
        self.persist_sources(db, sid, prepared['_auto_sources'], now)

    def save(self, user, data, token, rule_id=''):
        spec = self.rule_input(data)
        current = self.row(user['id'], rule_id) if rule_id else None
        key = 'auto-downloader:preview:' + token
        preview = self.store.cache_get(key)
        if not preview or preview['owner'] != user['id'] or preview['id'] != rule_id or preview['input'] != spec:
            raise AppError('AUTO_DOWNLOADER_PREVIEW_REQUIRED', '请先预览当前规则', 409)
        with self.following.workflow.connection_lock:
            if current:
                current = self.row(user['id'], rule_id)
            plans = self.prepared(user['id'], current, spec)
            if ((current and (len(plans) != 1 or current['revision'] != preview['revision']))
                    or self.signature(plans) != preview['signature']):
                raise AppError('AUTO_DOWNLOADER_PREVIEW_REQUIRED', '规则已变化，请重新预览', 409)
            with self.store.transaction() as db:
                if not db.execute('DELETE FROM catalog_cache WHERE key=? AND expires_at>?', (key, time.time())).rowcount:
                    raise AppError('AUTO_DOWNLOADER_PREVIEW_REQUIRED', '请先预览当前规则', 409)
                total = db.execute("SELECT count(*) FROM subscriptions WHERE user_id=? AND removed=0 AND source_kind='automatic'",
                                   (user['id'],)).fetchone()[0]
                if not current and total + len(plans) > RULE_LIMIT:
                    raise AppError('AUTO_DOWNLOADER_RULE_LIMIT', '下载规则已达上限', 409)
                for plan in plans:
                    self.write_rule(db, current, plan, spec)
        return {'ids': [plan['id'] for plan in plans]}

    def toggle(self, user, rule_id, enabled, *, remove=False):
        with self.following.workflow.connection_lock:
            current = self.row(user['id'], rule_id)
            spec = {**json.loads(current['auto_input']), 'enabled': enabled}
            with self.store.transaction() as db:
                db.execute('UPDATE subscriptions SET enabled=?,removed=?,lifecycle=?,revision=revision+1 WHERE id=?',
                           (int(enabled), int(remove), 'following' if enabled else 'archived' if remove else 'paused', rule_id))
                db.execute('UPDATE auto_downloader_rules SET input=? WHERE subscription_id=?', (encode(spec), rule_id))
                self.following.revise_delivery(db, rule_id, current['revision'], not remove)
                if remove:
                    db.execute("UPDATE subscription_releases SET status='DISMISSED',reason='规则已移除' WHERE subscription_id=? AND status IN ('WAITING','REVIEW','APPROVED','ERROR','APPROVED_ERROR')", (rule_id,))
                    db.execute('DELETE FROM subscription_claims WHERE subscription_id=? AND transfer_id IS NULL', (rule_id,))
        return {'id': rule_id, 'enabled': enabled}

    def current_rules(self, owner):
        rows = self.store.all(self.row_sql() + ' WHERE s.user_id=? AND s.removed=0', (owner,))
        return [(row, self.catalog.work(row['work_id'])) for row in rows]

    def reconfigure(self, db, rows, settings, profiles, *, deleted_profile=''):
        for row, work in rows:
            spec = json.loads(row['auto_input'])
            if spec['profile_id'] == deleted_profile and deleted_profile:
                spec['profile_id'] = ''
            rule, options, sources = self.effective(spec, work, settings, profiles)
            prepared = {**row, 'auto_input': encode(spec), '_auto_options': options, '_auto_sources': sources,
                        'rules_json': encode(rule)}
            reset = (row['auto_options'], row['rules_json']) != (encode(options), encode(rule))
            self.write_rule(db, row, prepared, spec, reset=reset)

    def configure(self, user, data):
        shape(data, DEFAULTS.keys())
        owner = user['id']
        with self.following.workflow.connection_lock:
            current = self.settings(owner)
            settings = {**current, **data}
            boolean(settings['enabled'])
            boolean(settings['strict_season'])
            bounded(settings['interval'], 15, 1440)
            if settings['mode'] not in ('auto', 'review'):
                raise AppError('INVALID_AUTO_DOWNLOADER', '下载方式无效')
            settings['providers'] = providers(settings['providers'])
            if settings == current:
                return settings
            rows = self.current_rules(owner)
            with self.store.transaction() as db:
                self.reconfigure(db, rows, settings, self.profiles(owner, db))
                db.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                           (self.settings_key(owner), encode(settings)))
        return settings

    def profile(self, user, ident, data, *, delete=False):
        owner = user['id']
        values = None
        if not delete:
            shape(data, FILTER_KEYS | {'name', 'global'})
            values = (label(data.get('name', ''), required=True), int(boolean(data.get('global', False))), encode(filters(data)))
        with self.following.workflow.connection_lock:
            rows = self.current_rules(owner)
            with self.store.transaction() as db:
                if ident and not db.execute('SELECT 1 FROM auto_downloader_profiles WHERE id=? AND user_id=?', (ident, owner)).fetchone():
                    raise AppError('AUTO_DOWNLOADER_PROFILE_NOT_FOUND', '配置方案不存在', 404)
                if delete:
                    db.execute('DELETE FROM auto_downloader_profiles WHERE id=? AND user_id=?', (ident, owner))
                elif ident:
                    db.execute('UPDATE auto_downloader_profiles SET name=?,is_global=?,filters=? WHERE id=? AND user_id=?', (*values, ident, owner))
                else:
                    count = db.execute('SELECT count(*) FROM auto_downloader_profiles WHERE user_id=?', (owner,)).fetchone()[0]
                    if count >= PROFILE_LIMIT:
                        raise AppError('AUTO_DOWNLOADER_PROFILE_LIMIT', '配置方案已达上限', 409)
                    ident = secrets.token_hex(16)
                    db.execute('INSERT INTO auto_downloader_profiles VALUES(?,?,?,?,?)', (ident, owner, *values))
                profiles = self.profiles(owner, db)
                if sum(p['global'] for p in profiles) > 8:
                    raise AppError('AUTO_DOWNLOADER_PROFILE_LIMIT', '全局配置方案最多为 8 个', 409)
                self.reconfigure(db, rows, self.settings(owner, db), profiles, deleted_profile=ident if delete else '')
        return {'id': ident}

    def due(self, now, *, limit=5):
        return self.store.all('''SELECT s.* FROM subscriptions s
            JOIN auto_downloader_rules a ON a.subscription_id=s.id
            JOIN settings g ON g.key='auto_downloader:'||s.user_id JOIN users u ON u.id=s.user_id
            WHERE s.enabled=1 AND s.removed=0 AND s.lifecycle='following' AND u.disabled=0
            AND json_extract(g.value,'$.enabled')=1
            AND s.last_polled<=?-60*json_extract(g.value,'$.interval')
            ORDER BY (s.last_polled=0) DESC,a.priority DESC,s.last_polled LIMIT ?''', (now, limit))

    @staticmethod
    def record_check(db, sub, checked_at, found, error):
        owner, sid = sub['user_id'], sub['id']
        db.execute('INSERT INTO auto_downloader_checks(user_id,subscription_id,checked_at,found,error) VALUES(?,?,?,?,?)',
                   (owner, sid, checked_at, found, (error or '')[:500]))
        db.execute('''DELETE FROM auto_downloader_checks WHERE user_id=? AND id < (
                      SELECT id FROM auto_downloader_checks WHERE user_id=? ORDER BY id DESC LIMIT 1 OFFSET 249)''', (owner, owner))

    def assert_active(self, user, sub=None):
        if not self.settings(user['id'])['enabled'] or self.following.settings()['paused']:
            raise AppError('AUTO_DOWNLOADER_PAUSED', '请先启用自动下载', 409)
        if self.store.setting('update_maintenance') == '1':
            raise AppError('UPDATE_IN_PROGRESS', '更新中，请稍后再试', 503)
        if sub and not sub['enabled']:
            raise AppError('AUTO_DOWNLOADER_RULE_PAUSED', '请先启用此规则', 409)

    def check(self, user, rule_id):
        sub = self.row(user['id'], rule_id) if rule_id else None
        self.assert_active(user, sub)
        with self.store.transaction() as db:
            count = db.execute('''UPDATE subscriptions SET last_polled=0
                WHERE source_kind='automatic' AND user_id=? AND removed=0 AND enabled=1 AND (?='' OR id=?)''',
                (user['id'], rule_id, rule_id)).rowcount
        return {'queued': count}

    def cleanup(self, user):
        ended = {'Ended', 'Finished', 'FINISHED', 'ended', 'finished', '已完结', '完结'}
        ids = []
        for row, work in self.current_rules(user['id']):
            if (work.get('series_status') or work.get('status')) in ended:
                self.toggle(user, row['id'], False, remove=True)
                ids.append(row['id'])
        return {'removed': len(ids)}

    def item_rows(self, user, *, ident='', key=''):
        return self.store.all('''SELECT r.*,s.title AS work_title,s.work_id,s.enabled,s.removed,
                   o.input AS rule_input,t.state AS transfer_state,t.error_message,t.error_code,
                   l.status AS cloud_status,l.error AS cloud_error,n.status AS naming_status,n.error AS naming_error,
                   d.submitted AS vps_submitted,v.id AS library_id,v.status AS library_status,v.error AS library_error
            FROM subscription_releases r JOIN subscriptions s ON s.id=r.subscription_id
            JOIN auto_downloader_rules o ON o.subscription_id=s.id
            LEFT JOIN transfers t ON t.id=r.transfer_id LEFT JOIN cloud_layouts l ON l.transfer_id=t.id
            LEFT JOIN transfer_naming n ON n.transfer_id=t.id
            LEFT JOIN following_downloads d ON d.transfer_id=t.id AND d.subscription_id=s.id
            LEFT JOIN library_tasks v ON v.id=(SELECT x.id FROM library_tasks x WHERE x.transfer_id=t.id
                                                AND x.owner_user_id=s.user_id ORDER BY x.updated_at DESC LIMIT 1)
            WHERE s.user_id=? AND (?='' OR r.subscription_id=?) AND (?='' OR r.item_key=?)
            ORDER BY (r.status IN ('WAITING','REVIEW','APPROVED','ERROR','APPROVED_ERROR','PENDING')) DESC,
                     r.updated_at DESC LIMIT 300''', (user['id'], ident, ident, key, key))

    @staticmethod
    def public_item(row):
        item = json.loads(row['payload'])
        state, reason, retry = row['status'], row['reason'], ''
        if state in ('ERROR', 'APPROVED_ERROR'):
            retry = 'candidate'
        if state == 'TRANSFERRED':
            if row['library_status'] == 'FAILED':
                state, reason, retry = 'FAILED', row['library_error'], 'vps'
            elif row['transfer_state'] in ('FAILED', 'AUTH_REQUIRED'):
                state, reason, retry = 'FAILED', row['error_message'], 'cloud'
            elif row['transfer_state'] == 'SUBMIT_UNKNOWN':
                state, reason = 'UNCERTAIN', row['error_message']
            elif row['transfer_state'] == 'CANCELED' or row['vps_submitted'] == 2:
                state, reason = 'CANCELED', ''
            elif row['naming_status'] == 'REVIEW':
                state, reason = 'NAMING_REVIEW', row['naming_error']
            elif row['cloud_error']:
                state, reason = 'ORGANIZING', row['cloud_error']
            elif row['library_status'] == 'COMPLETE' and row['vps_submitted'] == 1:
                state, reason = 'VPS_READY', ''
            elif row['vps_submitted'] == 1:
                state, reason = 'DOWNLOADING', ''
            elif row['cloud_status'] == 'PUBLISHED' and row['vps_submitted'] == 0:
                state, reason = 'WAITING_VPS', '' if reason == '已创建转存' else reason
            elif row['cloud_status'] == 'PUBLISHED':
                state, reason = 'CLOUD_READY', ''
            elif row['transfer_state'] == 'FILES_READY':
                state, reason = 'ORGANIZING', ''
            else:
                state, reason = 'TRANSFERRING', ''
        spec = json.loads(row['rule_input'])
        return {'id': row['item_key'], 'rule_id': row['subscription_id'], 'title': item['title'],
                'work_title': row['work_title'], 'work_id': row['work_id'], 'rule_name': spec['name'],
                'state': state, 'reason': reason or '', 'retry': retry if row['enabled'] and not row['removed'] else '',
                'transfer_id': row['transfer_id'], 'release': item['release'], 'provider': item.get('provider'),
                'providers': sorted(observed_providers(item)),
                'first_seen': row['first_seen'], 'updated_at': row['updated_at'],
                'enabled': bool(row['enabled'] and not row['removed'])}

    def state(self, user):
        rules = []
        for row in self.store.all(self.row_sql() + ' WHERE s.user_id=? AND s.removed=0 ORDER BY s.rowid DESC', (user['id'],)):
            rule = json.loads(row['rules_json'])
            options = json.loads(row['auto_options'])
            rules.append({'id': row['id'], 'work_id': row['work_id'], 'title': row['title'], 'revision': row['revision'],
                          'input': json.loads(row['auto_input']), 'providers': [s.provider for s in self.following.sources(row)],
                          'target': releases.storage_target(rule), 'mode': options['mode'], 'last_error': row['last_error'],
                          'last_polled': row['last_polled']})
        following_settings = self.following.settings()
        checks = self.store.all('''SELECT c.id,s.title,c.checked_at,c.found,c.error FROM auto_downloader_checks c
            JOIN subscriptions s ON s.id=c.subscription_id WHERE c.user_id=? ORDER BY c.id DESC LIMIT 100''', (user['id'],))
        return {'settings': self.settings(user['id']), 'providers': list(PROVIDERS), 'global_paused': following_settings['paused'],
                'connection_ready': following_settings['connection_ready'], 'rules': rules, 'profiles': self.profiles(user['id']),
                'items': [self.public_item(row) for row in self.item_rows(user)], 'checks': checks,'targets':self.targets()}

    def review(self, user, rule_id, key, action):
        if not re.fullmatch(r'[a-f0-9]{64}', key):
            raise AppError('INVALID_AUTO_DOWNLOADER_ITEM', '请选择队列中的资源')
        with self.following.lock:
            sub = self.row(user['id'], rule_id)
            if action != 'dismiss':
                self.assert_active(user, sub)
            rows = self.item_rows(user, ident=rule_id, key=key)
            if not rows:
                raise AppError('AUTO_DOWNLOADER_ITEM_NOT_FOUND', '资源不存在', 404)
            row = rows[0]
            item = self.public_item(row)
            if action == 'retry' and item['retry'] == 'cloud':
                with self.following.workflow.connection_lock:
                    self.assert_active(user, self.row(user['id'], rule_id))
                    self.following.workflow.retry(user, row['transfer_id'])
                return {'id': key}
            if action == 'retry' and item['retry'] == 'vps':
                with self.following.workflow.connection_lock:
                    self.assert_active(user, self.row(user['id'], rule_id))
                    self.following.inventory.library.retry(user, row['library_id'])
                return {'id': key}
            transitions = {'approve': {'REVIEW': 'APPROVED'}, 'retry': {'ERROR': 'WAITING', 'APPROVED_ERROR': 'APPROVED'},
                           'dismiss': {name: 'DISMISSED' for name in ('WAITING', 'REVIEW', 'ERROR', 'APPROVED_ERROR')}}
            target = transitions[action].get(row['status'])
            if not target:
                raise AppError('AUTO_DOWNLOADER_ITEM_CHANGED', '资源状态已变化，请刷新队列', 409)
            with self.store.transaction() as db:
                if not db.execute('''UPDATE subscription_releases SET status=?,reason='',updated_at=?
                    WHERE subscription_id=? AND item_key=? AND status=? AND EXISTS
                    (SELECT 1 FROM subscriptions WHERE id=? AND revision=? AND removed=0)''',
                    (target, time.time(), rule_id, key, row['status'], rule_id, sub['revision'])).rowcount:
                    raise AppError('AUTO_DOWNLOADER_ITEM_CHANGED', '资源状态已变化，请刷新队列', 409)
                if target == 'DISMISSED':
                    db.execute('DELETE FROM subscription_claims WHERE subscription_id=? AND item_key=? AND transfer_id IS NULL', (rule_id, key))
                else:
                    db.execute('UPDATE subscriptions SET last_polled=0 WHERE id=?', (rule_id,))
        return {'id': key}

    def command(self, user, body):
        shape(body, {'action', 'data', 'id', 'item_id', 'token'})
        action = body.get('action')
        ident = label(body.get('id', ''), 32)
        data = body.get('data', {})
        if ident and not re.fullmatch(r'[a-f0-9]{32}', ident):
            raise AppError('INVALID_AUTO_DOWNLOADER', '规则标识无效')
        if action == 'preview':
            return self.preview(user, data, ident)
        if action == 'save':
            return self.save(user, data, label(body.get('token', ''), 32), ident)
        if action in ('toggle', 'delete') and ident:
            shape(data, {'enabled'} if action == 'toggle' else set())
            enabled = boolean(data.get('enabled')) if action == 'toggle' else False
            return self.toggle(user, ident, enabled, remove=action == 'delete')
        if action == 'settings':
            return self.configure(user, data)
        if action in ('profile', 'delete_profile') and (action == 'profile' or ident):
            return self.profile(user, ident, data, delete=action == 'delete_profile')
        if action == 'check':
            return self.check(user, ident)
        if action == 'clean_ended':
            return self.cleanup(user)
        if action in ('approve', 'dismiss', 'retry') and ident:
            return self.review(user, ident, label(body.get('item_id', ''), 64), action)
        raise AppError('INVALID_AUTO_DOWNLOADER', '自动下载操作无效')
