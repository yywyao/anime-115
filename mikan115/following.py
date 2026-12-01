"""Shared, durable Mikan-page and RSS following pipeline."""
import hashlib,html,json,re,secrets,threading,time,urllib.parse
import xml.etree.ElementTree as ET
from .errors import AppError,ProviderError
from .torrent import torrent_magnet
from .workflow import normalize_magnet
from . import releases
from .feed_sources import FeedSources
from .feed_matching import bound_reason
from .inventory import work_scope
from .notifications import emit, report_health

class RSS:
    def __init__(self,store,config,catalog,workflow):
        self.store,self.config,self.catalog,self.workflow=store,config,catalog,workflow
        self.lock=threading.RLock();self.stop_event=threading.Event();self.worker=None
        self.feeds=FeedSources(config,catalog);self.inventory=getattr(workflow,'inventory',None)
        self.episode_aligner=None

    def align_item(self,item,sub,rule):
        aligner=self.episode_aligner
        if not callable(aligner):return item,''
        result=aligner(item,sub,rule)
        if isinstance(result,tuple) and len(result)==2:return result
        return result,''

    def source(self,body):
        raw=str(body.get('rss_url') or '').strip()
        bid=str(body.get('bangumi_id') or '');sg=str(body.get('subgroup_id') or '0')
        if raw:source=self.feeds.normalize(raw)
        elif body.get('provider') and body.get('work_id'):
            source=self.feeds.search(self.catalog.work(body['work_id']),body['provider'],sg)
        else:
            if not bid.isdigit() or not sg.isdigit():raise AppError('INVALID_FEED','请选择作品或填写 RSS 链接')
            source=self.feeds.normalize(self.config.mikan_url+'/RSS/Bangumi?'+urllib.parse.urlencode({'bangumiId':bid,**({'subgroupid':sg} if sg!='0' else {})}))
        if source.mikan_id and bid and bid!=source.mikan_id:raise AppError('FEED_WORK_MISMATCH','作品与 RSS 不一致')
        path=source.url
        if source.provider=='mikan':
            parsed=urllib.parse.urlsplit(path);path=parsed.path+('?' + parsed.query if parsed.query else '')
        return source.mikan_id or source.key,source.group_id,source.kind if source.provider=='mikan' else source.provider,path

    def entries(self,bid,sg,path=None):
        if path:
            source=self.feeds.normalize(urllib.parse.urljoin(self.config.mikan_url,path))
            return self.feeds.entries(source)
        source=self.feeds.normalize(self.config.mikan_url+'/RSS/Bangumi?'+urllib.parse.urlencode({'bangumiId':bid,**({'subgroupid':sg} if str(sg)!='0' else {})}))
        return self.feeds.entries(source,self.catalog.rss_bytes(bid,sg))

    def cached_source(self,resource_hash,bid='',group_id=''):
        rows=self.store.all('SELECT * FROM release_sources WHERE resource_hash=?',(resource_hash,))
        rows=[r for r in rows if (not bid or r['bangumi_id']==bid) and (not group_id or r['group_id']==group_id)]
        return rows[0] if len(rows)==1 else None

    def identify(self,item):
        out={**item,'release':dict(item['release'])};r=out['release'];bid=out.get('bangumi_id','')
        source=self.cached_source(out.get('resource_hash',''),bid,r['group_id']) if bid or not out.get('episode_path') else None
        if source:
            if bid and bid!=source['bangumi_id']:raise ProviderError('RSS_WORK_MISMATCH','资源作品标识冲突')
            bid=out['bangumi_id']=source['bangumi_id'];r['group_id']=source['group_id']
        if bid and not r['group_id'] and r['group']:
            matches=self.store.all('SELECT group_id FROM work_groups WHERE bangumi_id=? AND name=?',(bid,r['group']))
            if len(matches)==1:r['group_id']=matches[0]['group_id']
        if out.get('episode_path') and (not bid or not r['group_id']):
            page=self.catalog.fetch(out['episode_path'],600)
            bids=set(re.findall(r'/Home/Bangumi/(\d+)',page));groups=set(re.findall(r'/Home/PublishGroup/(\d+)',page))
            if len(bids)==1:
                found=next(iter(bids))
                if bid and bid!=found:raise ProviderError('RSS_WORK_MISMATCH','RSS 作品标识冲突')
                bid=found;out['bangumi_id']=found
            if bid and not r['group_id']:
                # PublishGroup ids and RSS subgroup ids are distinct namespaces.
                self.catalog.mikan_detail(bid)
                source=self.cached_source(out.get('resource_hash',''),bid)
                if source and source['bangumi_id']==bid:r['group_id']=source['group_id']
                elif len(groups)==1:
                    mapped=self.store.all('SELECT group_id FROM group_publishers WHERE bangumi_id=? AND publisher_id=?',(bid,next(iter(groups))))
                    if len(mapped)==1:r['group_id']=mapped[0]['group_id']
        if bid and not r['group_id'] and r['group']:
            matches=self.store.all('SELECT group_id FROM work_groups WHERE bangumi_id=? AND name=?',(bid,r['group']))
            if len(matches)==1:r['group_id']=matches[0]['group_id']
        if bid and r['group_id']:
            row=self.store.one('SELECT name FROM work_groups WHERE bangumi_id=? AND group_id=?',(bid,r['group_id']))
            if row:r['group']=row['name']
        if bid:
            rows=self.catalog.seed_rows('WHERE mikan_id=?',(bid,),1000)
            work=self.catalog.mikan_work(rows)
            if work:
                mapping=work.get('tmdb_mapping') or {};status=mapping.get('status')
                # RSS resources inherit only an exact, already-confirmed
                # catalog crosswalk. Parsed titles and fuzzy similarity never
                # establish TMDB/TVDB identity.
                if status in {'linked','episode_scope'} and str(mapping.get('id') or '').isdigit():
                    providers=work.get('provider_ids') or {}
                    crosswalk={'bangumi':bid,'tmdb':{'type':mapping.get('type') or 'tv','id':str(mapping['id'])}}
                    if work.get('tmdb_season') is not None:crosswalk['tmdb']['season']=work['tmdb_season']
                    tvdb=str(providers.get('tvdb') or '')
                    if tvdb.isdigit():
                        crosswalk['tvdb']={'id':tvdb}
                        if work.get('tvdb_season') is not None:crosswalk['tvdb']['season']=work['tvdb_season']
                    out['provider_crosswalk']=crosswalk
                    if work.get('tmdb_season') is not None:out['identity_season']=work['tmdb_season']
                    out['scope_key']=work_scope(self.catalog,work);out['work_id']=str(work.get('canonical_id') or work.get('id') or bid)
        return out

    def sources(self,sub):
        values=[]
        if sub.get('source_encrypted'):values.append(self.store.decrypt(sub['source_encrypted']))
        if sub.get('id'):
            values.extend(self.store.decrypt(row['source_encrypted']) for row in self.store.all('SELECT source_encrypted FROM subscription_sources WHERE subscription_id=?',(sub['id'],)))
        if not values and str(sub.get('bangumi_id','')).isdigit():values.append('/RSS/Bangumi?'+urllib.parse.urlencode({'bangumiId':sub['bangumi_id'],**({'subgroupid':sub['subgroup_id']} if sub['subgroup_id']!='0' else {})}))
        result={}
        for value in values:
            source=self.feeds.normalize(urllib.parse.urljoin(self.config.mikan_url,value));result[source.key]=source
        return list(result.values())

    def read(self,sub):
        rule=releases.rules(json.loads(sub['rules_json']));grouped={};success=0;failure=None
        for source in self.sources(sub):
            try:items=self.feeds.entries(source);success+=1
            except AppError as error:failure=error;continue
            for item in items:grouped.setdefault(item['key'],[]).append(item)
        if failure and not success:raise failure
        result=[]
        for sources in grouped.values():
            admitted=[item for item in sources if not releases.admit(item,rule)]
            primary=min(admitted or sources,key=lambda item:releases.priority(item,rule))
            result.append({**primary,'sources':sources})
        return result

    def identify_bound(self,item,sub):
        item=self.identify(item) if item.get('provider','mikan')=='mikan' else {**item,'release':dict(item['release'])}
        ident=sub.get('work_id')
        if not ident:return item
        context=sub.get('_work_context')
        if context is None:context=self.inventory.context(ident);sub['_work_context']=context
        expected=context['scope_key'];actual=item.get('scope_key')
        if actual and actual!=expected:item['binding_error']='作品或季度不匹配';return item
        if item.get('provider','mikan')=='mikan' and item.get('bangumi_id'):
            if context['mikan_id'] and str(item['bangumi_id'])!=context['mikan_id']:
                item['binding_error']='作品不匹配';return item
        elif item.get('provider')=='garden':
            if not item.get('garden_subject_id') or item['garden_subject_id']!=self.catalog.browse_subject(context['work']):
                item['binding_error']='Bangumi 作品不匹配';return item
        elif not actual:
            reason=bound_reason(item,context,self.catalog)
            if reason:item['binding_error']=reason;return item
        item['scope_key']=expected;item['work_id']=context['work_id'];item['identity_season']=context['season']
        item['bangumi_id']=context['mikan_id']
        scope=self.catalog.tmdb_scope(context['work'])
        if scope:item['provider_crosswalk']={**item.get('provider_crosswalk',{}),'tmdb':{'type':scope[0],'id':str(scope[1]),'season':scope[2]}}
        return item

    def inventory_reason(self,user,item,sub,rule,memo=None):
        destination=releases.storage_target(rule)
        ident=item.get('work_id') or sub.get('work_id') or item.get('bangumi_id')
        if not ident or not self.inventory:return '',None,None
        key=(user['id'],ident)
        if memo is not None and key in memo:context,snapshot=memo[key]
        else:
            context,snapshot=self.inventory.snapshot(user,ident)
            if memo is not None:memo[key]=(context,snapshot)
        episodes=set(releases.normalized_episodes(item['release'],rule))
        if not episodes:return '集号未确认',context,snapshot
        owned=self.inventory.owned(snapshot,destination)
        if rule['dedupe']!='episode':
            owned={e for file in snapshot[destination] for e in file['episodes'] if
                (rule['dedupe']=='hash' and item.get('infohash')==file['infohash']) or
                (rule['dedupe']=='episode_version' and file['release']['version']==item['release']['version'])}
        if episodes&owned:
            current=item['release']
            files=[file for file in snapshot[destination] if episodes.intersection(file['episodes'])]
            can_upgrade=(episodes<=owned and
                         not episodes.intersection(snapshot['pending'][destination]) and files and
                         all(releases.upgrade_allowed(current,file.get('release') or {},rule) for file in files))
            if not can_upgrade:return '已有剧集',context,snapshot
            item['upgrade']=True
        # Persisted claims in Workflow make the final atomic decision. Pending
        # cloud work can be reused for a separate VPS request.
        if rule['dedupe']=='episode' and episodes&set(snapshot['pending'][destination]):return '正在处理',context,snapshot
        return '',context,snapshot

    def options(self,ident,bid=None):
        work=self.catalog.work(ident) if ident else {};bid=str(bid or work.get('mikan_id') or work.get('bangumiId') or '')
        if not bid.isdigit():return {'source_required':True,'work':work,'groups':[],'versions':releases.VERSIONS}
        detail=self.catalog.mikan_detail(bid);groups=[];versions=set()
        for g in detail['subgroups']:
            labels=sorted({releases.parse(r['title'],g['subgroupId'],g['subgroupName'])['version'] for r in g['resources']})
            groups.append({'id':g['subgroupId'],'name':g['subgroupName'],'versions':labels,'resources':g['resourceCount']});versions.update(labels)
        return {'source_required':False,'bangumi_id':bid,'work':{**work,'title':work.get('title') or detail['title']},'groups':groups,'versions':releases.VERSIONS,'observed_versions':sorted(versions)}

    def prepare(self,body):
        if set(body)-{'rss_url','bangumi_id','subgroup_id','work_id','title','rules','include_existing','provider'}:raise AppError('INVALID_FEED','追新包含不支持的字段')
        rule=self.merged_rules(body.get('rules'));source_body=dict(body)
        if not body.get('rss_url') and body.get('provider','mikan')=='mikan' and str(body.get('subgroup_id') or '0')=='0' and len(rule['group_ids'])==1 and rule['group_ids'][0].isdigit():source_body['subgroup_id']=rule['group_ids'][0]
        bid,sg,kind,path=self.source(source_body)
        source=self.feeds.normalize(urllib.parse.urljoin(self.config.mikan_url,path))
        if source.provider=='mikan' and source.group_id!='0':
            detail=self.catalog.mikan_detail(source.mikan_id)
            if source.group_id not in {str(g['subgroupId']) for g in detail['subgroups']}:
                raise AppError('FEED_GROUP_MISMATCH','作品中未找到该字幕组')
        work_id=str(body.get('work_id') or (bid if bid.isdigit() else ''))[:150]
        work=self.catalog.work(work_id) if work_id else {}
        if kind not in {'bangumi','personal'} and not work_id:raise AppError('TMDB_WORK_REQUIRED','请先选择动漫',409)
        if work_id:
            if source.mikan_id and work.get('mikan_id') and str(work['mikan_id'])!=source.mikan_id:raise AppError('FEED_WORK_MISMATCH','作品与 RSS 不一致')
            scope=self.catalog.tmdb_scope(work)
            if kind not in {'bangumi','personal'} and not scope:raise AppError('TMDB_MATCH_REQUIRED','请先关联 TMDB 作品',409)
            if scope and scope[0]=='tv':
                if rule['season'] not in (None,scope[2]):raise AppError('FEED_SEASON_MISMATCH','季号与作品不一致')
                rule['season']=scope[2]
            key=work_scope(self.catalog,work)
            bid=str(work.get('mikan_id') or work.get('bangumiId') or ('work:'+hashlib.sha256(key.encode()).hexdigest()[:24]))
        else:key=''
        if sg!='0':
            if rule['group_ids'] and rule['group_ids']!=[sg]:raise AppError('FEED_GROUP_MISMATCH','RSS 与所选字幕组不一致')
            rule['group_ids']=[sg]
        title=work.get('series_title') or work.get('homeTitle') or work.get('title') or ('个人 RSS' if kind=='personal' else self.feeds.names.get(source.provider,'RSS'))
        return {'bangumi_id':bid,'subgroup_id':sg,'source_kind':kind,'source_encrypted':self.store.encrypt(path),'rules_json':json.dumps(rule,ensure_ascii=False),
                'work_id':work_id,'scope_key':key,'title':title[:300]}

    def configuration(self,user,body):
        try:sub=self.prepare(body)
        except AppError as error:
            if error.code=='TMDB_WORK_REQUIRED':return {'source_required':True,'work_required':True,'groups':[],'versions':releases.VERSIONS}
            raise
        return self.configuration_for(sub)

    def configuration_for(self,sub):
        work=self.catalog.work(sub['work_id']) if sub['work_id'] else {}
        if sub['source_kind']=='bangumi':result=self.options(sub['work_id'],sub['bangumi_id'])
        else:result={'source_required':False,'groups':[],'versions':releases.VERSIONS}
        if sub['source_kind']!='bangumi' or len(self.sources(sub))>1:
            groups={str(g['id']):g for g in result['groups']}
            for item in self.read(sub):
                release=item['release'];ident=release['group_id']
                if not ident:continue
                entry=groups.setdefault(ident,{'id':ident,'name':release['group'] or '未标注字幕组','versions':[],'resources':0})
                entry['resources']+=1
                if release['version'] not in entry['versions']:entry['versions'].append(release['version'])
            result={**result,'groups':list(groups.values())}
        return {**result,'work':work,'bangumi_id':sub['bangumi_id'],'work_id':sub['work_id'],'scope_key':sub['scope_key'],'global_rules':self.global_rules(),
                'source_kind':sub['source_kind'],'source_subgroup_id':sub['subgroup_id'],'title':sub['title']}

    def create(self,user,body):
        prepared=self.prepare(body);items=self.read(prepared);sid=secrets.token_hex(16);now=time.time()
        baseline=json.dumps(self.global_rules(),ensure_ascii=False)
        source=self.sources(prepared)[0]
        with self.store.transaction() as c:
            old=c.execute('SELECT * FROM subscriptions WHERE user_id=? AND (bangumi_id=? OR (scope_key<>\'\' AND scope_key=?)) AND subgroup_id=? AND removed=0',
                          (user['id'],prepared['bangumi_id'],prepared['scope_key'],prepared['subgroup_id'])).fetchone()
            if old:
                sid=old['id']
                known=c.execute('SELECT 1 FROM subscription_sources WHERE subscription_id=? AND source_key=?',(sid,source.key)).fetchone()
                if known or old['source_encrypted'] and self.store.decrypt(old['source_encrypted'])==self.store.decrypt(prepared['source_encrypted']):
                    return {'id':sid,'existing':True,'source_added':False}
            archived=c.execute('SELECT id FROM subscriptions WHERE user_id=? AND bangumi_id=? AND subgroup_id=?',(user['id'],prepared['bangumi_id'],prepared['subgroup_id'])).fetchone()
            if old:pass
            elif archived:
                sid=archived['id'];c.execute('DELETE FROM subscription_sources WHERE subscription_id=?',(sid,))
                if body.get('include_existing') is True:
                    c.execute("DELETE FROM subscription_releases WHERE subscription_id=? AND status='BASELINE'",(sid,))
                    c.execute("DELETE FROM subscription_items WHERE subscription_id=? AND transfer_id='IGNORED_BASELINE'",(sid,))
                c.execute("UPDATE subscriptions SET enabled=1,removed=0,lifecycle='following',revision=revision+1,work_id=?,title=?,rules_json=?,source_encrypted=?,source_kind=?,scope_key=?,accept_after=? WHERE id=?",
                    (prepared['work_id'],prepared['title'],prepared['rules_json'],prepared['source_encrypted'],prepared['source_kind'],prepared['scope_key'],0 if body.get('include_existing') is True else now,sid))
            else:c.execute('INSERT INTO subscriptions(id,user_id,work_id,bangumi_id,subgroup_id,title,initialized,last_polled,rules_json,source_encrypted,source_kind,scope_key,accept_after) VALUES(?,?,?,?,?,?,1,?,?,?,?,?,?)',
                (sid,user['id'],prepared['work_id'],prepared['bangumi_id'],prepared['subgroup_id'],prepared['title'],now,prepared['rules_json'],prepared['source_encrypted'],prepared['source_kind'],prepared['scope_key'],0 if body.get('include_existing') is True else now))
            if not old and not archived:c.execute('UPDATE subscriptions SET global_baseline=? WHERE id=?',(baseline,sid))
            c.execute('INSERT OR IGNORE INTO subscription_sources VALUES(?,?,?,?,?)',(sid,source.key,source.provider,prepared['source_encrypted'],now))
            if body.get('include_existing') is not True:
                for entry in items:
                    c.execute('INSERT OR IGNORE INTO subscription_items VALUES(?,?,?)',(sid,entry['key'],'IGNORED_BASELINE'))
                    c.execute('INSERT OR IGNORE INTO subscription_releases VALUES(?,?,?,?,?,?,?,?)',(sid,entry['key'],json.dumps(entry,ensure_ascii=False),'BASELINE','创建前资源',None,now,now))
        return {'id':sid,'existing':bool(old),'source_added':bool(old),'baseline_items':0 if body.get('include_existing') is True else len(items),'downloads_history':body.get('include_existing') is True}

    def authorize(self,user,sid):
        row=self.store.one('SELECT * FROM subscriptions WHERE id=? AND removed=0',(sid,))
        if not row or (row['user_id']!=user['id'] and not user['is_admin']):raise AppError('SUBSCRIPTION_NOT_FOUND','追新不存在',404)
        return row

    def public(self,row):
        out={k:row[k] for k in ['id','work_id','bangumi_id','subgroup_id','title','enabled','last_polled','last_error','source_kind','revision','user_id','lifecycle']}
        out['rules']=releases.rules(json.loads(row['rules_json']));out['username']=row.get('username','')
        out['scope_key']=row.get('scope_key','')
        out['providers']=sorted({source.provider for source in self.sources(row)})
        if row['work_id']:
            try:
                work=self.catalog.work(row['work_id']);out['work']={key:work.get(key) for key in ('id','canonical_id','title','homeTitle','series_title','mikan_id','tmdb_id','tmdb_season','tmdb_mapping')}
                out['scope_key']=work_scope(self.catalog,work);out['title']=work.get('homeTitle') or work.get('title') or row['title']
            except AppError:pass
        names={group['group_id']:group['name'] for group in self.store.all('SELECT group_id,name FROM work_groups WHERE bangumi_id=?',(row['bangumi_id'],))}
        for group in self.store.all("SELECT DISTINCT json_extract(payload,'$.release.group_id') id,json_extract(payload,'$.release.group') name FROM subscription_releases WHERE subscription_id=? LIMIT 1000",(row['id'],)):
            if group['id'] and group['name']:names.setdefault(group['id'],group['name'])
        out['groups']=[{'id':ident,'name':names.get(ident,'未标注字幕组')} for ident in out['rules']['group_ids']]
        out['counts']={r['status']:r['n'] for r in self.store.all('SELECT status,count(*) n FROM subscription_releases WHERE subscription_id=? GROUP BY status',(row['id'],))}
        return out

    def list(self,user,all_users=False):
        where='' if all_users and user['is_admin'] else ' AND s.user_id=?';args=() if not where else (user['id'],)
        rows=self.store.all('SELECT s.*,u.username FROM subscriptions s JOIN users u ON u.id=s.user_id WHERE s.removed=0'+where+' ORDER BY s.rowid DESC',args)
        return [self.public(row) for row in rows]

    def settings(self):
        binding=self.store.binding(False)
        return {'paused':self.store.setting('rss_paused','0')=='1','interval_seconds':int(self.store.setting('rss_interval',self.config.rss_interval)),'connection_ready':bool(binding and binding['ready']), 'global_rules':self.global_rules()}

    def global_rules(self):
        raw=self.store.setting('rss_global_rules','')
        if not raw:return releases.rules()
        try:return releases.rules(json.loads(raw))
        except (ValueError,TypeError,AppError):
            self.store.set_setting('rss_global_rules',json.dumps(releases.rules(),ensure_ascii=False));return releases.rules()

    def merged_rules(self,value):
        base=self.global_rules()
        if value is None:return base
        if not isinstance(value,dict):raise AppError('INVALID_RULES','追新规则无效')
        return releases.rules({**base,**value})

    def configure(self,body):
        if set(body)-{'paused','interval_seconds','global_rules'}:raise AppError('INVALID_SETTINGS','设置无效')
        if 'interval_seconds' in body:
            n=body['interval_seconds']
            if isinstance(n,bool) or not isinstance(n,int) or not 60<=n<=86400:raise AppError('INVALID_INTERVAL','检查间隔应为 60–86400 秒')
            self.store.set_setting('rss_interval',n)
        if 'paused' in body:
            if not isinstance(body['paused'],bool):raise AppError('INVALID_SETTINGS','暂停设置无效')
            self.store.set_setting('rss_paused','1' if body['paused'] else '0')
        if 'global_rules' in body:
            self.store.set_setting('rss_global_rules',json.dumps(releases.rules(body['global_rules']),ensure_ascii=False))
        return self.settings()

    def global_preview(self,db,owner,ids):
        current=db.execute("SELECT value FROM settings WHERE key='rss_global_rules'").fetchone()
        defaults=releases.rules(json.loads(current['value']) if current else {})
        rows=db.execute("SELECT * FROM subscriptions WHERE user_id=? AND removed=0 ORDER BY id LIMIT 500",(owner,)).fetchall()
        plans=[]
        for row in rows:
            if ids is not None and row['id'] not in ids:continue
            before=releases.rules(json.loads(row['rules_json']))
            baseline=json.loads(row['global_baseline'])
            keep={'season','episode_offset','min_episode','max_episode'}
            if row['subgroup_id']!='0':keep.add('group_ids')
            changes={key:value for key,value in defaults.items() if key not in keep and key in baseline
                     and before[key]==baseline[key] and value!=before[key]}
            if changes:plans.append({'id':row['id'],'title':row['title'],'revision':row['revision'],'changes':changes,
                                     'old_target':releases.storage_target(before),
                                     'rules':{**before,**changes},'baseline':{**baseline,**changes}})
        digest=hashlib.sha256(json.dumps(plans,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        return plans,digest

    def apply_globals(self,user,body):
        ids=body.get('ids')
        if ids is not None and (not isinstance(ids,list) or len(ids)>500 or any(not isinstance(s,str) or not re.fullmatch('[a-f0-9]{32}',s) for s in ids)):
            raise AppError('INVALID_RULES','请选择有效追新规则')
        with self.lock,self.workflow.connection_lock,self.store.transaction() as db:
            plans,digest=self.global_preview(db,user['id'],ids)
            if 'digest' not in body:
                return {'items':[{k:p[k] for k in ('id','title','changes')} for p in plans],'digest':digest}
            if body['digest']!=digest:
                raise AppError('FOLLOW_PLAN_CHANGED','追新规则已变化，请重新预览',409)
            for plan in plans:
                db.execute('UPDATE subscriptions SET rules_json=?,global_baseline=?,revision=revision+1 WHERE id=?',
                           (json.dumps(plan['rules'],ensure_ascii=False),json.dumps(plan['baseline'],ensure_ascii=False),plan['id']))
                db.execute("UPDATE subscription_releases SET status='WAITING',reason='' WHERE subscription_id=? AND status='FILTERED'",(plan['id'],))
                self.revise_delivery(db,plan['id'],plan['revision'],plan['old_target']==releases.storage_target(plan['rules']))
        return {'updated':len(plans)}

    def revise_delivery(self,db,sid,revision,keep):
        # A transfer already approved under the same destination can finish.
        # Changing the destination withdraws the still undispatched local work.
        if keep:
            db.execute('UPDATE following_downloads SET revision=?,next_retry=0 WHERE subscription_id=? AND revision=? AND submitted=0',(revision+1,sid,revision))
            if getattr(self,'strm',None):
                db.execute("UPDATE strm_queue SET revision=?,next_retry=0,error='' WHERE subscription_id=? AND revision=? AND state='WAITING'",(revision+1,sid,revision))
        else:
            db.execute('UPDATE following_downloads SET submitted=2 WHERE subscription_id=? AND revision=? AND submitted=0',(sid,revision))
            if getattr(self,'strm',None):
                db.execute("UPDATE strm_queue SET state='CANCELED',error='RULE_CHANGED' WHERE subscription_id=? AND revision=? AND state='WAITING'",(sid,revision))

    def _block_aggregate(self,sub):
        scope=str(sub.get('scope_key') or '')
        if not scope:return
        with self.store.transaction() as c:
            feeds=c.execute('SELECT id FROM aggregate_feeds WHERE user_id=?',(sub['user_id'],)).fetchall()
            for feed in feeds:c.execute('INSERT OR IGNORE INTO aggregate_blocks VALUES(?,?,?,?,?)',(sub['user_id'],feed['id'],scope,str(sub.get('subgroup_id') or ''),time.time()))

    def _unblock_aggregate(self,sub):
        scope=str(sub.get('scope_key') or '')
        if not scope:return
        with self.store.transaction() as c:
            c.execute('DELETE FROM aggregate_blocks WHERE user_id=? AND scope_key=? AND group_id=?',(sub['user_id'],scope,str(sub.get('subgroup_id') or '')))

    def aggregate_list(self,user):
        rows=self.store.all('SELECT * FROM aggregate_feeds WHERE user_id=? ORDER BY created_at DESC',(user['id'],))
        return [self.aggregate_public(row) for row in rows]

    def aggregate_create(self,user,body):
        if set(body)-{'rss_url','title','enabled'}:raise AppError('INVALID_FEED','聚合 RSS 设置无效')
        raw=str(body.get('rss_url') or '').strip()
        source=self.feeds.normalize(raw)
        if source.provider!='mikan' or source.kind!='personal':raise AppError('AGGREGATE_FEED_REQUIRED','聚合 RSS 需要蜜柑个人 RSS 链接')
        if 'enabled' in body and not isinstance(body['enabled'],bool):raise AppError('INVALID_FEED','聚合 RSS 开关无效')
        encoded=source.url
        now=time.time();aid=secrets.token_hex(16)
        title=str(body.get('title') or '聚合 RSS')[:120]
        encrypted=self.store.encrypt(encoded);source_key=source.key
        for existing in self.store.all('SELECT id,source_encrypted,source_key FROM aggregate_feeds WHERE user_id=?',(user['id'],)):
            if existing.get('source_key')==source_key or self.store.decrypt(existing['source_encrypted'])==encoded:
                if not existing.get('source_key'):
                    with self.store.transaction() as c:c.execute('UPDATE aggregate_feeds SET source_key=? WHERE id=?',(source_key,existing['id']))
                return {'id':existing['id'],'existing':True}
        with self.store.transaction() as c:
            existing=c.execute('SELECT id FROM aggregate_feeds WHERE user_id=? AND source_key=?',(user['id'],source_key)).fetchone()
            if existing:return {'id':existing['id'],'existing':True}
            if c.execute('SELECT count(*) FROM aggregate_feeds WHERE user_id=?',(user['id'],)).fetchone()[0]>=20:
                raise AppError('TOO_MANY_FEEDS','最多添加 20 个聚合 RSS',409)
            c.execute('INSERT INTO aggregate_feeds(id,user_id,title,source_encrypted,source_key,enabled,revision,last_polled,last_error,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',(aid,user['id'],title,encrypted,source_key,int(body.get('enabled',True)),1,0,None,now))
        return {'id':aid,'existing':False}

    def aggregate_update(self,user,aid,body):
        row=self.store.one('SELECT * FROM aggregate_feeds WHERE id=?',(aid,))
        if not row or (row['user_id']!=user['id'] and not user['is_admin']):raise AppError('AGGREGATE_NOT_FOUND','聚合 RSS 不存在',404)
        if set(body)-{'enabled','title','discover','auto_confirm'}:raise AppError('INVALID_FEED','聚合 RSS 设置无效')
        values={}
        if 'title' in body:values['title']=str(body['title'])[:120]
        if 'enabled' in body:
            if not isinstance(body['enabled'],bool):raise AppError('INVALID_FEED','聚合 RSS 开关无效')
            values['enabled']=int(body['enabled'])
        if 'auto_confirm' in body:
            if not isinstance(body['auto_confirm'],bool):raise AppError('INVALID_FEED','聚合 RSS 设置无效')
            values['auto_confirm']=int(body['auto_confirm'])
        if values:
            with self.store.transaction() as c:c.execute('UPDATE aggregate_feeds SET '+','.join(k+'=?' for k in values)+',revision=revision+1 WHERE id=?',(*values.values(),aid))
        if body.get('discover') is True:self.aggregate_discover(user,aid)
        return self.aggregate_public(self.store.one('SELECT * FROM aggregate_feeds WHERE id=?',(aid,)))

    @staticmethod
    def aggregate_public(row):
        return {'id':row['id'],'title':row['title'],'enabled':bool(row['enabled']),'auto_confirm':bool(row['auto_confirm']),
                'last_polled':row['last_polled'],'last_error':row['last_error'],'revision':row['revision']}

    def aggregate_discover(self,user,aid):
        """Refresh aggregate candidates. Confirmation creates subscriptions."""
        row=self.store.one('SELECT * FROM aggregate_feeds WHERE id=?',(aid,))
        if not row or (row['user_id']!=user['id'] and not user['is_admin']):raise AppError('AGGREGATE_NOT_FOUND','聚合 RSS 不存在',404)
        if not row['enabled']:return {'candidates':[],'created':0,'skipped':0,'errors':[]}
        source=self.feeds.normalize(self.store.decrypt(row['source_encrypted']))
        items=self.feeds.entries(source);skipped=0;errors=[];seen=set();now=time.time(); candidates=[]
        for item in items[:300]:
            try:
                identified=self.identify(item)
                bid=str(identified.get('bangumi_id') or '')
                release=identified.get('release') or {};group=str(release.get('group_id') or source.group_id or '0')
                status='pending';reason='';scope=''
                work={}
                if bid.isdigit():
                    try:work=self.catalog.work(bid) or {}
                    except AppError:pass
                if not work:status='review';reason='作品未确认';skipped+=1
                scope=work_scope(self.catalog,work) if work else ('mikan:'+bid if bid.isdigit() else '')
                key=(scope,group) if status=='pending' else ('review',identified['key'])
                if key in seen:continue
                seen.add(key)
                blocked=self.store.one("""SELECT 1 FROM subscriptions WHERE user_id=? AND (bangumi_id=? OR (scope_key!='' AND scope_key=?))
                    AND (subgroup_id=? OR subgroup_id='0') AND (enabled=0 OR removed=1 OR lifecycle!='following')""",
                    (row['user_id'],bid,scope,group))
                blocked=blocked or self.store.one('SELECT 1 FROM aggregate_blocks WHERE user_id=? AND aggregate_id=? AND scope_key=? AND group_id=?',(row['user_id'],aid,scope,group))
                if blocked:status='blocked';reason='已停用';skipped+=1
                payload={**identified,'bangumi_id':bid,'aggregate_scope':scope,'aggregate_group_id':group}
                item_key=hashlib.sha256((':'.join(key)).encode()).hexdigest()
                with self.store.transaction() as c:
                    c.execute("""INSERT INTO aggregate_candidates(aggregate_id,item_key,payload,scope_key,group_id,status,reason,created_at,updated_at)
                      VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(aggregate_id,item_key) DO UPDATE SET
                      payload=excluded.payload,scope_key=excluded.scope_key,group_id=excluded.group_id,
                      status=CASE WHEN aggregate_candidates.status='confirmed' THEN 'confirmed' ELSE excluded.status END,
                      reason=excluded.reason,updated_at=excluded.updated_at""",
                              (aid,item_key,json.dumps(payload,ensure_ascii=False),scope,group,status,reason,now,now))
            except AppError as error:errors.append({'code':error.code,'message':error.message});skipped+=1
        with self.store.transaction() as c:c.execute('UPDATE aggregate_feeds SET last_polled=?,last_error=?,revision=revision+1 WHERE id=?',(now,'; '.join(sorted({e['message'] for e in errors}))[:500] or None,aid))
        return {'candidates':self.aggregate_candidates(user,aid),'created':0,'skipped':skipped,'errors':errors}

    def aggregate_candidates(self,user,aid):
        row=self.store.one('SELECT * FROM aggregate_feeds WHERE id=?',(aid,))
        if not row or (row['user_id']!=user['id'] and not user['is_admin']):raise AppError('AGGREGATE_NOT_FOUND','聚合 RSS 不存在',404)
        rows=self.store.all("""SELECT item_key,scope_key,group_id,status,reason,created_at,updated_at,payload
            FROM aggregate_candidates WHERE aggregate_id=? ORDER BY updated_at DESC LIMIT 300""",(aid,))
        return [{**{key:value for key,value in item.items() if key!='payload'},'title':json.loads(item['payload']).get('title','')}
                for item in rows]

    def aggregate_confirm(self,user,aid,item_keys):
        with self.lock:return self._aggregate_confirm(user,aid,item_keys)

    def _aggregate_confirm(self,user,aid,item_keys):
        if not isinstance(item_keys,list) or not item_keys or len(item_keys)>500 or any(not isinstance(key,str) or len(key)>128 for key in item_keys):raise AppError('INVALID_FEED','请选择待确认作品')
        row=self.store.one('SELECT * FROM aggregate_feeds WHERE id=?',(aid,))
        if not row or (row['user_id']!=user['id'] and not user['is_admin']):raise AppError('AGGREGATE_NOT_FOUND','聚合 RSS 不存在',404)
        if not row['enabled']:raise AppError('AGGREGATE_PAUSED','请先启用聚合 RSS',409)
        owner=self.store.one('SELECT * FROM users WHERE id=? AND disabled=0',(row['user_id'],))
        if not owner:raise AppError('USER_DISABLED','用户不可用',409)
        created=skipped=0;errors=[]
        for key in dict.fromkeys(item_keys):
            candidate=self.store.one('SELECT * FROM aggregate_candidates WHERE aggregate_id=? AND item_key=?',(aid,key))
            if not candidate or candidate['status']!='pending':skipped+=1;continue
            payload=json.loads(candidate['payload']);bid=str(payload.get('bangumi_id') or '');group=str(payload.get('aggregate_group_id') or '0')
            if not bid.isdigit():skipped+=1;continue
            if self.store.one("""SELECT 1 FROM subscriptions WHERE user_id=? AND (bangumi_id=? OR (scope_key!='' AND scope_key=?))
                AND (subgroup_id=? OR subgroup_id='0') AND (enabled=0 OR removed=1 OR lifecycle!='following')""",
                (row['user_id'],bid,candidate['scope_key'],group)):
                skipped+=1;continue
            try:
                self.create(owner,{'bangumi_id':bid,'subgroup_id':group if group.isdigit() else '0','rules':self.global_rules(),'include_existing':False})
                status='confirmed';created+=1
            except AppError as error:status='review';errors.append({'item_key':key,'code':error.code,'message':error.message})
            with self.store.transaction() as c:c.execute('UPDATE aggregate_candidates SET status=?,reason=?,updated_at=? WHERE aggregate_id=? AND item_key=?',(status,errors[-1]['message'] if status=='review' else '',time.time(),aid,key))
        return {'created':created,'skipped':skipped,'errors':errors}

    def update(self,user,sid,body):
        current=self.authorize(user,sid)
        if set(body)-{'enabled','rules','title','remove','lifecycle'}:raise AppError('INVALID_RULES','修改包含不支持的字段')
        values={}
        if 'rules' in body:
            rule=self.bound_rules(current,body['rules'])
            if current['subgroup_id']!='0':
                if rule['group_ids'] and rule['group_ids']!=[current['subgroup_id']]:
                    raise AppError('FEED_GROUP_MISMATCH','字幕组 RSS 与追新字幕组不一致')
                rule['group_ids']=[current['subgroup_id']]
            values['rules_json']=json.dumps(rule,ensure_ascii=False)
        if 'title' in body and not current['work_id']:values['title']=str(body['title'])[:300]
        if 'enabled' in body:
            if not isinstance(body['enabled'],bool):raise AppError('INVALID_RULES','开关无效')
            values['enabled']=int(body['enabled'])
            values['lifecycle']='following' if body['enabled'] else 'paused'
        if 'lifecycle' in body:
            if body['lifecycle'] not in {'following','paused','review','completed','archived'}:
                raise AppError('INVALID_LIFECYCLE','追新状态无效')
            values['lifecycle']=body['lifecycle']
            if body['lifecycle'] in {'paused','review','completed','archived'}:values['enabled']=0
            elif body['lifecycle']=='following':values['enabled']=1
        if body.get('remove') is True:values.update(enabled=0,removed=1)
        if values:
            with self.workflow.connection_lock,self.store.transaction() as c:
                stored=c.execute('SELECT revision,rules_json FROM subscriptions WHERE id=?',(sid,)).fetchone()
                revision=stored['revision']
                c.execute('UPDATE subscriptions SET '+','.join(k+'=?' for k in values)+',revision=revision+1 WHERE id=?',(*values.values(),sid))
                if 'rules' in body:c.execute("UPDATE subscription_releases SET status='WAITING',reason='' WHERE subscription_id=? AND status IN ('FILTERED','DUPLICATE')",(sid,))
                before=releases.storage_target(json.loads(stored['rules_json']))
                after=releases.storage_target(rule) if 'rules' in body else before
                self.revise_delivery(c,sid,revision,not values.get('removed') and before==after)
        if values.get('enabled')==0 or values.get('lifecycle') in {'paused','review','completed','archived'}:self._block_aggregate(current)
        elif values.get('enabled')==1 or values.get('lifecycle')=='following':self._unblock_aggregate(current)
        return {'id':sid,'enabled':bool(values.get('enabled',self.store.one('SELECT enabled FROM subscriptions WHERE id=?',(sid,))['enabled'])),'lifecycle':values.get('lifecycle',current.get('lifecycle','following'))}

    def toggle(self,user,sid,enabled):return self.update(user,sid,{'enabled':enabled})

    def bound_rules(self,sub,value):
        rule=releases.rules(value)
        if sub['work_id']:
            scope=self.catalog.tmdb_scope(self.catalog.work(sub['work_id']))
            if scope and scope[0]=='tv':
                if rule['season'] not in (None,scope[2]):raise AppError('FEED_SEASON_MISMATCH','季号与作品不一致')
                rule['season']=scope[2]
        return rule

    def preview(self,user,body,sid=None):
        sub=self.authorize(user,sid) if sid else self.prepare(body);rule=self.bound_rules(sub,body.get('rules',json.loads(sub['rules_json'])));rows=[];memo={}
        for item in self.read(sub)[:100]:
            item=self.identify_bound(item,sub);item,alignment_reason=self.align_item(item,sub,rule);reason=item.get('binding_error') or alignment_reason or releases.admit(item,rule)
            if any(not 0<=n<=9999 for n in releases.normalized_episodes(item['release'],rule)):reason='集号偏移无效'
            if sub['source_kind']=='personal' and not item.get('bangumi_id'):reason='作品未确认'
            prior=self.store.one('SELECT status FROM subscription_releases WHERE subscription_id=? AND item_key=?',(sid,item['key'])) if sid else None
            if not reason:reason,_,_=self.inventory_reason(user,item,sub,rule,memo)
            rows.append({**item,'admitted':not reason,'reason':reason,'previous':prior['status'] if prior else ''})
        rows.sort(key=lambda item:releases.priority(item,rule));seen=set()
        for item in rows:
            keys=self.claim_keys(item,rule)
            duplicate=any(k in seen or self.store.one('SELECT 1 n FROM subscription_claims WHERE user_id=? AND episode_key=?',(sub.get('user_id',user['id']),k)) for k in keys)
            if item['admitted'] and duplicate:item.update(admitted=False,reason='重复剧集')
            if item['admitted']:seen.update(keys)
        return {'items':[{k:v for k,v in i.items() if k in {'key','title','release','admitted','reason','previous','bangumi_id','provider_crosswalk'}} for i in rows],'dry_run':True}

    @staticmethod
    def claim_keys(item,rule):
        destination=releases.storage_target(rule)
        suffix=':'+destination if destination!='cloud' else ''
        if item.get('upgrade'):
            suffix+=':rev'+str(item['release']['revision'])
            if rule.get('quality_target') or rule.get('quality_min_score'):
                quality=tuple(item['release'].get(key,'unknown') for key in ('resolution','codec','profile','subtitle_mode','version'))
                suffix+=':'+':'.join(quality)
        return [key+suffix for key in releases.episode_keys(item,rule)]

    def history(self,user,sid):
        self.authorize(user,sid)
        rows=self.store.all('SELECT payload,status,reason,transfer_id,updated_at FROM subscription_releases WHERE subscription_id=? ORDER BY updated_at DESC LIMIT 100',(sid,))
        return {'items':[{'title':json.loads(r['payload'])['title'],'release':json.loads(r['payload'])['release'],**{k:r[k] for k in ['status','reason','transfer_id','updated_at']}} for r in rows]}

    def decision(self,sid,key,status,reason='',transfer_id=None):
        with self.store.transaction() as c:c.execute('UPDATE subscription_releases SET status=?,reason=?,transfer_id=?,updated_at=? WHERE subscription_id=? AND item_key=?',(status,reason,transfer_id,time.time(),sid,key))

    def maintain_season(self,user,sub,rule,memo):
        if not self.inventory or not sub['work_id'] or not (rule['auto_fill'] or rule['auto_archive']):return False
        now=time.time()
        key='following:season:'+sub['id']
        if self.store.cache_get(key):return False
        context,stock=self.inventory.snapshot(user,sub['work_id'])
        memo[user['id'],sub['work_id']]=(context,stock)
        destination=releases.storage_target(rule)
        if not stock['cloud_verified']:return False
        self.store.cache_set(key,True,1800)
        aired=set(stock['aired_episodes']);expected=set(stock['expected_episodes'])
        if not aired:return False
        owned=self.inventory.owned(stock,destination)
        pending=set(stock['pending'][destination])|set(stock['pending']['cloud'])
        missing=aired-owned-pending
        if missing and rule['auto_fill']:
            emit(self.store,'episodes_missing',context['scope_key']+':'+destination+':'+','.join(map(str,sorted(missing))))
            rows=self.store.all("SELECT item_key,payload FROM subscription_releases WHERE subscription_id=? AND status='BASELINE' ORDER BY first_seen DESC LIMIT 300",(sub['id'],))
            matching=[]
            for row in rows:
                item=self.identify_bound(json.loads(row['payload']),sub);item,reason=self.align_item(item,sub,rule)
                eps=set(releases.normalized_episodes(item['release'],rule))
                if eps and eps<=missing and not (reason or item.get('binding_error') or releases.admit(item,rule)):
                    matching.append((sub['id'],row['item_key']))
            if matching:
                with self.store.transaction() as db:
                    db.executemany("UPDATE subscription_releases SET status='WAITING',reason='' WHERE subscription_id=? AND item_key=? AND status='BASELINE'",matching)
        status=context['work'].get('series_status') or context['work'].get('status')
        scoped_count=context['work'].get('season_episode_count')
        if (rule['auto_archive'] and status=='Ended' and type(scoped_count) is int and scoped_count>0
                and expected==aired==set(range(1,scoped_count+1)) and expected<=owned and not pending
                and not stock.get('pending_tasks')):
            self.update(user,sub['id'],{'lifecycle':'archived'})
            return True
        return False

    def poll(self,sub):
        with self.lock:
            sub=self.store.one('SELECT * FROM subscriptions WHERE id=?',(sub['id'],))
            if not sub or not sub['enabled'] or sub['removed'] or sub.get('lifecycle','following')!='following' or self.settings()['paused'] or self.store.setting('update_maintenance')=='1':return
            try:
                items=self.read(sub);rule=releases.rules(json.loads(sub['rules_json']));now=time.time();new_items=[]
                user=self.store.one('SELECT * FROM users WHERE id=? AND disabled=0',(sub['user_id'],))
                if not user:return
                with self.store.transaction() as c:
                    for item in items:
                        baseline=c.execute('SELECT transfer_id FROM subscription_items WHERE subscription_id=? AND item_key IN (?,?)',(sub['id'],item['key'],item['legacy_key'])).fetchone()
                        if baseline and baseline['transfer_id'] not in ('PENDING',None):continue
                        published=item.get('published_at')
                        # ``0`` is a valid (very old) timestamp.  Testing
                        # truthiness here promoted an old item with an epoch
                        # timestamp to a new download when a feed recovered.
                        before=published is not None and published<sub.get('accept_after',0)
                        inserted=c.execute('INSERT OR IGNORE INTO subscription_releases VALUES(?,?,?,?,?,?,?,?)',(sub['id'],item['key'],json.dumps(item,ensure_ascii=False),'BASELINE' if before else 'WAITING','创建前资源' if before else '',None,now,now))
                        if inserted.rowcount and not before:new_items.append(item)
                memo={}
                if self.maintain_season(user,sub,rule,memo):return
                pending=self.store.all("SELECT * FROM subscription_releases WHERE subscription_id=? AND status IN ('WAITING','ERROR','PENDING') ORDER BY first_seen LIMIT 500",(sub['id'],));candidates=[];first_seen={}
                new_keys={item['key'] for item in new_items}
                for row in pending:
                    item=self.identify_bound(json.loads(row['payload']),sub);item,alignment_reason=self.align_item(item,sub,rule);reason=item.get('binding_error') or alignment_reason or releases.admit(item,rule)
                    if item.get('key'):
                        with self.store.transaction() as c:c.execute('UPDATE subscription_releases SET payload=? WHERE subscription_id=? AND item_key=?',(json.dumps(item,ensure_ascii=False),sub['id'],item['key']))
                    if any(not 0<=n<=9999 for n in releases.normalized_episodes(item['release'],rule)):reason='集号偏移无效'
                    if reason:self.decision(sub['id'],item['key'],'FILTERED',reason);continue
                    if not item.get('bangumi_id') and sub['source_kind']=='personal':self.decision(sub['id'],item['key'],'ERROR','作品未确认');continue
                    if item['key'] in new_keys:
                        emit(self.store,'release_found',f"{item.get('scope_key','')}:{item['key']}")
                    candidates.append(item)
                    for key in self.claim_keys(item,rule):first_seen[key]=min(first_seen.get(key,now),row['first_seen'])
                candidates=[item for item in candidates if all(now-first_seen[key]>=rule['wait_minutes']*60 for key in self.claim_keys(item,rule))]
                candidates.sort(key=lambda item:releases.priority(item,rule))
                for item in candidates:
                    if self.stop_event.is_set() or self.settings()['paused']:return
                    reason,context,snapshot=self.inventory_reason(user,item,sub,rule,memo)
                    keys=self.claim_keys(item,rule)
                    if reason:
                        self.decision(sub['id'],item['key'],'DUPLICATE' if reason in {'已有剧集','正在处理'} else 'ERROR',reason);continue
                    with self.store.transaction() as c:
                        current=c.execute('SELECT enabled,removed,revision FROM subscriptions WHERE id=?',(sub['id'],)).fetchone()
                        if not current or not current['enabled'] or current['removed'] or current['revision']!=sub['revision']:return
                        claims=[c.execute('SELECT * FROM subscription_claims WHERE user_id=? AND episode_key=?',(user['id'],key)).fetchone() for key in keys]
                        if any(r and (r['subscription_id']!=sub['id'] or r['item_key']!=item['key']) for r in claims):duplicate=True
                        else:
                            duplicate=False
                            for key in keys:c.execute('INSERT OR IGNORE INTO subscription_claims VALUES(?,?,?,?,NULL)',(user['id'],key,sub['id'],item['key']))
                    if duplicate:self.decision(sub['id'],item['key'],'DUPLICATE','重复剧集');continue
                    self.decision(sub['id'],item['key'],'PENDING')
                    job=None
                    try:
                        episodes=releases.normalized_episodes(item['release'],rule)
                        destination=releases.storage_target(rule)
                        strm=getattr(self,'strm',None)
                        if destination=='strm':
                            if not strm:raise AppError('STRM_DISABLED','STRM 未启用',409)
                            strm.require_enabled()
                        reuse=self.inventory.reusable(snapshot,episodes,rule) if snapshot and destination!='cloud' and not item.get('upgrade') else None
                        if snapshot and not snapshot['cloud_verified']:raise AppError('INVENTORY_UNAVAILABLE',snapshot['error'] or '库存未确认',409)
                        source=next((s for s in self.sources(sub) if s.key==item.get('source_key')),None)
                        magnet=self.workflow.authorize(user,reuse['transfer_id'])['magnet'] if reuse else item['magnet'] or torrent_magnet(self.feeds.torrent(source,item['torrent']),item['title'])
                        work_id=item.get('work_id') or sub['work_id'] or item['bangumi_id']
                        metadata={'release':item['release'],'rules':rule,'work_id':work_id,'bangumi_id':item['bangumi_id'],'resource_hash':item.get('resource_hash',''),'provider':item.get('provider'),
                                  'action':'upgrade' if item.get('upgrade') else 'complete'}
                        if context:
                            metadata['scope_key']=context['scope_key']
                            metadata['acquisition']={'scope_key':context['scope_key'],'episodes':episodes,'destination':destination,
                                'dedupe':rule['dedupe'],'version':item['release']['version'],'upgrade':bool(item.get('upgrade')),'verified_tasks':list({f['transfer_id'] for f in snapshot['cloud']}|set(snapshot.get('pending_tasks',[])))}
                        job=self.workflow.create(user,magnet,item['title'],work_id,subscription_id=sub['id'],subscription_revision=sub['revision'],naming=metadata)
                        if job is None:return
                        with self.store.transaction() as c:
                            c.execute('INSERT OR REPLACE INTO subscription_items VALUES(?,?,?)',(sub['id'],item['key'],job['id']))
                            c.execute('UPDATE subscription_claims SET transfer_id=? WHERE user_id=? AND subscription_id=? AND item_key=?',(job['id'],user['id'],sub['id'],item['key']))
                            if destination=='strm':
                                strm.put(c,user,job['id'],episodes,following=(sub['id'],sub['revision']))
                            if destination=='vps':
                                old=c.execute('SELECT episodes_json FROM following_downloads WHERE subscription_id=? AND transfer_id=?',(sub['id'],job['id'])).fetchone()
                                combined=sorted(set(episodes)|set(json.loads(old['episodes_json']) if old else []))
                                c.execute('INSERT INTO following_downloads(subscription_id,transfer_id,revision,episodes_json) VALUES(?,?,?,?) ON CONFLICT(subscription_id,transfer_id) DO UPDATE SET episodes_json=excluded.episodes_json,submitted=0,revision=excluded.revision',
                                          (sub['id'],job['id'],sub['revision'],json.dumps(combined)))
                        self.decision(sub['id'],item['key'],'TRANSFERRED','已创建转存',job['id'])
                    except AppError as e:
                        # Claims are the cross-subscription dedupe lock.  Do
                        # not leave an unsubmitted claim behind when a local
                        # provider/storage check fails: that would block an
                        # equivalent resource from another source forever.
                        # If a task exists in or beyond submission, however,
                        # the remote result may be uncertain; retain the lock
                        # and let task reconciliation decide instead.
                        remote_pending=bool(job and job.get('state') in
                                            {'SUBMITTING','SUBMIT_UNKNOWN','CLOUD_DOWNLOADING','WAITING_FILES'})
                        if not e.uncertain and not remote_pending:
                            with self.store.transaction() as c:
                                c.execute('DELETE FROM subscription_claims WHERE user_id=? AND subscription_id=? AND item_key=? AND transfer_id IS NULL',
                                          (user['id'],sub['id'],item['key']))
                        self.decision(sub['id'],item['key'],'ERROR',e.message)
                with self.store.transaction() as c:c.execute('UPDATE subscriptions SET last_polled=?,last_error=NULL WHERE id=?',(time.time(),sub['id']))
                try:report_health(self.store,'rss_failed',sub['id'],True)
                except Exception:pass
            except AppError as e:
                self.store.log('warning','rss','WORKER_FAILED',code=e.code)
                with self.store.transaction() as c:c.execute('UPDATE subscriptions SET last_polled=?,last_error=? WHERE id=?',(time.time(),e.message,sub['id']))
                try:report_health(self.store,'rss_failed',sub['id'],False)
                except Exception:pass

    def enqueue_downloads(self,library):
        if self.settings()['paused'] or self.store.setting('update_maintenance')=='1':return
        with self.lock:
            pending=self.store.all("""SELECT d.subscription_id,d.transfer_id,d.revision,d.episodes_json,u.id,u.is_admin,s.work_id
                FROM following_downloads d JOIN subscriptions s ON s.id=d.subscription_id
                JOIN transfers t ON t.id=d.transfer_id JOIN users u ON u.id=s.user_id
                LEFT JOIN transfer_naming n ON n.transfer_id=t.id
                WHERE d.submitted=0 AND d.next_retry<=? AND s.enabled=1 AND s.removed=0 AND s.revision=d.revision
                AND t.state='FILES_READY' AND u.disabled=0 AND (n.auto_rename IS NOT 1 OR n.status!='PENDING')
                ORDER BY d.rowid LIMIT 10""",(time.time(),))
            for row in pending:
                if self.settings()['paused']:return
                layout=getattr(self.workflow,'layout',None)
                if layout and not layout.ready(row['transfer_id']):continue
                sub=self.store.one('SELECT enabled,removed,revision FROM subscriptions WHERE id=?',(row['subscription_id'],))
                if not sub or not sub['enabled'] or sub['removed'] or sub['revision']!=row['revision']:continue
                try:
                    selection={};episodes=set(json.loads(row['episodes_json']))
                    if episodes and self.inventory:
                        ident=row['work_id'] or self.workflow.authorize({'id':row['id'],'is_admin':row['is_admin']},row['transfer_id'])['work_id']
                        _,snapshot=self.inventory.snapshot({'id':row['id'],'is_admin':row['is_admin']},ident)
                        selection={'file_ids':[file['file_id'] for file in snapshot['cloud'] if file['transfer_id']==row['transfer_id'] and episodes.intersection(file['episodes'])]}
                        if not selection['file_ids']:raise AppError('FILES_NOT_READY','等待文件核对',409)
                    queued=library.enqueue({'id':row['id'],'is_admin':row['is_admin']},row['transfer_id'],selection,
                                           following=(row['subscription_id'],row['revision']))
                except AppError:
                    with self.store.transaction() as c:c.execute('UPDATE following_downloads SET next_retry=? WHERE subscription_id=? AND transfer_id=?',
                              (time.time()+60,row['subscription_id'],row['transfer_id']))
                else:
                    if queued is None:continue
                    with self.store.transaction() as c:c.execute('UPDATE following_downloads SET submitted=1 WHERE subscription_id=? AND transfer_id=?',
                              (row['subscription_id'],row['transfer_id']))

    def tick(self):
        settings=self.settings()
        if settings['paused'] or self.store.setting('update_maintenance')=='1':return
        if settings['connection_ready']:
            for sub in self.store.all("SELECT * FROM subscriptions WHERE enabled=1 AND removed=0 AND lifecycle='following' AND last_polled<? ORDER BY last_polled LIMIT 5",(time.time()-settings['interval_seconds'],)):self.poll(sub)
        for aggregate in self.store.all('SELECT * FROM aggregate_feeds WHERE enabled=1 AND last_polled<? ORDER BY last_polled LIMIT 2',(time.time()-settings['interval_seconds'],)):
            owner=self.store.one('SELECT * FROM users WHERE id=? AND disabled=0',(aggregate['user_id'],))
            if owner:
                try:
                    discovery=self.aggregate_discover(owner,aggregate['id'])
                    latest=self.store.one('SELECT enabled,auto_confirm FROM aggregate_feeds WHERE id=?',(aggregate['id'],))
                    if latest and latest['enabled'] and latest['auto_confirm']:
                        approved=[row['item_key'] for row in discovery['candidates'] if row['status']=='pending'][:10]
                        if approved:self.aggregate_confirm(owner,aggregate['id'],approved)
                    report_health(self.store,'rss_failed',aggregate['id'],True)
                except AppError as error:
                    with self.store.transaction() as c:c.execute('UPDATE aggregate_feeds SET last_polled=?,last_error=? WHERE id=?',(time.time(),error.message,aggregate['id']))
                    report_health(self.store,'rss_failed',aggregate['id'],False)

    def discover_groups(self):
        if not self.config.catalog_auto_update:return
        prior=self.store.one("SELECT * FROM catalog_sync WHERE key='group-discovery'")
        if prior and prior['next_due']>time.time():return
        works=sorted(self.catalog.all_works(),key=lambda w:int(w.get('year') or 0),reverse=True);done=set()
        for work in works:
            if self.stop_event.is_set() or len(done)>=3:break
            bid=str(work.get('mikan_id') or '')
            if not bid.isdigit() or bid in done:continue
            checked=self.store.one('SELECT next_due FROM catalog_sync WHERE key=?',('group:'+bid,))
            if checked and checked['next_due']>time.time():continue
            done.add(bid)
            try:
                detail=self.catalog.mikan_detail(bid)
                self.catalog.sync_result('group:'+bid,{'groups':detail['subgroupsCount']},3600 if int(work.get('year') or 0)>=self.catalog.current()['year']-1 else 7*86400)
            except AppError:self.catalog.sync_result('group:'+bid,{'status':'retry'},86400,True)
        self.catalog.sync_result('group-discovery',{'checked':len(done)},900)

    def start(self):
        if self.worker:return
        def run():
            while not self.stop_event.is_set():
                try:self.tick();self.discover_groups()
                except Exception:pass
                self.stop_event.wait(5)
        self.worker=threading.Thread(target=run,name='rss-following',daemon=True);self.worker.start()

    def close(self):
        self.stop_event.set()
        if self.worker:self.worker.join(timeout=25)
