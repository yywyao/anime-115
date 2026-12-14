from contextlib import closing
import hashlib
import json
import sqlite3
from pathlib import Path
from mikan115 import releases
from mikan115.errors import AppError,ProviderError
from mikan115.organizer import series_name_details,series_title
from tests.mock_services import COOKIE,PAYLOAD
from tests.test_workflow import Harness

TITLE='弹珠汽水瓶里的千岁同学'
PREFIX='[DMG&SumiSora][Chiramune]'


class NamingWithoutAPI(Harness):
    def setUp(self):
        super().setUp();self.bind()
        self.work={'id':'mikan:3774','mikan_id':'3774','title':'蜜柑使用的别名','tmdb_id':261343,'tmdb_season':1,
                   'tmdb_mapping':{'status':'episode_scope','type':'tv','id':261343,'season':1,'episode':1}}
        self.catalog.work=lambda *a,**k:dict(self.work)
        self.catalog.public_tmdb_data=lambda kind,ident:{'tmdb_id':261343,'name':TITLE} if (kind,str(ident))==('tv','261343') else {}
        self.catalog.metadata.title=lambda *a,**k:(_ for _ in ()).throw(AssertionError('No TMDB API allowed'))
        self.app.sonarr.status=lambda:{'configured':True}
        self.app.sonarr.verify=lambda *a:None
        self.assertFalse(self.catalog.metadata.status()['tmdb_configured'])
        status,_,_=self.request('POST','/api/settings/connection/verify',{'cookie':COOKIE});self.assertEqual(status,200)
        status,result,_=self.request('POST','/api/settings/connection/directory',{'name':'我的番剧'});self.assertEqual(status,200,result)

    def finish(self,source,names,legacy_review=False):
        job=self.app.workflow.create(self.user,'magnet:?xt=urn:btih:'+'b'*40,source,'3774',enqueue_only=True,
            naming={'work_id':'3774','bangumi_id':'3774','release':releases.parse(source),'rules':releases.rules(getattr(self,'naming_rule',{}))})
        self.app.workflow.tick();task=self.store.one('SELECT * FROM transfers WHERE id=?',(job['id'],));self.state.complete()
        self.state.files[task['task_cid']]=[{'name':name,'size':len(PAYLOAD),'is_dir':False,'fid':task['task_cid']+str(100+i)} for i,name in enumerate(names)]
        self.app.workflow.poll(job['id'],True)
        if legacy_review:
            with self.store.transaction() as db:db.execute("UPDATE transfer_naming SET status='REVIEW',error='部分文件集号未确认，请预览改名后核对' WHERE transfer_id=?",(job['id'],))
        self.app.organizer.tick();self.app.layout.tick()
        return job['id']

    def verify_downloads(self,tid,episodes):
        layout=self.app.layout.row(tid);self.assertEqual(layout['status'],'PUBLISHED',layout);self.assertEqual(layout['series_name'],TITLE)
        self.assertEqual(self.store.binding()['root_name'],'我的番剧')
        self.assertEqual(self.state.folders[layout['series_cid']]['parent'],self.store.binding()['root_cid'])
        self.app.library.request(self.user,tid);self.app.library.tick()
        rows=self.store.all('SELECT * FROM library_items');self.assertTrue(rows)
        for row in rows:
            path=Path(row['target_path']);self.assertEqual(path.relative_to(self.app.library.root).parts[:2],('我的番剧',TITLE))
            self.assertEqual(hashlib.sha256(path.read_bytes()).digest(),hashlib.sha256(PAYLOAD).digest())
        summary=self.app.library.summary(self.user,['3774'])['items']['3774'];self.assertEqual(summary['episodes'],episodes)
        context,snapshot=self.app.inventory.snapshot(self.user,'3774',refresh=True)
        self.assertEqual(sorted(self.app.inventory.owned(snapshot,'cloud')),episodes)
        self.assertEqual(sorted(self.app.inventory.owned(snapshot,'vps')),episodes)
        self.assertEqual(self.state.submit_count,1)

    def test_user_single_episode_uses_tmdb_chinese_and_custom_root_without_api(self):
        source=PREFIX+'[17][1080P][GB].mp4';tid=self.finish(source,[source])
        self.assertEqual(self.store.one('SELECT name FROM transfer_files')['name'],TITLE+' - S01E17 [DMG&SumiSora] [CHS] [1080p].mp4')
        self.verify_downloads(tid,[17])

    def test_combined_file_keeps_both_episode_numbers_in_cloud_and_vps(self):
        source=PREFIX+'[15-16][1080P][GB][MP4]';tid=self.finish(source,[source+'.mp4'])
        self.assertEqual(self.store.one('SELECT name FROM transfer_files')['name'],TITLE+' - S01E15-E16 [DMG&SumiSora] [CHS] [1080p].mp4')
        self.verify_downloads(tid,[15,16])

    def test_batch_with_separate_files_keeps_individual_numbers(self):
        source=PREFIX+'[15-16][1080P][GB][MP4]';tid=self.finish(source,[PREFIX+f'[{ep}][1080P][GB].mp4' for ep in (15,16)])
        names=[r['name'] for r in self.store.all('SELECT name FROM transfer_files ORDER BY name')]
        self.assertEqual(names,[TITLE+f' - S01E{ep} [DMG&SumiSora] [CHS] [1080p].mp4' for ep in (15,16)])
        self.verify_downloads(tid,[15,16])

    def test_three_episode_combined_file_retains_entire_range(self):
        source=PREFIX+'[15-17][1080P][GB]';tid=self.finish(source,[source+'.mp4'])
        self.assertIn('S01E15-E17',self.store.one('SELECT name FROM transfer_files')['name'])
        self.verify_downloads(tid,[15,16,17])

    def test_season_pack_with_twelve_independent_files(self):
        source=PREFIX+'[01-12 END][1080P][GB][合集]';tid=self.finish(source,[PREFIX+f'[{n:02d}][1080P][GB].mp4' for n in range(1,13)])
        self.assertEqual(len(self.store.all('SELECT * FROM transfer_files')),12)
        self.verify_downloads(tid,list(range(1,13)))

    def test_complete_twenty_four_episode_pack(self):
        source=PREFIX+'[全24集][1080P][GB]';tid=self.finish(source,[PREFIX+f'[{n:02d}][1080P][GB].mp4' for n in range(1,25)])
        self.verify_downloads(tid,list(range(1,25)))

    def test_long_combined_pack_is_not_limited_to_two_or_one_hundred(self):
        source=PREFIX+'[001-111][1080P][GB][合集]';tid=self.finish(source,[source+'.mp4'])
        self.assertIn('S01E01-E111',self.store.one('SELECT name FROM transfer_files')['name'])
        self.verify_downloads(tid,list(range(1,112)))

    def test_pack_without_a_declared_range_uses_real_files_without_filling_gaps(self):
        source=PREFIX+'[合集][1080P][GB]';tid=self.finish(source,[PREFIX+f'[{n}][1080P][GB].mp4' for n in (15,17,20)])
        self.verify_downloads(tid,[15,17,20])
        plan=self.app.organizer.preview(self.user,tid)
        self.assertEqual(plan['coverage']['recognized'],[15,17,20]);self.assertIsNone(plan['coverage']['complete'])

    def test_pack_missing_a_declared_episode_never_claims_complete(self):
        source=PREFIX+'[01-12][1080P][GB][合集]';tid=self.finish(source,[PREFIX+f'[{n:02d}][1080P][GB].mp4' for n in range(1,12)])
        plan=self.app.organizer.preview(self.user,tid);self.assertEqual(plan['coverage']['missing'],[12])
        with self.assertRaises(AppError) as error:self.app.organizer.apply(self.user,tid,plan['digest'])
        self.assertEqual(error.exception.code,'BATCH_EPISODES_MISSING')
        self.assertFalse(plan['coverage']['complete']);self.assertEqual(self.store.one('SELECT status FROM transfer_naming')['status'],'REVIEW')
        self.assertFalse(self.app.layout.ready(tid));self.assertTrue(all('Chiramune' in r['name'] for r in self.store.all('SELECT name FROM transfer_files')))

    def test_late_pack_file_is_refreshed_and_completed_without_resubmitting(self):
        source=PREFIX+'[01-12][1080P][GB][合集]';tid=self.finish(source,[PREFIX+f'[{n:02d}][1080P][GB].mp4' for n in range(1,12)])
        task=self.store.one('SELECT * FROM transfers WHERE id=?',(tid,));ids={r['id'] for r in self.store.all('SELECT id FROM transfer_files')}
        self.app.library.request(self.user,tid);self.app.library.tick();self.assertEqual(self.store.all('SELECT * FROM library_tasks'),[])
        self.state.files[task['task_cid']].append({'name':PREFIX+'[12][1080P][GB].mp4','size':len(PAYLOAD),'is_dir':False,'fid':task['task_cid']+'999'})
        with self.store.transaction() as db:db.execute('UPDATE transfer_naming SET updated_at=0 WHERE transfer_id=?',(tid,))
        self.app.organizer.tick();self.app.layout.tick()
        self.assertTrue(ids<={r['id'] for r in self.store.all('SELECT id FROM transfer_files')})
        self.verify_downloads(tid,list(range(1,13)))

    def test_pack_keeps_actual_subtitle_versions_and_resolutions_per_file(self):
        source=PREFIX+'[01-03][1080P][简繁合集]';names=[PREFIX+f'[{n}][{res}][{sub}].mp4' for n in (1,2,3) for res,sub in [('1080P','GB'),('720P','BIG5')]]
        tid=self.finish(source,names);files=[r['name'] for r in self.store.all('SELECT name FROM transfer_files')]
        self.assertEqual(sum('[CHS] [1080p]' in name for name in files),3)
        self.assertEqual(sum('[CHT] [720p]' in name for name in files),3)
        self.verify_downloads(tid,[1,2,3])

    def test_pack_episode_offset_applies_once_to_each_real_file(self):
        self.naming_rule={'episode_offset':14}
        source=PREFIX+'[01-03][1080P][GB][合集]';tid=self.finish(source,[PREFIX+f'[{n}][1080P][GB].mp4' for n in (1,2,3)])
        self.verify_downloads(tid,[15,16,17])
        self.assertTrue(all('S01E'+str(n) in r['name'] for n,r in zip((15,16,17),self.store.all('SELECT name FROM transfer_files ORDER BY name'))))

    def test_sonarr_outage_is_optional_but_identity_conflict_still_blocks(self):
        self.app.sonarr.verify=lambda *a:(_ for _ in ()).throw(ProviderError('UPSTREAM_UNAVAILABLE'))
        source=PREFIX+'[17][1080P][GB].mp4';tid=self.finish(source,[source]);self.verify_downloads(tid,[17])
        self.assertTrue(self.store.one("SELECT 1 FROM diagnostic_logs WHERE event='SONARR_CHECK_UNAVAILABLE'"))

    def test_missing_title_review_then_manual_movie_retry(self):
        self.work.update(media_type='movie',tmdb_season=None,tmdb_mapping={'status':'linked','type':'movie','id':261343})
        self.catalog.public_tmdb_data=lambda *args:{}
        self.catalog.tmdb_display=lambda *args:''
        self.catalog.public_bangumi_data=lambda *args:{}
        source='[Group] Untrusted Release [1080p].mp4'
        tid=self.finish(source,[source])
        self.assertEqual(self.store.one('SELECT status FROM transfer_naming')['status'],'REVIEW')
        self.assertEqual(self.store.one('SELECT name FROM transfer_files')['name'],source)
        self.assertFalse(self.store.one('SELECT 1 FROM library_items'))
        route='/api/transfers/'+tid+'/rename'
        self.catalog.public_tmdb_data=lambda *args:{'id':261343,'original_title':'Ave Mujica'}
        status,plan,_=self.request('POST',route,{'preview':True})
        self.assertEqual(status,200,plan)
        self.assertEqual(self.store.one('SELECT name FROM transfer_files')['name'],source)
        status,result,_=self.request('POST',route,{'digest':plan['digest']})
        self.assertEqual(status,200,result)
        self.app.layout.tick()
        self.assertEqual(self.app.layout.row(tid)['status'],'PUBLISHED')
        self.assertEqual(self.store.one('SELECT name FROM transfer_files')['name'],'Ave Mujica [Group] [1080p].mp4')
        self.assertIsNone(self.store.one('SELECT error_code FROM transfers')['error_code'])
        self.assertFalse(self.store.one('SELECT 1 FROM library_items'))

    def test_only_verified_tmdb_title_can_supply_romanized_name(self):
        self.catalog.public_tmdb_data=lambda *a:{}
        with self.assertRaises(AppError) as error:series_title(self.catalog,self.work)
        self.assertEqual(error.exception.code,'TMDB_CHINESE_TITLE_REQUIRED')
        self.work['series_title']='Chiramune'
        self.assertEqual(series_title(self.catalog,self.work),'Chiramune')
        for bad in ({'tmdb_id':999,'title':'Wrong'},{'media_type':'movie','title':'Wrong'}):
            self.catalog.public_tmdb_data=lambda *a:bad
            with self.assertRaises(AppError):series_title(self.catalog,self.work)

    def test_confirmed_bangumi_name_is_audited_fallback_when_tmdb_chinese_is_absent(self):
        self.catalog.public_tmdb_data=lambda *a:{}
        self.catalog.public_bangumi_data=lambda ident:{'name_cn':'确认为中文标题'} if ident=='3774' else {}
        self.work['provider_ids']={'bangumi':'3774'}
        details=series_name_details(self.catalog,self.work)
        self.assertEqual(details,{'name':'确认为中文标题','source':'bangumi','tmdb_id':'261343','type':'tv'})

    def test_bangumi_fallback_requires_matching_tmdb_link(self):
        self.catalog.public_tmdb_data=lambda *a:{}
        self.catalog.public_bangumi_data=lambda ident:{'name_cn':'另一个作品'}
        self.work['provider_ids']={'bangumi':'3774'}
        self.work['tmdb_mapping']={**self.work['tmdb_mapping'],'id':999}
        with self.assertRaises(AppError):series_name_details(self.catalog,self.work)

    def test_sonarr_episode_conflict_preserves_original_file(self):
        before=self.state.rename_count
        self.app.sonarr.verify=lambda *a:(_ for _ in ()).throw(AppError('SONARR_EPISODE_MISMATCH','集号冲突',409))
        source=PREFIX+'[17][1080P][GB].mp4';self.finish(source,[source])
        self.assertEqual(self.store.one('SELECT status FROM transfer_naming')['status'],'REVIEW')
        self.assertEqual(self.store.one('SELECT name FROM transfer_files')['name'],source)
        self.assertEqual(self.state.rename_count,before)

    def test_legacy_range_review_recovers_without_a_second_cloud_job(self):
        source=PREFIX+'[15-16][1080P][GB][MP4]';tid=self.finish(source,[source+'.mp4'],legacy_review=True)
        self.verify_downloads(tid,[15,16]);self.assertEqual(self.store.one('SELECT status FROM transfer_naming')['status'],'DONE')

    def test_explicit_file_season_conflict_is_not_guessed_as_first_season(self):
        source=PREFIX+'[17][1080P][GB].mp4';self.finish(source,[PREFIX+'S02E17[1080P][GB].mp4'])
        self.assertEqual(self.store.one('SELECT status FROM transfer_naming')['status'],'REVIEW')
        self.assertIn('S02E17',self.store.one('SELECT name FROM transfer_files')['name'])

    def test_public_tmdb_snapshot_has_exact_chiramune_chinese_name(self):
        from mikan115.catalog import Catalog
        self.catalog.seed.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(self.catalog.seed,isolation_level=None)) as db:
            db.execute('CREATE TABLE provider_metadata(provider,external_id,payload)')
            db.execute('INSERT INTO provider_metadata VALUES(?,?,?)',('TMDB','261343',json.dumps({
                'id':261343,'media_type':'tv','name':TITLE})))
        self.catalog.public_tmdb_data=Catalog.public_tmdb_data.__get__(self.catalog,Catalog)
        self.assertEqual(series_title(self.catalog,self.work),TITLE)
