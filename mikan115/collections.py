"""Per-account collections, with opt-in synchronization to the official Bangumi API."""
import contextlib
import hashlib
import json
import re
import threading
import time
from urllib.parse import quote, urlencode

from .errors import AppError, ProviderError
from .http_client import HTTP
from .public_presentation import PublicOverview

SCHEMA = """
CREATE TABLE IF NOT EXISTS bangumi_accounts (
 user_id INTEGER PRIMARY KEY REFERENCES users(id), remote_id INTEGER NOT NULL,
 username TEXT NOT NULL, nickname TEXT NOT NULL, avatar TEXT NOT NULL,
 token_encrypted TEXT NOT NULL, last_sync REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS collection_entries (
 user_id INTEGER NOT NULL REFERENCES users(id), work_id TEXT NOT NULL, subject_id TEXT NOT NULL DEFAULT '',
 payload TEXT NOT NULL, remote_base TEXT NOT NULL DEFAULT '', pending INTEGER NOT NULL DEFAULT 1,
 hidden INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL,
 PRIMARY KEY(user_id,work_id));
CREATE UNIQUE INDEX IF NOT EXISTS collection_subject ON collection_entries(user_id,subject_id) WHERE subject_id!='';
"""
API = 'https://api.bgm.tv/v0'
DEFAULT = {'state': 1, 'rate': 0, 'progress': 0, 'tags': [], 'private': True}
KEY = re.compile(r'[\w:~.-]{1,100}')


def normalize(value):
    row = {key: value.get(key, default) for key, default in DEFAULT.items()}
    for key, low, high in (('state', 1, 5), ('rate', 0, 10), ('progress', 0, 9999)):
        if type(row[key]) is not int or not low <= row[key] <= high:
            raise AppError('INVALID_COLLECTION', '收藏资料无效')
    tags = row['tags']
    if (not isinstance(tags, list) or len(tags) > 30 or not all(
        isinstance(tag, str) and 1 <= len(tag) <= 40 and not any(c.isspace() for c in tag) for tag in tags
    ) or type(row['private']) is not bool):
        raise AppError('INVALID_COLLECTION', '收藏标签或可见性无效')
    row['tags'] = sorted(set(tags))
    return row


def remote_payload(data):
    return normalize({'state': data.get('type'), 'rate': data.get('rate') or 0,
                      'progress': data.get('ep_status') or 0, 'tags': data.get('tags') or [],
                      'private': data.get('private', True)})


