import json
from pathlib import Path
from urllib.request import build_opener
from mikan115 import releases
from mikan115.errors import AppError
from tests.mock_services import PAYLOAD
from tests.test_workflow import Harness


class InventoryActions(Harness):
    def setUp(self):
        super().setUp();self.bind()
        self.work={'id':'work-236','mikan_id':'236','title':'动画','series_title':'动画','tmdb_id':77,'tmdb_season':1,
                   'tmdb_mapping':{'status':'linked','type':'tv','id':77,'season':1},
                   'episodes':[{'season_number':1,'episode_number':n,'air_date':'2020-01-01'} for n in range(1,43)]}
        self.catalog.work=lambda *args,**kwargs:dict(self.work)
        def row(letter,ep):return {'resourceHash':letter*40,'title':f'[FSD] 动画 - {ep:02d} [1080p][简日]',
                                  'magnetUrl':'magnet:?xt=urn:btih:'+letter*40}
        self.catalog.resources=lambda *args,**kwargs:{'bangumi_id':'236','groups':[
            {'subgroupId':'7','subgroupName':'FSD','resources':[row('b',41),row('c',42)]}]}
        self.app.sonarr.verify=lambda *args:None;self.app.sonarr.status=lambda:{'configured':False}

    def own42(self):
        tid=self.app.workflow.create(self.user,'magnet:?xt=urn:btih:'+'a'*40,'[FSD] 动画 - 42 [1080p][简日]','236',
            naming={'work_id':'236','bangumi_id':'236','release':releases.parse('[FSD] 动画 - 42 [1080p][简日]','7','FSD'),
                    'rules':releases.rules({'season':1})},enqueue_only=True)['id']
        self.app.workflow.tick();task=self.store.one('SELECT * FROM transfers WHERE id=?',(tid,));self.state.complete()
        self.state.files[task['task_cid']][0]['name']='file.S01E42.mp4'
        self.app.workflow.poll(tid,True);self.app.organizer.tick();self.app.layout.tick()
        return tid

    def body(self,destination='cloud',action='missing'):
        return {'mikan_id':'236','action':action,'destination':destination,'rules':{'resolutions':['1080p']}}

    def test_cloud_missing_hides_owned_episode42_without_any_vps_download(self):
        self.own42();plan=self.app.batch.action(self.user,self.body())
        self.assertEqual(plan['owned_episodes'],[42])
        self.assertNotIn(42,plan['missing_episodes'])
        self.assertEqual(plan['groups'][0]['episode_count'],1)
        self.assertEqual([r['episodes'] for r in plan['groups'][0]['resources']],[[41]])
        self.assertEqual([r['episodes'] for r in plan['items']],[[41]])
        self.assertEqual(self.store.all('SELECT * FROM library_tasks'),[])

    def test_detail_inventory_is_private_and_uses_the_read_only_verified_cache(self):
        self.own42()
        self.app.batch.action(self.user,self.body())
        self.catalog.local_work=lambda ident:dict(self.work) if ident=='236' else None
        route='/api/catalog/inventory?work_id=236'
        self.assertEqual(self.request('GET',route,client=build_opener())[0],401)
        self.app.workflow.scope=lambda *args,**kwargs:self.fail('read-only inventory must not access 115')
        status,payload,_=self.request('GET',route)
        self.assertEqual(status,200)
        self.assertTrue(payload['verified'])
        self.assertEqual(payload['owned'],{'cloud':[42],'vps':[],'strm':[]})
        self.assertEqual(set(payload),{'work_id','verified','owned','expected_episodes','aired_episodes','pending'})
        batch='/api/catalog/inventory?ids=236,missing,236'
        self.assertEqual(self.request('GET',batch,client=build_opener())[0],401)
        status,result,_=self.request('GET',batch)
        self.assertEqual((status,result),(200,{'items':[payload]}))
        self.assertEqual(self.request('GET','/api/catalog/inventory?ids='+','.join(['236']*51))[0],400)

    def test_first_collection_missing_can_find_releases_before_local_library_exists(self):
        plan=self.app.batch.action(self.user,self.body())
        self.assertEqual(plan['owned_episodes'],[])
        self.assertEqual(plan['selected_episodes'],[41,42])
        self.assertEqual(len(plan['missing_episodes']),42)

    def test_missing_and_complete_have_distinct_airdate_behavior_and_skip_pending(self):
        self.work['episodes'].append({'season_number':1,'episode_number':43,'air_date':'2099-01-01'})
        resources=self.catalog.resources('236')['groups'][0]['resources']
        resources.append({'resourceHash':'d'*40,'title':'动画 - 43 [1080p][简日]','magnetUrl':'magnet:?xt=urn:btih:'+'d'*40})
        self.catalog.resources=lambda *args,**kwargs:{'groups':[{'subgroupId':'7','subgroupName':'FSD','resources':resources}]}
        self.assertEqual(self.app.batch.action(self.user,self.body())['selected_episodes'],[41,42])
        self.assertEqual(self.app.batch.action(self.user,self.body(action='complete'))['selected_episodes'],[41,42,43])
        body={**self.body(),'release_ids':['b'*40]};plan=self.app.batch.action(self.user,body)
        self.app.batch.action(self.user,{**body,'digest':plan['digest']})
        self.assertEqual(self.app.batch.action(self.user,self.body())['selected_episodes'],[42])

    def test_same_hash_cannot_rebind_a_different_confirmed_work(self):
        self.own42();other={**self.work,'id':'other','tmdb_id':88,'tmdb_mapping':{'status':'linked','id':88,'type':'tv','season':1}}
        original=self.catalog.work
        self.catalog.work=lambda ident:dict(other) if ident=='other' else original(ident)
        with self.assertRaises(AppError) as error:self.app.workflow.create(self.user,'magnet:?xt=urn:btih:'+'a'*40,'Other - 42','other',
            naming={'work_id':'other','rules':releases.rules(),'release':releases.parse('Other - 42')})
        self.assertEqual(error.exception.code,'RESOURCE_WORK_CONFLICT')
        self.assertEqual(self.state.submit_count,1)

    def test_vps_mode_reuses_owned_cloud_file_without_a_second_transfer(self):
        tid=self.own42();body={**self.body('vps'),'release_ids':['c'*40]}
        plan=self.app.batch.action(self.user,body)
        self.assertEqual(plan['owned_episodes'],[])
        result=self.app.batch.action(self.user,{**body,'digest':plan['digest']})
        self.assertEqual(result['tasks'][0]['id'],tid)
        self.assertEqual(self.state.submit_count,1)
        self.app.library.tick()
        local=self.store.one('SELECT target_path FROM library_items')
        self.assertEqual(Path(local['target_path']).read_bytes(),PAYLOAD)
        self.assertIn('anime',Path(local['target_path']).parts)
        plan=self.app.batch.action(self.user,self.body('vps'))
        self.assertEqual(plan['owned_episodes'],[42])
        self.assertEqual(plan['selected_episodes'],[41])

    def test_empty_selection_means_no_jobs_and_changed_inventory_invalidates_confirmation(self):
        body={**self.body(),'release_ids':[]};plan=self.app.batch.action(self.user,body)
        self.assertEqual(plan['items'],[])
        initial=self.app.batch.action(self.user,self.body())
        self.own42()
        with self.assertRaises(AppError) as failure:self.app.batch.action(self.user,{**self.body(),'digest':initial['digest']})
        self.assertEqual(failure.exception.code,'LIBRARY_PLAN_CHANGED')

    def test_only_existing_episodes_are_offered_for_upgrade_and_original_is_kept(self):
        self.own42();body=self.body(action='upgrade');plan=self.app.batch.action(self.user,body)
        self.assertEqual(plan['selected_episodes'],[42])
        result=self.app.batch.action(self.user,{**body,'digest':plan['digest']})
        self.app.workflow.tick();tid=result['tasks'][0]['id'];task=self.store.one('SELECT * FROM transfers WHERE id=?',(tid,))
        self.state.complete(task['alist_task_id']);self.state.files[task['task_cid']][0]['name']='file.S01E42.mp4'
        self.app.workflow.poll(tid,True);self.app.organizer.tick();self.app.layout.tick()
        self.assertEqual(len(self.store.all('SELECT * FROM cloud_outputs')),2)
        self.assertIn('版本',self.store.one('SELECT name FROM transfer_files WHERE transfer_id=?',(tid,))['name'])

    def test_quality_upgrade_plan_rejects_same_quality_revision_one(self):
        self.own42()
        body={**self.body(action='upgrade'),'rules':{'resolutions':['1080p'],'quality_target':{'resolution':'1080p'}}}
        plan=self.app.batch.action(self.user,body)
        self.assertEqual(plan['selected_episodes'],[])
        self.assertIn('质量未提升',plan['excluded'])

    def direct_body(self,selected,destination='cloud'):
        groups=self.catalog.resources('236')['groups']
        self.catalog.mikan_resource_snapshot=lambda *args,**kwargs:(groups,groups,'fresh')
        return {'work_id':'236','provider':'mikan','release_ids':selected,'destination':destination}

    def test_manual_selection_is_authenticated_and_never_expands_empty_or_changed_ids(self):
        endpoint='/api/resource-acquisitions'
        body=self.direct_body([])
        self.assertEqual(self.request('POST',endpoint,body,csrf=False)[0],403)
        self.assertEqual(self.request('POST',endpoint,body)[0],400)
        body['release_ids']=['f'*40]
        self.assertEqual(self.request('POST',endpoint,body)[1]['code'],'RESOURCE_NOT_FOUND')
        self.assertEqual(self.store.all('SELECT * FROM transfers'),[])

    def test_manual_submission_rechecks_and_skips_owned_and_pending(self):
        self.own42()
        endpoint='/api/resource-acquisitions'
        body=self.direct_body(['b'*40,'c'*40])
        status,inv,_=self.request('GET','/api/resource-inventory?work_id=236')
        self.assertEqual(status,200,inv)
        self.assertEqual(inv['owned']['cloud'],[42])
        self.assertEqual(self.request('GET','/api/resource-inventory?work_id=236',client=build_opener())[0],401)
        status,result,_=self.request('POST',endpoint,body)
        self.assertEqual(status,202,result)
        self.assertEqual(len(result['tasks']),1)
        self.assertEqual(result['skipped'],[{'release_id':'c'*40,'reason':'owned'}])
        status,repeated,_=self.request('POST',endpoint,body)
        self.assertEqual(status,202,repeated)
        self.assertEqual(repeated['tasks'],[])
        self.assertEqual({item['reason'] for item in repeated['skipped']},{'owned','pending'})
        self.assertEqual(self.state.submit_count,1)

    def alternate41(self):
        groups=self.catalog.resources('236')['groups']
        groups.append({'subgroupId':'8','subgroupName':'Other','resources':[
            {'resourceHash':'d'*40,'title':'[Other] 动画 - 41 [1080p][简日]',
             'magnetUrl':'magnet:?xt=urn:btih:'+'d'*40}]})
        self.catalog.resources=lambda *args,**kwargs:{'groups':groups}

    def test_manual_same_episode_different_groups_remain_independent_and_hashes_dedupe(self):
        self.alternate41()
        body=self.direct_body(['b'*40,'d'*40,'b'*40])
        result=self.app.batch.acquire_resources(self.user,body)
        self.assertEqual(len(result['tasks']),2)
        self.assertEqual(result['skipped'],[])
        self.assertEqual({task['infohash'] for task in result['tasks']},{'b'*40,'d'*40})
        self.assertEqual({task['state'] for task in result['tasks']},{'NEW'})
        claims=self.store.all('SELECT variant FROM acquisition_claims')
        self.assertEqual({row['variant'] for row in claims},{'hash:'+'b'*40,'hash:'+'d'*40})
        repeated=self.app.batch.acquire_resources(self.user,body)
        self.assertEqual(repeated['tasks'],[])
        self.assertEqual(repeated['skipped'],[
            {'release_id':'b'*40,'reason':'pending'},{'release_id':'d'*40,'reason':'pending'}])
        self.assertEqual(len(self.store.all('SELECT * FROM transfers')),2)
        self.assertEqual(self.state.submit_count,0)

    def test_manual_can_choose_another_group_while_automatic_episode_claim_is_pending(self):
        self.alternate41()
        body={**self.body(),'release_ids':['b'*40]}
        plan=self.app.batch.action(self.user,body)
        first=self.app.batch.action(self.user,{**body,'digest':plan['digest']})['tasks'][0]
        status,inventory,_=self.request('GET','/api/resource-inventory?work_id=236')
        self.assertEqual(status,200,inventory)
        self.assertEqual(inventory['pending']['cloud'],[41])
        self.assertEqual(inventory['pending_hashes'],{'cloud':['b'*40],'vps':[],'strm':[]})
        result=self.app.batch.acquire_resources(self.user,self.direct_body(['d'*40]))
        self.assertEqual(result['skipped'],[])
        self.assertEqual(len(result['tasks']),1)
        self.assertNotEqual(result['tasks'][0]['id'],first['id'])
        # Automatic missing/complete still exclude the pending episode across groups.
        for action in ('missing','complete'):
            plan=self.app.batch.action(self.user,self.body(action=action))
            self.assertEqual(plan['selected_episodes'],[42])
        self.assertEqual(self.state.submit_count,0)

    def test_manual_pending_hashes_are_destination_specific_and_ignore_failed_cloud_tasks(self):
        body=self.direct_body(['b'*40],'vps')
        tid=self.app.batch.acquire_resources(self.user,body)['tasks'][0]['id']
        self.store.set_setting('strm_origin','https://example.invalid')
        self.app.batch.acquire_resources(self.user,self.direct_body(['b'*40],'strm'))
        _,snapshot=self.app.inventory.snapshot(self.user,'236',refresh=True)
        self.assertEqual(snapshot['pending_hashes'],{'cloud':['b'*40],'vps':['b'*40],'strm':['b'*40]})
        self.app.workflow.update(tid,state='FAILED')
        _,snapshot=self.app.inventory.snapshot(self.user,'236',refresh=True)
        self.assertEqual(snapshot['pending_hashes'],{'cloud':[],'vps':[],'strm':[]})

    def test_scoped_submission_uses_confirmed_season_for_inventory_and_file_names(self):
        self.work['provider_ids']={'bangumi':'777','tmdb':77}
        first=self.own42()
        with self.store.transaction() as conn:
            conn.execute('''INSERT INTO episode_mappings(work_id,bangumi_subject_id,bangumi_episode_id,
                bangumi_episode_number,tmdb_id,tmdb_season_number,tmdb_episode_number,source,confidence,manual,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)''', ('work-236','777','808',42,'77',2,1,'manual','verified',1,1))
        # The first response is asynchronous on an empty cache. Supply a
        # source-only snapshot, then check admission against the live fixture.
        finder=self.app.batch.resource_finder
        finder.preview_cache.set_paused(True)
        items=[{'resourceHash':letter*40,'infohash':letter*40,'provider':'mikan',
                'sources':['mikan'],'title':f'[FSD] 动画 - {number} [1080p]',
                'release':releases.parse(f'[FSD] 动画 - {number} [1080p]')}
               for letter,number in [('b',41),('c',42)]]
        self.assertTrue(finder.preview_cache.put('mikan','236',{'items':items,'status':{},'source':'mikan','more':True,'groups':[]}))
        body={**self.direct_body(['c'*40]),'episode':42,'season':2,'episode_id':'808'}
        status,search,_=self.request('GET','/api/resource-search?work_id=236&source=mikan&episode=42&season=2&episode_id=808')
        self.assertEqual(status,200,search)
        self.assertEqual([row['infohash'] for row in search['items']],['c'*40])
        self.assertEqual(search['items'][0]['inventory_episodes'],[1])
        wrong={**body,'release_ids':['b'*40]}
        self.assertEqual(self.request('POST','/api/resource-acquisitions',wrong)[1]['code'],'RESOURCE_NOT_FOUND')
        status,result,_=self.request('POST','/api/resource-acquisitions',body)
        self.assertEqual(status,202,result)
        tid=result['tasks'][0]['id']
        self.assertNotEqual(tid,first)
        metadata=json.loads(self.store.one('SELECT metadata FROM transfer_naming WHERE transfer_id=?',(tid,))['metadata'])
        self.assertEqual(metadata['scope_key'],'tmdb:tv:77:s2')
        self.assertEqual(metadata['acquisition']['episodes'],[1])
        self.app.workflow.tick()
        task=self.store.one('SELECT * FROM transfers WHERE id=?',(tid,))
        self.state.complete(task['alist_task_id'])
        self.state.files[task['task_cid']][0]['name']='file - 42.mp4'
        self.app.workflow.poll(tid,True);self.app.organizer.tick();self.app.layout.tick()
        self.assertIn('S02E01',self.store.one('SELECT name FROM transfer_files WHERE transfer_id=?',(tid,))['name'])
        status,season_two,_=self.request('GET','/api/resource-inventory?work_id=236&episode=42&season=2&episode_id=808')
        self.assertEqual(status,200,season_two)
        status,season_one,_=self.request('GET','/api/resource-inventory?work_id=236')
        self.assertEqual(status,200,season_one)
        self.assertEqual(season_two['owned']['cloud'],[1])
        self.assertEqual(season_one['owned']['cloud'],[42])

    def test_manual_vps_and_strm_reuse_cloud_task_separately(self):
        tid=self.own42()
        endpoint='/api/resource-acquisitions'
        status,result,_=self.request('POST',endpoint,self.direct_body(['c'*40],'vps'))
        self.assertEqual(status,202,result)
        self.assertEqual(result['tasks'][0]['id'],tid)
        self.app.library.tick()
        path=self.store.one('SELECT target_path FROM library_items')['target_path']
        self.assertEqual(Path(path).read_bytes(),PAYLOAD)
        self.store.set_setting('strm_origin','https://example.invalid')
        status,result,_=self.request('POST',endpoint,self.direct_body(['c'*40],'strm'))
        self.assertEqual(status,202,result)
        self.assertEqual(self.store.one('SELECT transfer_id FROM strm_queue')['transfer_id'],tid)
        self.assertEqual(self.state.submit_count,1)
