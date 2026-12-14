import hashlib
import urllib.request
import json
import concurrent.futures
import threading
from pathlib import Path

from mikan115.cloud_layout import CloudLayout
from mikan115.errors import AppError
from mikan115.strm_library import StrmLibrary
from tests.mock_services import PAYLOAD
from tests.test_workflow import Harness


class SeriesLayout(Harness):
    def setUp(self):
        super().setUp()
        # These legacy layout cases exercise the explicit season-folder option.
        self.store.set_setting('naming_template',json.dumps({'mode':'default','directory_mode':'season'}))
        self.work={'title':'动画 第二季','series_title':'动画','mikan_id':'236','tmdb_id':77,'tmdb_season':2,
                   'tmdb_mapping':{'status':'linked','type':'tv','id':77,'season':2},'episodes':[]}
        self.catalog.work=lambda *args,**kwargs:dict(self.work)
        self.catalog.resources=lambda *args,**kwargs:{'bangumi_id':'236','groups':[
            {'subgroupId':'7','subgroupName':'甲组','resources':[
                {'resourceHash':letter*40,'title':f'[甲组] 动画 - {ep:02d} [1080p][简日]',
                 'magnetUrl':'magnet:?xt=urn:btih:'+letter*40} for letter,ep in [('a',1),('b',2)]]
            } ]}
        self.app.sonarr.verify=lambda *args:None
        self.app.sonarr.status=lambda:{'configured':False}
        self.bind()

    def queue(self,letter='a',vps=False):
        status,result,_=self.request('POST','/api/library/resources' if vps else '/api/transfers',
            {'mikan_id':'236','release_ids':[letter*40],'rules':{'resolutions':['1080p']}})
        self.assertEqual(status,202,result)
        return result['tasks'][0]['id']

    def finish(self,tid,episode=1):
        self.app.workflow.tick()
        task=self.store.one('SELECT * FROM transfers WHERE id=?',(tid,))
        self.state.complete(task['alist_task_id'])
        self.state.files[task['task_cid']][0]['name']=f'episode-{episode:02d}.mp4'
        self.app.workflow.poll(tid,True)
        self.app.organizer.tick()
        return task

    def test_resource_vps_action_waits_then_moves_renamed_file_and_downloads_exact_bytes(self):
        tid=self.queue(vps=True)
        waiting=self.app.library.task(self.user,tid)
        self.assertEqual(waiting['status'],'waiting_cloud')
        self.assertEqual(self.store.all('SELECT * FROM library_tasks'),[])
        stage=self.finish(tid)
        self.app.library.tick()
        self.assertEqual(self.store.all('SELECT * FROM library_tasks'),[])
        self.app.layout.tick()
        layout=self.app.layout.row(tid)
        self.assertEqual(layout['status'],'PUBLISHED',layout)
        self.assertEqual(layout['series_name'],'动画')
        self.assertIn(stage['task_cid'],self.state.folders)
        self.assertTrue(layout['cleaned'])
        self.assertFalse(any('/rb/' in path for _,path,_,_ in self.state.calls))
        self.assertTrue(any(path.endswith('/files/move') for _,path,_,_ in self.state.calls))
        self.assertEqual(self.state.folders[layout['series_cid']]['parent'],self.store.binding()['root_cid'])
        self.assertEqual(self.store.binding()['root_name'],'anime')
        file=self.store.one('SELECT * FROM transfer_files WHERE transfer_id=?',(tid,))
        self.assertEqual(file['name'],'动画 - S02E01 [甲组] [CHS-JP] [1080p].mp4')
        self.assertTrue(file['path'].endswith('/动画/Season 02/'+file['name']))
        self.app.library.tick()
        local=self.app.library.task(self.user,tid)
        self.assertEqual(local['status'],'complete',local)
        item=self.store.one('SELECT target_path FROM library_items')
        self.assertEqual(Path(item['target_path']).relative_to(self.app.library.root).parts,('anime','动画','Season 02',file['name']))
        self.assertEqual(hashlib.sha256(Path(item['target_path']).read_bytes()).digest(),hashlib.sha256(PAYLOAD).digest())
        self.assertTrue(any(row.get('name')==file['name'] for row in self.state.files[layout['target_cid']]))
        self.assertFalse(any('/rb/' in path for _,path,_,_ in self.state.calls))
        self.assertEqual(self.state.submit_count,1)
        self.queue(vps=True);self.app.library.tick()
        self.assertEqual(self.state.submit_count,1)
        self.assertEqual(len(self.store.all('SELECT * FROM library_tasks')),1)
        self.assertEqual(self.state.folders['1']['name'],'DailyFiles')

    def test_two_episode_move_keeps_cloud_ids_and_downloads_to_selected_root(self):
        selected=self.app.library.root/'本地媒体'
        selected.mkdir()
        self.assertEqual(self.request('POST','/api/settings/library/directory',
                                      {'path':'本地媒体','create':False,'default':True})[0],200)
        resources=self.catalog.resources()
        resources['groups'][0]['resources'][0]['title']='[甲组] 动画 S02E01-E02 [1080p][简日]'
        self.catalog.resources=lambda *args,**kwargs:resources
        tid=self.queue(vps=True)
        self.app.workflow.tick()
        task=self.store.one('SELECT * FROM transfers WHERE id=?',(tid,))
        self.state.complete(task['alist_task_id'])
        stage=task['task_cid']
        self.state.files[stage].append({'name':'episode-02.mp4','size':len(PAYLOAD),'fid':'99002'})
        ids={r['fid'] for r in self.state.files[stage]}
        self.app.workflow.poll(tid,True)
        plan=self.app.organizer.preview(self.user,tid)
        names={r['new_name'] for r in plan['files']}
        self.assertEqual(len(names),2)
        self.assertEqual(self.state.rename_count,0)
        self.assertTrue(all(any(f'S02E{episode:02}' in name for name in names) for episode in (1,2)))
        self.app.organizer.tick()
        self.app.layout.tick()
        layout=self.app.layout.row(tid)
        self.assertEqual(layout['status'],'PUBLISHED',layout)
        self.app.library.tick()
        self.assertEqual(self.app.library.task(self.user,tid)['status'],'complete')
        output=selected/'动画'/'Season 02'
        self.assertEqual({p.name for p in output.iterdir()},names)
        for path in output.iterdir():
            self.assertEqual(hashlib.sha256(path.read_bytes()).digest(),hashlib.sha256(PAYLOAD).digest())
        cloud=self.state.files[layout['target_cid']]
        self.assertEqual({r['fid'] for r in cloud},ids)
        self.assertEqual({r['name'] for r in cloud},names)
        self.assertIn(stage,self.state.folders)
        self.assertFalse(any('/rb/' in path for _,path,_,_ in self.state.calls))
        self.assertEqual(len(self.store.all('SELECT * FROM library_verified')),2)

    def test_external_subtitle_tracks_follow_video_in_cloud_and_selected_vps_download(self):
        tid=self.queue();self.app.workflow.tick()
        task=self.store.one('SELECT * FROM transfers WHERE id=?',(tid,))
        self.state.complete(task['alist_task_id'])
        episode='[甲组][Series][01]';older='[甲组][Series][02][TVVer_1080p].chs&jpn.ass'
        self.state.files[task['task_cid']][0]['name']=episode+'[WEB_1080p].mp4'
        names=[episode+'[TVVer_1080p].chs&jpn.ass',episode+'[TVVer_1080p].cht&jpn.ass',
               episode+'[WEB_1080p].srt',older]
        self.state.files[task['task_cid']].extend({'name':name,'size':len(PAYLOAD),'fid':str(99000+i)} for i,name in enumerate(names))
        self.app.workflow.poll(tid,True)
        self.app.organizer.tick();self.app.layout.tick()
        self.assertEqual(self.app.layout.row(tid)['status'],'PUBLISHED')
        files=self.store.all('SELECT id,name FROM transfer_files WHERE transfer_id=?',(tid,))
        video=next(file for file in files if file['name'].endswith('.mp4'))
        base=Path(video['name']).stem
        self.assertIn('S02E01',base)
        selected={base+'.mp4',base+'.chs&jpn.ass',base+'.cht&jpn.ass',base+'.srt'}
        self.assertEqual({file['name'] for file in files},selected|{older})
        task=self.app.library.enqueue(self.user,tid,{'file_ids':[video['id']]})
        self.app.library.run(task['task_id'])
        result=self.app.library.task(self.user,tid)
        self.assertEqual(result['status'],'complete',result)
        target=self.app.library.root/'anime'/'动画'/'Season 02'
        self.assertEqual({file.name for file in target.iterdir()},selected)
        self.assertTrue(all(file.read_bytes()==PAYLOAD for file in target.iterdir()))

    def test_cloud_only_does_not_download_and_exact_series_id_combines_seasons(self):
        first=self.queue();self.finish(first);self.app.layout.tick();self.app.library.tick()
        self.assertEqual(self.store.all('SELECT * FROM library_requests'),[])
        self.assertEqual(self.store.all('SELECT * FROM library_tasks'),[])
        self.work.update(title='动画 第三季',tmdb_season=3)
        self.work['tmdb_mapping']['season']=3
        second=self.queue('b');self.finish(second,2);self.app.layout.tick()
        a,b=self.app.layout.row(first),self.app.layout.row(second)
        self.assertEqual(a['series_cid'],b['series_cid'])
        names={f['name'] for layout in (a,b) for f in self.state.files[layout['target_cid']]}
        self.assertEqual(len(names),2)
        self.assertTrue(any('S03E02' in name for name in names))
        first_local=self.app.library.enqueue(self.user,first)
        second_local=self.app.library.enqueue(self.user,second)
        first_root=self.store.one('SELECT root_path FROM library_tasks WHERE id=?',(first_local['task_id'],))['root_path']
        second_root=self.store.one('SELECT root_path FROM library_tasks WHERE id=?',(second_local['task_id'],))['root_path']
        self.assertEqual(Path(first_root).parent,Path(second_root).parent)
        self.assertEqual((Path(first_root).name,Path(second_root).name),('Season 02','Season 03'))
        self.app.library.tick(2)
        self.assertEqual(len(list((self.app.library.root/'anime'/'动画').glob('Season */*.mp4'))),2)

    def test_bulk_local_download_keeps_intent_while_files_are_organizing(self):
        tid=self.queue();self.app.workflow.tick()
        task=self.store.one('SELECT * FROM transfers WHERE id=?',(tid,))
        self.state.complete(task['alist_task_id'])
        self.state.files[task['task_cid']][0]['name']='episode-01.mp4'
        self.app.workflow.poll(tid,True)
        self.assertFalse(self.app.layout.ready(tid))
        status,result,_=self.request('POST','/api/library/downloads',{'task_ids':[tid]})
        self.assertEqual(status,202,result)
        self.assertEqual(result['failed'],[])
        self.assertEqual(result['tasks'][0]['status'],'waiting_organize')
        self.assertEqual(self.store.one('SELECT count(*) n FROM library_requests')['n'],1)
        self.assertEqual(self.store.all('SELECT * FROM library_tasks'),[])
        self.app.organizer.tick();self.app.layout.tick()
        self.assertEqual(self.app.layout.row(tid)['status'],'PUBLISHED')
        self.app.library.tick()
        self.assertEqual(self.app.library.task(self.user,tid)['status'],'complete')
        self.assertEqual(self.store.one('SELECT count(*) n FROM library_tasks')['n'],1)
        self.assertEqual(self.store.one('SELECT status FROM library_requests')['status'],'SUBMITTED')
        self.assertEqual(self.store.one('SELECT count(*) n FROM library_items')['n'],1)

    def test_explicit_vps_file_selection_waits_for_layout_and_keeps_exact_file(self):
        tid=self.queue();self.app.workflow.tick()
        task=self.store.one('SELECT * FROM transfers WHERE id=?',(tid,))
        self.state.complete(task['alist_task_id'])
        self.state.files[task['task_cid']][0]['name']='episode-01.mp4'
        self.app.workflow.poll(tid,True)
        self.assertFalse(self.app.layout.ready(tid))
        file=self.store.one('SELECT id FROM transfer_files WHERE transfer_id=?',(tid,))

        status,result,_=self.request('POST',f'/api/tasks/{tid}/vps-download',{'file_ids':[file['id']]})
        self.assertEqual(status,202,result)
        self.assertEqual(result['state'],'waiting_organize')
        request=self.store.one('SELECT file_ids FROM library_requests')
        self.assertEqual(json.loads(request['file_ids']),[file['id']])
        self.assertEqual(self.store.all('SELECT * FROM library_tasks'),[])

        self.app.organizer.tick();self.app.layout.tick();self.app.library.tick()
        self.assertEqual(self.app.layout.row(tid)['status'],'PUBLISHED')
        self.assertEqual(self.app.library.task(self.user,tid)['status'],'complete')
        self.assertEqual(self.store.one('SELECT file_id FROM library_items')['file_id'],file['id'])
        self.assertEqual(self.store.one('SELECT status FROM library_requests')['status'],'SUBMITTED')

    def test_cloud_strm_range_revoke_and_same_id_after_root_migration(self):
        tid=self.queue();self.finish(tid);self.app.layout.tick()
        self.assertEqual(self.request('POST',f'/api/transfers/{tid}/strm',{})[0],409)
        self.assertEqual(self.request('POST','/api/settings/media',{'strm_origin':self.base})[0],200)
        file=self.store.one("SELECT id FROM transfer_files WHERE transfer_id=? AND name LIKE '%S02E01%'",(tid,))
        selection={'file_ids':[file['id']]}
        status,result,_=self.request('POST',f'/api/transfers/{tid}/strm',selection)
        self.assertEqual(status,201,result)
        item=result['items'][0]
        paths=[path for path in self.app.library.root.rglob('*.strm') if path.is_file()]
        self.assertEqual(len(paths),1)
        self.assertEqual(paths[0].read_text(encoding='utf-8').strip(),self.base+item['url'])
        self.assertEqual(self.store.all('SELECT * FROM library_tasks'),[])
        self.assertEqual(list(self.app.library.root.rglob('*.mp4')),[])
        client=urllib.request.build_opener()
        code,content,headers=self.request('GET',item['url'],headers={'Range':'bytes=2-5'},client=client,binary=True)
        self.assertEqual((code,content),(206,PAYLOAD[2:6]))
        self.assertEqual(headers['Content-Range'],f'bytes 2-5/{len(PAYLOAD)}')
        code,content,headers=self.request('GET',item['url'],headers={'Range':'bytes=-3'},client=client,binary=True)
        self.assertEqual((code,content),(206,PAYLOAD[-3:]))
        self.assertEqual(headers['Content-Range'],f'bytes {len(PAYLOAD)-3}-{len(PAYLOAD)-1}/{len(PAYLOAD)}')
        code,content,headers=self.request('HEAD',item['url'],client=client,binary=True)
        self.assertEqual((code,content),(200,b''))
        self.assertEqual(int(headers['Content-Length']),len(PAYLOAD))
        code,error,_=self.request('GET',item['url'],headers={'Range':f'bytes={len(PAYLOAD)}-'},client=client)
        self.assertEqual((code,error['code']),(416,'INVALID_RANGE'))
        self.app.workflow.configure_directory('动画仓库')
        self.app.library.migrate_root()
        repeated=self.request('POST',f'/api/transfers/{tid}/strm',selection)[1]['items'][0]
        self.assertEqual(repeated,item)
        self.assertEqual(self.request('GET',item['url'],client=client,binary=True)[1],PAYLOAD)
        self.assertEqual(self.request('POST','/api/strm/'+item['id']+'/revoke',{})[0],200)
        self.assertEqual(self.request('GET',item['url'],client=client)[0],404)
        self.assertEqual(self.state.submit_count,1)

    def test_cloud_strm_parallel_ranges_are_independent(self):
        tid=self.queue();self.finish(tid);self.app.layout.tick()
        self.assertEqual(self.request('POST','/api/settings/media',{'strm_origin':self.base})[0],200)
        file=self.store.one("SELECT id FROM transfer_files WHERE transfer_id=? AND name LIKE '%S02E01%'",(tid,))
        item=self.request('POST',f'/api/transfers/{tid}/strm',{'file_ids':[file['id']]})[1]['items'][0]
        client=urllib.request.build_opener()
        ranges=['bytes=0-1','bytes=2-4','bytes=-3']
        def fetch(value):
            return self.request('GET',item['url'],headers={'Range':value},client=client,binary=True)
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            results=list(pool.map(fetch,ranges))
        self.assertEqual([result[0] for result in results],[206,206,206])
        self.assertEqual([result[1] for result in results],[PAYLOAD[:2],PAYLOAD[2:5],PAYLOAD[-3:]])

    def test_strm_subscription_resume_inventory_and_repair_reuse_the_cloud_task(self):
        self.state.rss_items=[]
        self.assertEqual(self.request('POST','/api/settings/media',{'strm_origin':self.base})[0],200)
        self.assertEqual(self.request('POST','/api/settings/media',{'nfo_enabled':True})[0],200)
        status,sub,_=self.request('POST','/api/subscriptions',{'bangumi_id':'236','rules':{'storage_target':'strm'}})
        self.assertEqual(status,201,sub)
        self.state.rss_items=[{'title':'[甲组] 动画 S02E02 [1080p][简日]','hash':'b'*40}]
        self.app.rss.poll(sub)
        task=self.store.one('SELECT * FROM transfers')
        self.assertIsNotNone(task,self.store.all('SELECT * FROM subscription_releases'))
        self.finish(task['id'],2);self.app.layout.tick()
        worker=StrmLibrary(self.store,self.app.workflow,self.app.library,self.app.strm,self.app.media)
        self.assertEqual(self.request('POST','/api/subscriptions/'+sub['id'],{'enabled':False})[0],200)
        worker.tick()
        self.assertEqual(self.app.strm.inventory(self.user['id']),[])
        self.assertEqual(self.request('POST','/api/subscriptions/'+sub['id'],{'enabled':True})[0],200)
        worker.tick()
        item=self.app.strm.inventory(self.user['id'])[0]
        path=Path(item['target_path']);original=path.read_bytes()
        path.unlink()
        worker.postprocess()
        self.assertEqual(self.store.one("SELECT done FROM strm_postprocess")['done'],0)
        path.write_bytes(original)
        with self.store.transaction() as db:db.execute("UPDATE strm_postprocess SET due=0")
        worker.postprocess();worker.tick()
        self.assertEqual(self.store.one("SELECT done FROM strm_postprocess")['done'],1)
        self.assertTrue(path.with_suffix('.nfo').is_file())
        _,inventory=self.app.inventory.snapshot(self.user,'236',refresh=True)
        self.assertEqual(self.app.inventory.owned(inventory,'cloud'),{2})
        self.assertEqual(self.app.inventory.owned(inventory,'strm'),{2})
        self.assertEqual(self.app.inventory.owned(inventory,'vps'),set())
        self.assertEqual(self.store.all('SELECT * FROM library_tasks'),[])
        self.assertEqual(self.request('POST',f"/api/strm/{item['id']}/check",{})[1]['health'],'OK')
        path.unlink()
        self.assertEqual(self.request('POST',f"/api/strm/{item['id']}/check",{})[1]['health'],'MISSING_LINK')
        self.assertEqual(self.request('POST',f"/api/strm/{item['id']}/repair",{})[1]['health'],'OK')
        self.assertEqual(path.read_bytes(),original)
        path.write_bytes(b'user supplied content')
        self.assertEqual(self.request('POST',f"/api/strm/{item['id']}/repair",{})[1]['health'],'ALTERED')
        self.assertEqual(path.read_bytes(),b'user supplied content')
        self.assertEqual(self.state.submit_count,1)

    def test_existing_cloud_resources_generate_strm_in_batch(self):
        tid=self.queue();self.finish(tid);self.app.layout.tick()
        self.assertEqual(self.request('POST','/api/settings/media',{'strm_origin':self.base})[0],200)
        self.assertEqual(self.request('POST','/api/strm/queue',{'task_ids':[tid,tid]})[1],{'queued':[tid]})
        self.app.strm_library.tick()
        self.assertEqual(len(self.app.strm.inventory(self.user['id'],tid)),1)
        self.assertEqual(self.app.strm_library.queue_status(self.user,tid)[0]['state'],'DONE')
        self.assertEqual(self.state.submit_count,1)

    def test_shared_season_directory_is_owned_on_cloud_and_vps(self):
        self.store.set_setting('naming_template',json.dumps({'mode':'default','directory_mode':'season'}))
        first=self.queue(vps=True);self.finish(first);self.app.layout.tick();self.app.library.tick()
        second=self.queue('b');self.finish(second,2);self.app.layout.tick()
        a,b=self.app.layout.row(first),self.app.layout.row(second)
        self.assertEqual((a['status'],b['status']),('PUBLISHED','PUBLISHED'))
        self.assertEqual(a['target_path'],'动画/Season 02')
        self.assertNotEqual(a['target_cid'],a['series_cid'])
        self.assertEqual(a['target_cid'],b['target_cid'])
        self.assertEqual(self.state.folders[a['target_cid']]['parent'],a['series_cid'])
        item=self.store.one('SELECT target_path FROM library_items')
        self.assertEqual(Path(item['target_path']).relative_to(self.app.library.root).parts[:3],('anime','动画','Season 02'))
        _,inventory=self.app.inventory.snapshot(self.user,'236',refresh=True)
        self.assertEqual(self.app.inventory.owned(inventory,'cloud'),{1,2})
        self.assertEqual(self.app.inventory.owned(inventory,'vps'),{1})

    def test_custom_filename_without_episode_numbers_keeps_verified_inventory(self):
        self.work['year']=2026
        config={'mode':'custom','template':'{series_zh} [原版].{ext}',
                'directory_mode':'custom','directory_template':'{year} - {season_number}'}
        self.assertEqual(self.request('POST','/api/settings/naming',config)[0],200)
        tid=self.queue(vps=True);self.finish(tid);self.app.layout.tick();self.app.library.tick()
        layout=self.app.layout.row(tid)
        self.assertEqual(layout['target_path'],'动画/2026 - S02')
        item=self.store.one('SELECT target_path FROM library_items')
        self.assertEqual(Path(item['target_path']).relative_to(self.app.library.root).parts,('anime','动画','2026 - S02','动画 [原版].mp4'))
        _,inventory=self.app.inventory.snapshot(self.user,'236',refresh=True)
        self.assertEqual(self.app.inventory.owned(inventory,'cloud'),{1})
        self.assertEqual(self.app.inventory.owned(inventory,'vps'),{1})

    def test_timeout_after_move_reconciles_same_file_id_after_restart(self):
        tid=self.queue(vps=True);self.finish(tid)
        factory=self.app.workflow.pan_factory;once=[True]
        def wrapped(cookie):
            pan=factory(cookie);move=pan.move_file
            def interrupted(*args):
                move(*args)
                if once[0]:once[0]=False;raise AppError('TEST_TIMEOUT','测试中断',503,uncertain=True)
            pan.move_file=interrupted
            return pan
        self.app.workflow.pan_factory=wrapped
        self.app.layout.tick()
        self.assertEqual(self.app.layout.row(tid)['status'],'WAITING')
        self.assertEqual(self.store.one('SELECT status FROM cloud_outputs')['status'],'PREPARED')
        self.app.layout=CloudLayout(self.store,self.app.workflow,self.catalog);self.app.workflow.layout=self.app.layout
        self.app.layout.tick();self.app.library.tick()
        self.assertEqual(self.app.layout.row(tid)['status'],'PUBLISHED')
        self.assertEqual(self.app.library.task(self.user,tid)['status'],'complete')
        moves=[call for call in self.state.calls if call[1]=='/115-web/files/move']
        self.assertEqual(len(moves),1)

    def test_name_collision_and_foreign_file_never_overwritten_or_downloaded(self):
        tid=self.queue();self.finish(tid)
        task=self.store.one('SELECT * FROM transfers WHERE id=?',(tid,))
        binding,pan=self.app.workflow.scope(task)
        layout=self.app.layout.prepare(task,pan,binding)
        name=self.store.one('SELECT name FROM transfer_files')['name']
        foreign={'name':name,'size':len(PAYLOAD),'fid':'999999','is_dir':False}
        self.state.files[layout['target_cid']]=[foreign]
        self.app.layout.tick()
        self.assertEqual(self.app.layout.row(tid)['status'],'WAITING')
        self.assertEqual(self.state.files[layout['target_cid']],[foreign])
        self.assertTrue(self.state.files[task['task_cid']])
        self.state.files[layout['target_cid']]=[];self.app.layout.tick()
        file=self.store.one('SELECT * FROM transfer_files')
        self.state.files[layout['target_cid']][0]['fid']='999998'
        status,body,_=self.request('GET',f'/api/transfers/{tid}/download/{file["id"]}')
        self.assertEqual(status,409,body)
        self.assertEqual(body['code'],'FILE_SCOPE_CHANGED')

    def test_owned_old_root_migrates_and_unrelated_root_is_preserved(self):
        b=self.store.binding();old='Mikan115-Transfers-'+self.store.instance_id[:8]
        self.state.folders[b['root_cid']]['name']=old
        with self.store.transaction() as db:db.execute('UPDATE binding SET root_name=?',(old,))
        other=self.state.mkdir('0','anime')
        with self.assertRaises(AppError) as error:self.app.workflow.scope()
        self.assertEqual(error.exception.code,'CLOUD_ROOT_CONFLICT')
        self.assertEqual(self.state.folders[b['root_cid']]['name'],old)
        self.state.folders[other]['name']='私人文件'
        self.app.workflow.scope()
        self.assertEqual(self.state.folders[b['root_cid']]['name'],'anime')
        self.assertEqual(self.state.folders[other]['name'],'私人文件')

    def test_directory_creation_timeout_recovers_marker_without_duplicate_series(self):
        tid=self.queue();self.finish(tid)
        source=self.store.one('SELECT task_cid FROM transfers WHERE id=?',(tid,))['task_cid']
        original=dict(self.state.folders[source])
        factory=self.app.workflow.pan_factory;once=[True]
        def wrapped(cookie):
            pan=factory(cookie);create=pan.create_folder
            def interrupted(parent,name):
                cid=create(parent,name)
                if name.startswith('.anime-') and once[0]:
                    once[0]=False;raise AppError('TEST_TIMEOUT','测试中断',503,uncertain=True)
                return cid
            pan.create_folder=interrupted
            return pan
        self.app.workflow.pan_factory=wrapped
        self.app.layout.tick()
        self.assertIsNone(self.app.layout.row(tid))
        self.app.layout.tick()
        self.assertEqual(self.app.layout.row(tid)['status'],'PUBLISHED')
        self.assertEqual(len(self.store.all('SELECT * FROM cloud_series')),1)
        root=self.store.binding()['root_cid']
        self.assertEqual(self.state.folders[source],original)
        self.assertCountEqual([f['name'] for f in self.state.folders.values() if f['parent']==root],
                              [original['name'],'动画'])

    def test_same_title_different_confirmed_id_creates_separate_series(self):
        first=self.queue();self.finish(first);self.app.layout.tick()
        self.work.update(tmdb_id=88)
        self.work['tmdb_mapping']['id']=88
        second=self.queue('b');self.finish(second,2);self.app.layout.tick()
        self.assertNotEqual(self.app.layout.row(first)['series_cid'],self.app.layout.row(second)['series_cid'])

    def test_unconfirmed_episode_preserves_original_and_waits_for_review(self):
        tid=self.queue(vps=True);self.app.workflow.tick();task=self.store.one('SELECT * FROM transfers')
        self.state.complete();self.state.files[task['task_cid']][0]['name']='unidentified.mkv'
        with self.store.transaction() as db:
            meta=json.loads(db.execute('SELECT metadata FROM transfer_naming WHERE transfer_id=?',(tid,)).fetchone()['metadata'])
            meta['release']['episodes']=[]
            db.execute('UPDATE transfer_naming SET metadata=? WHERE transfer_id=?',(json.dumps(meta),tid))
        self.app.workflow.poll(tid,True);self.app.organizer.tick();self.app.layout.tick();self.app.library.tick()
        self.assertEqual(self.store.one('SELECT status FROM transfer_naming')['status'],'REVIEW')
        self.assertEqual(self.state.files[task['task_cid']][0]['name'],'unidentified.mkv')
        self.assertEqual(self.store.all('SELECT * FROM library_tasks'),[])
        self.assertEqual(self.app.library.task(self.user,tid)['status'],'waiting_organize')

    def test_episode_link_fetches_exact_parent_season_for_other_release_episodes(self):
        self.work['tmdb_mapping'].update(status='episode_scope',episode=1)
        self.work['episodes']=[{'season_number':2,'episode_number':1}]
        metadata=self.catalog.metadata;calls=[]
        metadata.status=lambda:{'tmdb_configured':True}
        def title(kind,ident,season):
            calls.append((kind,ident,season))
            return {'tmdb_id':77,'defaultSeason':2,'title':'动画','episodes':[{'season_number':2,'episode_number':2}]}
        metadata.title=title
        self.app.sonarr.status=lambda:{'configured':True}
        tid=self.queue('b');self.finish(tid,2);self.app.layout.tick()
        self.assertEqual(calls,[('tv','77',2)])
        self.assertEqual(self.app.layout.row(tid)['status'],'PUBLISHED')
        self.assertIn('S02E02',self.store.one('SELECT name FROM transfer_files')['name'])
        self.assertEqual(self.work['tmdb_mapping']['episode'],1)

    def test_alist_parent_cache_is_refreshed_before_new_series_path_is_used(self):
        self.state.cache_paths=True
        tid=self.queue(vps=True);self.finish(tid);self.app.layout.tick();self.app.library.tick()
        row=self.app.layout.row(tid)
        self.assertEqual(row['status'],'PUBLISHED',row)
        self.assertTrue(row['cleaned'])
        self.assertEqual(self.app.library.task(self.user,tid)['status'],'complete')

    def test_alist_failure_after_publish_recovers_cleanup_and_clears_stale_error(self):
        tid=self.queue();self.finish(tid)
        listing=self.app.workflow.alist.list_files;once=[True]
        def fail_once(path):
            if path.endswith('/动画/Season 02') and once[0]:
                once[0]=False;raise AppError('ALIST_REJECTED','测试目录缓存暂不可用',503)
            return listing(path)
        self.app.workflow.alist.list_files=fail_once
        self.app.layout.tick()
        self.assertEqual(self.app.layout.row(tid)['status'],'PUBLISHED')
        self.assertFalse(self.app.layout.row(tid)['cleaned'])
        self.assertEqual(self.store.one('SELECT error_code FROM transfers')['error_code'],'ALIST_REJECTED')
        self.app.layout.tick()
        self.assertTrue(self.app.layout.row(tid)['cleaned'])
        self.assertIsNone(self.store.one('SELECT error_code FROM transfers')['error_code'])

    def test_simultaneous_rss_and_manual_vps_dispatch_create_one_local_job(self):
        tid=self.queue();self.finish(tid);self.app.layout.tick()
        episodes=self.app.library._catalog_episodes;barrier=threading.Barrier(2)
        def synchronized(*args):
            result=episodes(*args);barrier.wait(timeout=10);return result
        self.app.library._catalog_episodes=synchronized
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            futures=[pool.submit(self.app.library.enqueue,self.user,tid) for _ in range(2)]
            results=[future.result(timeout=20) for future in futures]
        self.assertEqual(results[0]['task_id'],results[1]['task_id'])
        self.assertEqual(len(self.store.all('SELECT * FROM library_tasks')),1)
        self.assertEqual(len(self.store.all('SELECT * FROM library_items')),1)

    def test_episode_link_does_not_limit_series_collection_to_first_episode(self):
        self.work['tmdb_mapping'].update(status='episode_scope',episode=1)
        self.work['episodes']=[{'season_number':2,'episode_number':1,'air_date':'2020-01-01'}]
        self.assertEqual(self.app.library._catalog_episodes('236'),(2,[],[]))
        self.store.cache_set('cloud-naming-season:77:2',{'tmdb_id':77,'defaultSeason':2,'episodes':[
            {'season_number':2,'episode_number':n,'air_date':'2020-01-01'} for n in [1,2]]},21600)
        self.assertEqual(self.app.library._catalog_episodes('236'),(2,[1,2],[1,2]))

    def test_shared_local_series_never_adopts_an_untracked_equal_size_file(self):
        tid=self.queue();self.finish(tid);self.app.layout.tick()
        file=self.store.one('SELECT * FROM transfer_files')
        target=self.app.library.root/'anime'/'动画'/'Season 02'/file['name'];target.parent.mkdir(parents=True)
        target.write_bytes(b'x'*file['size'])
        with self.assertRaises(AppError) as error:self.app.library.enqueue(self.user,tid)
        self.assertEqual(error.exception.code,'LIBRARY_FILE_CONFLICT')
        self.assertEqual(target.read_bytes(),b'x'*file['size'])
        self.assertEqual(self.store.all('SELECT * FROM library_tasks'),[])

    def test_same_digest_reuses_cloud_and_local_files_without_moving_either(self):
        tid=self.queue();self.finish(tid)
        task=self.store.one('SELECT * FROM transfers WHERE id=?',(tid,))
        binding,pan=self.app.workflow.scope(task)
        layout=self.app.layout.prepare(task,pan,binding)
        file=self.store.one('SELECT name FROM transfer_files')
        digest=hashlib.sha1(PAYLOAD).hexdigest()
        self.state.files[task['task_cid']][0]['sha']=digest
        foreign={'name':file['name'],'size':len(PAYLOAD),'fid':'999999','sha':digest}
        self.state.files[layout['target_cid']]=[foreign]
        self.app.layout.tick()
        result=self.store.one('SELECT remote_id,digest,reused,status FROM cloud_outputs')
        self.assertEqual(result,{'remote_id':'999999','digest':digest,'reused':1,'status':'DONE'})
        self.assertEqual(self.state.files[layout['target_cid']],[foreign])
        self.assertTrue(self.state.files[task['task_cid']])
        self.assertFalse(any(call[1]=='/115-web/files/move' for call in self.state.calls))
        target=self.app.library.root/'anime'/'动画'/'Season 02'/file['name'];target.parent.mkdir(parents=True)
        target.write_bytes(PAYLOAD);original=target.stat().st_ino
        job=self.app.library.enqueue(self.user,tid)
        self.assertEqual(self.app.library.run(job['task_id'])['status'],'complete')
        self.assertEqual(target.stat().st_ino,original)
        self.assertEqual(target.read_bytes(),PAYLOAD)
        self.assertIsNotNone(self.store.one('SELECT identity FROM library_verified'))

    def test_vps_root_browse_and_selection_preserve_old_path_and_block_unapproved_rules(self):
        root=self.app.library.root
        previous=root/'anime'
        previous.mkdir(exist_ok=True);(previous/'Existing.mp4').write_bytes(b'old media')
        selected=root/'媒体'/'动画';selected.mkdir(parents=True)
        self.assertEqual(self.request('GET','/api/settings/library/directories?parent_id=%E5%AA%92%E4%BD%93')[1]['items'],[{'id':'媒体/动画','name':'动画'}])
        self.assertEqual(self.request('POST','/api/settings/library/directory',{'path':'../state','create':False,'default':True})[0],400)
        self.assertEqual(self.request('POST','/api/settings/library/directory',{'path':'媒体/动画','create':False,'default':True},csrf=False)[0],403)
        status,selected_info,_=self.request('POST','/api/settings/library/directory',{'path':'媒体/动画','create':False,'default':True})
        self.assertEqual(status,200,selected_info)
        approved_id=selected_info['id']
        options=self.app.rss.automation.rule_input({'work_ids':['236'],'vps_root_id':approved_id})
        self.assertEqual(options['vps_root_id'],approved_id)
        with self.assertRaises(AppError):self.app.rss.automation.rule_input({'work_ids':['236'],'vps_root_id':'a'*32})
        tid=self.queue();self.finish(tid);self.app.layout.tick()
        job=self.app.library.enqueue(self.user,tid)
        local=Path(self.store.one('SELECT root_path FROM library_tasks WHERE id=?',(job['task_id'],))['root_path'])
        self.assertEqual(local,selected/'动画'/'Season 02')
        self.assertEqual(self.request('POST','/api/settings/library/directory',{'path':'另一个目录','create':True,'default':True})[0],200)
        self.assertEqual(self.app.library.run(job['task_id'])['status'],'complete')
        self.assertEqual((previous/'Existing.mp4').read_bytes(),b'old media')
        self.assertEqual(next(local.glob('*.mp4')).read_bytes(),PAYLOAD)
