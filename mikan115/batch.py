"""Select and queue Mikan releases using exact source IDs."""
import hashlib
import json
import re
import time
import urllib.parse

from . import releases
from .errors import AppError
from .planning_cache import PlanningCache
from .torrent import torrent_magnet
from .workflow import normalize_magnet


class Batch:
    def __init__(self, catalog, workflow, library,inventory=None):
        self.catalog = catalog
        self.workflow = workflow
        self.library = library
        self.inventory=inventory
        self.preview_inventory=PlanningCache(limit=72)

    @staticmethod
    def source_id(value):
        if not isinstance(value, (str, int)) or isinstance(value, bool) or not re.fullmatch('[0-9]{1,12}', str(value)):
            raise AppError('INVALID_SOURCE', '请选择蜜柑作品')
        return str(value)

    @staticmethod
    def work_id(value):
        if not isinstance(value,str) or not re.fullmatch(r'[\w:~.-]{1,100}',value):
            raise AppError('WORK_REQUIRED','请先选择作品')
        return value

    def candidates(self, bid):
        result = self.catalog.resources(bid, bid)
        return self.candidates_from_groups(result.get('groups', []))

    @staticmethod
    def candidates_from_groups(groups):
        for group in groups:
            for resource in group.get('resources', []):
                key = str(resource.get('resourceHash') or '').lower()
                if re.fullmatch('[a-f0-9]{40}', key):
                    yield {'key': key, 'title': resource['title'], 'resource': resource,
                           'release': resource.get('release') or releases.parse(resource['title'], group['subgroupId'], group['subgroupName'])}

    def magnet(self, item):
        resource = item['resource']
        if resource.get('magnetUrl'):
            return normalize_magnet(resource['magnetUrl'])
        source = urllib.parse.urlsplit(resource.get('torrentUrl') or '')
        if not re.fullmatch(r'/Download/[^/?#]+(?:/[^/?#]+)*\.torrent', source.path):
            raise AppError('MAGNET_UNAVAILABLE', '资源缺少磁力链接', 409)
        return normalize_magnet(torrent_magnet(self.catalog.fetch(source.path, binary=True), item['title']))

    def queue(self, user, bid, items, rule,*,destination='cloud',action='complete',context=None,snapshot=None):
        if destination=='strm':self.strm.require_enabled()
        work=context['work'] if context else self.catalog.work(bid)
        scope=self.catalog.tmdb_scope(work)
        if scope and scope[0]=='tv' and scope[2] is not None:
            if rule['season'] not in (None,scope[2]):raise AppError('LIBRARY_SEASON_MISMATCH','季号与当前作品不一致',409)
            rule={**rule,'season':scope[2]}
        if self.inventory and context is None:context,snapshot=self.inventory.snapshot(user,bid)
        prepared = []
        for item in items:
            reusable=self.inventory.reusable(snapshot,releases.normalized_episodes(item['release'],rule),rule) if self.inventory and destination!='cloud' and action!='upgrade' else None
            if reusable:
                existing=self.workflow.authorize(user,reusable['transfer_id'])
                prepared.append((existing['magnet'],{**item,'reusable':reusable}));continue
            resolved = dict(self.magnet(source) for source in item['sources'])
            if len(resolved) != 1:
                raise AppError('RESOURCE_CONFLICT', '资源来源不一致，请重新选择', 409)
            if item['resource'].get('infohash') and item['resource']['infohash'] not in resolved:
                raise AppError('RESOURCE_CONFLICT','资源标识已变化，请重新选择',409)
            prepared.append((next(iter(resolved.values())), item))
        tasks = {}
        downloads=[]
        with self.workflow.connection_lock:
            for magnet, item in prepared:
                release=dict(item['release'])
                sources=[{'group_id':source['release']['group_id'],'group':source['release']['group']}
                         for source in item['sources']]
                if len({source['group_id'] for source in sources})>1 and not rule['group_ids']:
                    release.update(group_id='',group='')
                metadata = {'release':release,'sources':sources,'rules':rule,'work_id':bid,
                            'bangumi_id':(context or {}).get('mikan_id') or (bid if str(bid).isdigit() else ''),
                            'resource_hash':item['resource'].get('mikan_reference') or item['key']}
                if context:
                    metadata['scope_key']=context['scope_key'];metadata['action']=action
                    metadata['acquisition']={'scope_key':context['scope_key'],'episodes':releases.normalized_episodes(release,rule),
                        'destination':destination,'dedupe':'hash' if action=='manual' else rule['dedupe'],'version':release.get('version','unknown'),
                        'upgrade':action=='upgrade','verified_tasks':list({f['transfer_id'] for f in (snapshot or {}).get('cloud',[])}|set((snapshot or {}).get('pending_tasks',[])))}
                reusable=item.get('reusable')
                if reusable:
                    existing=self.workflow.authorize(user,reusable['transfer_id']);magnet=existing['magnet']
                task = self.workflow.create(user, magnet, item['title'], bid, enqueue_only=True, naming=metadata)
                tasks[task['id']] = task
                if destination=='strm':
                    downloads.append(self.strm.request(user,task['id'],releases.normalized_episodes(release,rule)))
                if destination=='vps':
                    if reusable:
                        eps=set(releases.normalized_episodes(release,rule))
                        ids=[f['file_id'] for f in snapshot['cloud'] if f['transfer_id']==task['id'] and eps.intersection(f['episodes'])]
                        downloads.append(self.library.request(user,task['id'],{'file_ids':ids}))
                    else:downloads.append(self.library.request(user,task['id']))
        return {'success': True, 'tasks': list(tasks.values()),'downloads':downloads,'destination':destination}

    @staticmethod
    def grouped(candidates):
        grouped = {}
        for item in candidates:
            if item['key'] in grouped:
                grouped[item['key']]['sources'].append(item)
                continue
            grouped[item['key']] = {**item, 'sources': [item]}
        return grouped

    @staticmethod
    def release_ids(keys):
        if not isinstance(keys, list) or not 1 <= len(keys) <= 500 or any(
                not isinstance(key, str) or not re.fullmatch('[a-f0-9]{40}', key) for key in keys):
            raise AppError('INVALID_RELEASES', '请选择要转存的资源')
        return list(dict.fromkeys(keys))

    def selected(self, user, bid, keys, rules=None,*,destination='cloud'):
        bid = self.source_id(bid)
        keys=self.release_ids(keys)
        rule=releases.rules(rules)
        candidates = self.grouped(self.candidates(bid))
        chosen = []
        for key in keys:
            item = candidates.get(key)
            if not item:
                raise AppError('RESOURCE_NOT_FOUND', '资源已变化，请重新选择', 409)
            admitted=[source for source in item['sources'] if not releases.admit(source,{**rule,'allow_batches':True})]
            if not admitted:raise AppError('RESOURCE_FILTER_MISMATCH','所选资源不符合当前筛选，请重新选择',409)
            preferred=min(admitted,key=lambda source:releases.priority(source,rule))
            chosen.append({**preferred,'sources':item['sources']})
        return self.queue(user, bid, chosen, rule,destination=destination)

    @staticmethod
    def inventory_key(user, work_id, season=None):
        return user['id'],bool(user.get('is_admin')),work_id,season

    def resource_inventory(self,user,work_id,*,refresh=False,episode=None,season=None,episode_id=None):
        work_id=self.work_id(work_id)
        started=time.perf_counter()
        scoped_context=None
        if any(value is not None for value in (episode,season,episode_id)):
            work=self.catalog.local_work(work_id) or self.catalog.work(work_id,include_episodes=False)
            base=self.inventory.context(work_id,work=work)
            selection=self.resource_finder.episode_selection(base['work'],episode,season,episode_id)
            if selection.season is not None and selection.season!=base['season']:
                scoped_context=self.inventory.season_context(base,selection.season)
        scoped=bool(scoped_context)
        options={'context':scoped_context} if scoped else {}
        key=self.inventory_key(user,work_id,scoped_context['season'] if scoped else None)
        (context,snapshot),state=self.preview_inventory.get(key,
            lambda:self.inventory.snapshot(user,work_id,refresh=refresh,**options),ttl=25,stale=90,refresh=refresh)
        return {'scope_key':context['scope_key'],'season':context['season'],
                'owned':{target:sorted(self.inventory.owned(snapshot,target)) for target in releases.STORAGE_TARGETS},
                'pending':snapshot['pending'],'pending_hashes':snapshot.get('pending_hashes',{}),
                'verified':snapshot['cloud_verified'],'error':snapshot['error'],
                'strm_enabled':bool(self.workflow.store.setting('strm_origin','')),'cache':state,
                'timing_ms':{'inventory':round((time.perf_counter()-started)*1000,2)}}

    def acquire_resources(self,user,body):
        """Queue only the releases explicitly selected from a source page."""
        if set(body)-{'work_id','provider','page','query','group','destination','release_ids','episode','season','episode_id'}:
            raise AppError('INVALID_RELEASES','资源选择无效')
        ident=self.work_id(body.get('work_id'))
        wanted=self.release_ids(body.get('release_ids'))
        provider=body.get('provider')
        page,query=self.resource_finder.params(provider,body.get('page',1),body.get('query',''))
        group=body.get('group','')
        if not isinstance(group,str) or (group and not re.fullmatch(r'\d{1,12}',group)):
            raise AppError('INVALID_SOURCE','字幕组标识无效')
        destination=body.get('destination')
        if destination not in releases.STORAGE_TARGETS:
            raise AppError('INVALID_DESTINATION','请选择保存位置')
        if destination=='strm':self.strm.require_enabled()
        work=self.catalog.local_work(ident) or self.catalog.work(ident,include_episodes=False)
        mikan_id=work.get('mikan_id') or work.get('mikanBangumiId')
        coordinates=(body.get('episode'),body.get('season'),body.get('episode_id'))
        selection=self.resource_finder.episode_selection(work,*coordinates)
        candidates,_,_,_,_=self.resource_finder.workset(work,mikan_id,provider,page,query,group=group,recheck=True,
                                                       selection=selection)
        grouped=self.grouped(candidates)
        if any(key not in grouped for key in wanted):
            raise AppError('RESOURCE_NOT_FOUND','资源已变化，请刷新资源',409)
        with self.workflow.connection_lock:
            original=self.inventory.context(ident)
            if str(original['mikan_id'] or '')!=str(mikan_id or '') or (
                self.catalog.browse_subject(original['work'])!=self.catalog.browse_subject(work)
                or self.catalog.tmdb_scope(original['work'])!=self.catalog.tmdb_scope(work)):
                raise AppError('WORK_SOURCE_MISMATCH','作品关联已变化，请刷新资源',409)
            if selection!=self.resource_finder.episode_selection(original['work'],*coordinates):
                raise AppError('INVALID_RESOURCE_EPISODE','剧集关联已变化，请刷新详情',409)
            scoped=bool(selection and selection.season is not None and selection.season!=original['season'])
            checked=self.inventory.season_context(original,selection.season) if scoped else original
            context,snapshot=self.inventory.snapshot(user,ident,refresh=True,context=checked)
            if not snapshot['cloud_verified']:
                raise AppError('INVENTORY_UNAVAILABLE',snapshot['error'] or '库存核对失败，请重试',409)
            rule=releases.rules({'season':context['season'],'allow_batches':True})
            owned=self.inventory.owned(snapshot,destination)
            hashes={value for file in snapshot[destination] for value in (file['infohash'],file.get('resource_hash')) if value}
            pending=set(snapshot['pending_hashes'][destination])
            chosen=[];skipped=[]
            for key in wanted:
                item=grouped[key]
                if item['resource'].get('episode_review_required'):
                    raise AppError('EPISODE_ALIGNMENT_REVIEW','合集集号待核对，请选择其他资源',409)
                if selection and len({tuple(row['resource'].get('inventory_episodes') or []) for row in item['sources']})!=1:
                    raise AppError('RESOURCE_CONFLICT','所选来源的集号不一致，请分别核对',409)
                reason=releases.admit(item,rule)
                if reason:
                    raise AppError('RESOURCE_FILTER_MISMATCH','所选资源'+reason+'，请重新选择',409)
                episodes={n for n in releases.normalized_episodes(item['release'],rule) if 0<n<=9999}
                if episodes&owned or key in hashes:
                    skipped.append({'release_id':key,'reason':'owned'});continue
                if key in pending:
                    skipped.append({'release_id':key,'reason':'pending'});continue
                chosen.append(item)
                pending.add(key)
            if chosen:
                result=self.queue(user,ident,chosen,rule,destination=destination,action='manual',context=context,snapshot=snapshot)
                self.preview_inventory.discard(self.inventory_key(user,ident,context['season'] if scoped else None))
            else:result={'success':True,'tasks':[],'downloads':[],'destination':destination}
        return {**result,'skipped':skipped}

    def action(self, user, body):
        if set(body)-{'mikan_id','action','rules','digest','release_ids','destination','refresh'}:
            raise AppError('INVALID_LIBRARY_ACTION','操作参数无效')
        bid=self.source_id(body.get('mikan_id'));action=body.get('action')
        destination=body.get('destination','cloud')
        if action not in {'missing','complete','upgrade'}:raise AppError('INVALID_LIBRARY_ACTION','请选择收集方式')
        if destination not in releases.STORAGE_TARGETS:raise AppError('INVALID_DESTINATION','请选择保存位置')
        rule=releases.rules(body.get('rules'));rule['allow_batches']=True
        if action=='upgrade' and not any(rule[k] for k in ('group_ids','versions','resolutions','codecs','subtitle_modes')) and not rule.get('quality_min_score') and not rule.get('quality_target'):
            raise AppError('UPGRADE_PREFERENCE_REQUIRED','请选择字幕组、分辨率或字幕')
        selected=(set(self.release_ids(body['release_ids'])) if body['release_ids'] else set()) if 'release_ids' in body else None
        context,snapshot=self.inventory.snapshot(user,bid,refresh=body.get('refresh') is True or 'digest' in body)
        if context['season'] is not None:
            if rule['season'] not in (None,context['season']):raise AppError('LIBRARY_SEASON_MISMATCH','季号与当前作品不一致',409)
            rule['season']=context['season']
        available=list(self.candidates(bid));all_keys={item['key'] for item in available}
        if selected and not selected<=all_keys:raise AppError('RESOURCE_NOT_FOUND','资源已变化，请刷新',409)
        owned=self.inventory.owned(snapshot,destination);pending=set(snapshot['pending'][destination])
        known=set(snapshot['aired_episodes']) if snapshot['expected_episodes'] else {e for item in available for e in releases.normalized_episodes(item['release'],rule) if 0<e<=9999}
        targets=(known-owned-pending) if action=='missing' else owned if action=='upgrade' else None
        owned_hashes={value for file in snapshot[destination] for value in (file['infohash'],file.get('resource_hash')) if value}
        eligible=[];groups={};excluded={};unknown=0
        for item in available:
            episodes=set(releases.normalized_episodes(item['release'],rule));reason=releases.admit(item,rule)
            if not episodes or any(e<=0 or e>9999 for e in episodes):reason=reason or '集号未确认';unknown+=not bool(episodes)
            if not reason and action!='upgrade' and episodes&(owned|pending):reason='已有剧集' if episodes&owned else '正在处理'
            if not reason and targets is not None and not episodes&targets:reason='无需处理'
            if not reason and action=='upgrade':
                if episodes&pending:reason='正在处理'
                elif not episodes<=owned:reason='无需升级'
                elif rule.get('quality_min_score') or rule.get('quality_target'):
                    matching=[file for file in snapshot[destination] if episodes.intersection(file['episodes'])]
                    upgrade_rule={**rule,'revision_upgrade':True}
                    if not matching or not all(releases.upgrade_allowed(item['release'],file.get('release') or {},upgrade_rule) for file in matching):reason='质量未提升'
                elif item['key'] in owned_hashes:reason='已有相同版本'
            if reason:
                excluded[reason]=excluded.get(reason,0)+1;continue
            item={**item,'episodes':episodes,'upgrade':action=='upgrade'};eligible.append(item)
            release=item['release'];gid=release['group_id']
            group=groups.setdefault(gid,{'subgroupId':gid,'subgroupName':release['group'] or '未标注字幕组','resources':[]})
            group['resources'].append({**item['resource'],'release':release,'episodes':sorted(episodes)})
        for group in groups.values():group['episode_count']=len({e for r in group['resources'] for e in r['episodes']})
        considered=[item for item in eligible if selected is None or item['key'] in selected]
        chosen=[];uncovered=set().union(*(item['episodes'] for item in considered)) if considered else set()
        # Select one permitted release per episode; a batch may only cover unowned episodes.
        grouped=self.grouped(available)
        for item in sorted(considered,key=lambda it:releases.priority(it,rule)):
            if not item['episodes']&uncovered:continue
            chosen.append({**item,'sources':grouped[item['key']]['sources']});uncovered-=item['episodes']
        items=[{'release_id':item['key'],'title':item['title'],'episodes':sorted(item['episodes'])} for item in chosen]
        canonical=[user['id'],bid,action,destination,rule,items,snapshot['digest'],sorted(selected) if selected is not None else None]
        digest=hashlib.sha256(json.dumps(canonical,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        if 'digest' in body:
            if not snapshot['cloud_verified']:raise AppError('INVENTORY_UNAVAILABLE',snapshot['error'] or '库存未确认，请刷新',409)
            if digest!=body['digest']:raise AppError('LIBRARY_PLAN_CHANGED','库存或资源已变化，请重新确认',409)
            return self.queue(user,bid,chosen,rule,destination=destination,action=action,context=context,snapshot=snapshot)
        return {'items':items,'groups':list(groups.values()),'digest':digest,'destination':destination,'action':action,
                'scope_key':context['scope_key'],'owned_episodes':sorted(owned),'pending_episodes':sorted(pending),
                'missing_episodes':sorted(known-owned-pending),'available_episodes':sorted({e for item in eligible for e in item['episodes']}),
                'selected_episodes':sorted({e for item in chosen for e in item['episodes']}),
                'inventory_verified':snapshot['cloud_verified'],'inventory_error':snapshot['error'],'excluded':excluded,'unknown_resources':unknown,
                'strm_enabled':bool(self.workflow.store.setting('strm_origin',''))}