def local_equivalents(entry, ids):
    # A local ten-point value has an exact POINT_100 representation. Never
    # claim that these projections are the user's remote account values.
    state, rate = entry['state'], entry['rate']
    result = {}
    for provider, names in (
        ('bangumi', (1,2,3,4,5)),
        ('anilist', ('PLANNING','COMPLETED','CURRENT','PAUSED','DROPPED')),
        ('mal', ('plan_to_watch','completed','watching','on_hold','dropped')),
    ):
        ident=PublicOverview.valid_id(ids.get(provider))
        if not ident: continue
        scale=100 if provider=='anilist' else 10
        result[provider]={'id':ident,'state':names[state-1],'scale':scale,
                          'rating':rate*(scale//10) if rate else None}
    return result


def fingerprint(row):
    return hashlib.sha256(json.dumps(row, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class Collections:
    def __init__(self, store, catalog, http=None):
        self.store, self.catalog = store, catalog
        self.http = http or HTTP(timeout=9)
        self.locks = [threading.RLock() for _ in range(32)]
        with contextlib.closing(store.connect()) as db:
            db.executescript(SCHEMA)

    def lock(self, uid):
        return self.locks[uid % len(self.locks)]

    def call(self, token, path, method='GET', body=None):
        headers = {'Authorization': 'Bearer '+token, 'User-Agent': 'yywyao/Anime115 (https://github.com/yywyao/anime-115)'}
        try:
            if method == 'GET':
                return self.http.json(method, API+path, headers=headers, limit=2*1024*1024)
            with self.http.open(method, API+path, body=body, headers=headers):
                return None
        except ProviderError as error:
            if getattr(error, 'provider_status', None) in (401, 403):
                raise AppError('BANGUMI_REAUTHORIZE', '请重新绑定 Bangumi', 409) from None
            raise

    def account(self, uid):
        return self.store.one('SELECT * FROM bangumi_accounts WHERE user_id=?', (uid,))

    def status(self, uid):
        row = self.account(uid)
        return {'bound': bool(row), **({key: row[key] for key in ('username', 'nickname', 'avatar', 'last_sync')} if row else {})}

    def bind(self, uid, token):
        if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9~._-]{12,1024}', token.strip()):
            raise AppError('INVALID_BANGUMI_TOKEN', '令牌格式无效')
        with self.lock(uid):
            profile = self.call(token.strip(), '/me')
            username = profile.get('username')
            if (type(profile.get('id')) is not int or profile['id'] < 1 or not isinstance(username, str)
                    or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', username)):
                raise ProviderError('INVALID_BANGUMI_ACCOUNT', '无法验证 Bangumi 账号')
            avatar = (profile.get('avatar') or {}).get('medium', '') if isinstance(profile.get('avatar'),dict) else ''
            if not isinstance(avatar,str) or not re.fullmatch(r'https://lain\.(?:bgm|bangumi)\.tv/pic/user/[a-zA-Z0-9_./-]+', avatar):
                avatar = ''
            old = self.account(uid)
            with self.store.transaction() as db:
                if old and old['remote_id'] != profile['id']:
                    raise AppError('BANGUMI_ACCOUNT_DIFFERS', '请先解除当前 Bangumi 绑定', 409)
                db.execute('''INSERT INTO bangumi_accounts VALUES(?,?,?,?,?,?,0) ON CONFLICT(user_id) DO UPDATE SET
                    username=excluded.username,nickname=excluded.nickname,avatar=excluded.avatar,token_encrypted=excluded.token_encrypted''',
                    (uid,profile['id'],username,str(profile.get('nickname') or username)[:100],avatar,self.store.encrypt(token.strip())))
        return self.status(uid)

    def unbind(self, uid):
        with self.lock(uid), self.store.transaction() as db:
            db.execute('DELETE FROM bangumi_accounts WHERE user_id=?',(uid,))
            db.execute('UPDATE collection_entries SET remote_base=?, pending=1 WHERE user_id=?',('',uid))
        return {'bound': False}

    def credentials(self, uid):
        account = self.account(uid)
        if not account:
            raise AppError('BANGUMI_NOT_BOUND','请先绑定 Bangumi',409)
        return account, self.store.decrypt(account['token_encrypted'])

    def resolve(self, work_id):
        if not isinstance(work_id,str) or not KEY.fullmatch(work_id):
            raise AppError('WORK_NOT_FOUND','作品编号无效',404)
        work = self.catalog.local_work(work_id)
        if not work:
            raise AppError('WORK_NOT_FOUND','作品不在当前目录中',404)
        return str(work['id']), self.catalog.browse_subject(work)

    def row(self, uid, work_id, subject_id=''):
        return self.store.one('''SELECT * FROM collection_entries WHERE user_id=? AND
            (work_id=? OR (subject_id!='' AND subject_id=?)) ORDER BY work_id=? DESC LIMIT 1''',
            (uid,work_id,subject_id,work_id))

    def entry(self, uid, work_id):
        ident, subject = self.resolve(work_id)
        row = self.row(uid,ident,subject)
        legacy=not row and self.store.one('SELECT 1 FROM favorites WHERE user_id=? AND work_id=?',(uid,ident))
        if not row:return {'work_id':ident,'subject_id':subject,'collected':bool(legacy),**DEFAULT}
        result=self.present(row)
        work=self.catalog.local_work(work_id) or {}
        if result['collected'] and subject and row['subject_id']==subject:
            result['local_equivalents']=local_equivalents(result,work.get('provider_ids') or {})
        return result

    @staticmethod
    def present(row):
        return {'work_id':row['work_id'],'subject_id':row['subject_id'],'collected':not row['hidden'],
                **json.loads(row['payload']),'pending':bool(row['pending']),'updated_at':row['updated_at']}

    def save(self, uid, work_id, data):
        work_id, subject = self.resolve(work_id)
        payload = normalize(data)
        with self.lock(uid):
            row = self.row(uid,work_id,subject)
            target = row['work_id'] if row else work_id
            with self.store.transaction() as db:
                db.execute('''INSERT INTO collection_entries VALUES(?,?,?,?,?,1,0,?) ON CONFLICT(user_id,work_id)
                    DO UPDATE SET payload=excluded.payload,pending=1,hidden=0,updated_at=excluded.updated_at''',
                    (uid,target,subject,json.dumps(payload,ensure_ascii=False),'',time.time()))
            return self.present(self.row(uid,target,subject))

    def remove(self, uid, work_id):
        ident, subject = self.resolve(work_id)
        with self.lock(uid), self.store.transaction() as db:
            db.execute('DELETE FROM favorites WHERE user_id=? AND work_id=?',(uid,ident))
            db.execute('UPDATE collection_entries SET hidden=1,updated_at=? WHERE user_id=? AND (work_id=? OR (subject_id!=\'\' AND subject_id=?))',
                       (time.time(), uid, ident, subject))
        return {'collected':False}

    def list(self, uid):
        rows = self.store.all('SELECT * FROM collection_entries WHERE user_id=? AND hidden=0 ORDER BY updated_at DESC LIMIT 3000',(uid,))
        entries = [self.present(row) for row in rows]
        seen = {row['work_id'] for row in entries}
        legacy = self.store.all('''SELECT work_id FROM favorites f WHERE user_id=? AND NOT EXISTS (
            SELECT 1 FROM collection_entries e WHERE e.user_id=f.user_id AND e.work_id=f.work_id)''',(uid,))
        if legacy:
            # Legacy aliases must not resurrect a hidden entry or duplicate a
            # collection imported under a different exact local ID.
            subjects={r['subject_id'] for r in self.store.all(
                "SELECT subject_id FROM collection_entries WHERE user_id=? AND subject_id!=''",(uid,))}
            for start in range(0,len(legacy),400):
                ids=[r['work_id'] for r in legacy[start:start+400]]
                works=self.catalog.seed_rows('WHERE id IN ('+','.join('?' for _ in ids)+')',ids,len(ids))
                aliases={w['id']:self.catalog.browse_subject(w) for w in works}
                for ident in ids:
                    subject=aliases.get(ident,'')
                    if ident in seen or subject and subject in subjects:continue
                    if subject:subjects.add(subject)
                    entries.append({'work_id':ident,'collected':True,**DEFAULT})
        return entries

    def browse(self, uid, *, term='', state='all', order='recent', page='1'):
        if not isinstance(term,str) or len(term)>120 or state not in {'all','1','2','3','4','5'} or order not in {'recent','name','progress'}:
            raise AppError('INVALID_COLLECTION','收藏筛选无效')
        if not re.fullmatch(r'[1-9][0-9]{0,2}',page):
            raise AppError('INVALID_PAGE','收藏页码无效')
        entries=[row for row in self.list(uid) if state=='all' or str(row['state'])==state]
        titles={}
        ids=[row['work_id'] for row in entries]
        for offset in range(0,len(ids),400):
            batch=ids[offset:offset+400]
            rows=self.catalog.seed_rows('WHERE id IN ('+','.join('?' for _ in batch)+')',batch,len(batch))
            titles.update((row['id'], self.catalog.home_title(row)) for row in rows)
        needle=term.strip().casefold()
        entries=[{**row,'title':titles[row['work_id']]} for row in entries if row['work_id'] in titles
                 and (not needle or needle in titles[row['work_id']].casefold())]
        if order=='name':entries.sort(key=lambda row:row['title'].casefold())
        elif order=='progress':entries.sort(key=lambda row:-row['progress'])
        start=(int(page)-1)*25
        return {'items':entries[start:start+25],'more':start+25<len(entries),'total':len(entries)}

    def remote_work(self, subject, remote):
        rows = self.catalog.seed_rows("WHERE CAST(json_extract(payload,'$.provider_ids.bangumi') AS TEXT)=?",(subject,),20)
        verified = self.catalog.browse_unique(row for row in rows if self.catalog.browse_subject(row)==subject)
        if len(verified)==1:
            return verified[0]['id']
        if rows:
            return None
        ident = 'bangumi:'+subject
        if str(remote.get('id')) != subject or remote.get('type') != 2:
            return None
        title = str(remote.get('name_cn') or remote.get('name') or '')[:300]
        if not title:
            return None
        aired=self.catalog._verified_date(remote.get('date'))
        self.catalog.save_works([{'id':ident,'title':title,'title_original':str(remote.get('name') or '')[:300],
            'media_type':'series','provider_ids':{'bangumi':subject},'air_date':aired,
            **({'year':int(aired[:4]),'release_season':['冬','春','夏','秋'][(int(aired[5:7])-1)//3]} if aired else {})}])
        return ident

    def pull(self, uid, offset):
        if type(offset) is not int or not 0<=offset<=100000 or offset%50:
            raise AppError('INVALID_PAGE','同步页码无效')
        with self.lock(uid):
            account, token = self.credentials(uid)
            path = '/users/'+quote(account['username'],safe='')+'/collections?'+urlencode({'subject_type':2,'limit':50,'offset':offset})
            page = self.call(token, path)
            rows=page.get('data'); total=page.get('total')
            if not isinstance(rows,list) or type(total) is not int or total<0 or len(rows)>50:
                raise ProviderError('INVALID_BANGUMI_COLLECTION','Bangumi 收藏列表格式无效')
            updated, conflicts = 0, []
            for remote in rows:
                try:
                    subject = PublicOverview.valid_id(remote.get('subject_id'))
                    data = remote_payload(remote)
                except (AppError, AttributeError, ValueError):
                    continue
                if not subject:
                    continue
                ident = self.remote_work(subject,remote.get('subject') or {})
                if not ident:
                    conflicts.append(subject)
                    continue
                row = self.row(uid, ident, subject)
                if row and row['subject_id'] and row['subject_id']!=subject:
                    conflicts.append(subject)
                    continue
                if row and row['hidden']:
                    continue
                remote_hash = fingerprint(data)
                if row and row['pending'] and fingerprint(json.loads(row['payload'])) != remote_hash:
                    conflicts.append(subject)
                    continue
                if not row and self.store.one('SELECT 1 FROM favorites WHERE user_id=? AND work_id=?',(uid,ident)):
                    conflicts.append(subject)
                    continue
                target = row['work_id'] if row else ident
                with self.store.transaction() as db:
                    db.execute('''INSERT INTO collection_entries VALUES(?,?,?,?,?,0,0,?) ON CONFLICT(user_id,work_id)
                        DO UPDATE SET payload=excluded.payload,remote_base=excluded.remote_base,pending=0,updated_at=excluded.updated_at''',
                        (uid,target,subject,json.dumps(data,ensure_ascii=False),remote_hash,time.time()))
                updated += 1
            if offset+len(rows)>=total:
                with self.store.transaction() as db:
                    db.execute('UPDATE bangumi_accounts SET last_sync=? WHERE user_id=?',(time.time(),uid))
            return {'updated':updated,'conflicts':conflicts,'next_offset':offset+50 if rows and offset+len(rows)<total else None}

    def synchronize(self, uid, work_id, *, use_bangumi=False):
        """Apply one deliberately selected change. Never pushes an entire imported list."""
        ident, subject = self.resolve(work_id)
        if not subject:
            raise AppError('BANGUMI_UNMAPPED','该作品尚未关联 Bangumi',409)
        with self.lock(uid):
            _, token = self.credentials(uid)
            previous = self.row(uid,ident,subject)
            if previous and previous['subject_id'] and previous['subject_id']!=subject:
                raise AppError('BANGUMI_COLLECTION_CONFLICT','作品关联已变化，请先核对收藏',409)
            path='/users/-/collections/'+subject
            def read_remote():
                response=self.call(token,path)
                if not isinstance(response,dict) or str(response.get('subject_id'))!=subject:
                    raise ProviderError('BANGUMI_ID_MISMATCH','收藏所属作品不一致')
                return remote_payload(response)
            try:
                remote = read_remote()
            except ProviderError as error:
                if getattr(error,'provider_status',None) != 404:
                    raise
                remote = None
            remote_hash=fingerprint(remote) if remote is not None else ''
            if use_bangumi:
                if remote is None:
                    raise AppError('BANGUMI_COLLECTION_NOT_FOUND','Bangumi 暂无此收藏',404)
                data=remote
            else:
                if not previous or previous['hidden']:
                    raise AppError('COLLECTION_NOT_FOUND','请先保存本地收藏',404)
                data=json.loads(previous['payload'])
                if remote != data:
                    if remote_hash != previous['remote_base']:
                        raise AppError('BANGUMI_COLLECTION_CONFLICT','Bangumi 收藏已变化，请先核对远端收藏',409)
                    start=remote['progress'] if remote else 0
                    if data['progress'] < start:
                        raise AppError('BANGUMI_PROGRESS_CONFLICT','请在 Bangumi 中减少观看进度后再同步',409)
                    episode_ids=[]
                    if data['progress'] > start:
                        episodes=self.catalog.public_overview.fetch_episode_index(subject)
                        indexed={item['episode_number']:int(item['id']) for item in episodes if PublicOverview.valid_id(item.get('id'))}
                        numbers=range(1,data['progress']+1)
                        if not all(number in indexed for number in numbers):
                            raise AppError('BANGUMI_PROGRESS_UNMAPPED','观看进度缺少已确认的剧集编号',409)
                        episode_ids=[indexed[number] for number in numbers]
                    self.call(token,path,'POST',{'type':data['state'],'rate':data['rate'],'tags':data['tags'],'private':data['private']})
                    for offset in range(0,len(episode_ids),50):
                        self.call(token,path+'/episodes','PATCH',{'episode_id':episode_ids[offset:offset+50],'type':2})
                    checked=read_remote()
                    if checked!=data:
                        raise AppError('BANGUMI_SYNC_NEEDS_REVIEW','Bangumi 返回的收藏与本地资料不同，请核对',409)
            target=previous['work_id'] if previous else ident
            with self.store.transaction() as db:
                db.execute('''INSERT INTO collection_entries VALUES(?,?,?,?,?,0,0,?) ON CONFLICT(user_id,work_id)
                    DO UPDATE SET payload=excluded.payload,remote_base=excluded.remote_base,pending=0,hidden=0,updated_at=excluded.updated_at''',
                    (uid,target,subject,json.dumps(data,ensure_ascii=False),fingerprint(data),time.time()))
            return self.present(self.row(uid,target,subject))
