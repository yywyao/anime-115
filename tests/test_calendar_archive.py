from datetime import date, datetime, timezone
import hashlib
import json
import shutil
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile, ZipInfo

from mikan115 import calendar_archive
from mikan115.catalog import Catalog
from mikan115.collections import Collections
from mikan115.config import Config
from mikan115.errors import ProviderError
from mikan115.release_calendar import ReleaseCalendar
from mikan115.store import Store


class CalendarArchiveTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.store=Store(self.root/'data')
        self.catalog=Catalog(self.store,Config(self.root,self.root/'data'))
        self.addCleanup(self.catalog.close)
        self.calendar=ReleaseCalendar(self.store,self.catalog,Collections(self.store,self.catalog,Mock()))
        self.first=date(2026,12,1)
        self.last=date(2027,2,1)

    @staticmethod
    def episode(eid, day, *, subject=301, ordinal=1, kind=0):
        return {'id':eid,'subject_id':subject,'sort':ordinal,'type':kind,'airdate':day}

    def archive(self, stamp, episodes):
        name=f'dump-{stamp}.210431Z.zip'
        target=self.root/name
        subjects=[{'id':301,'name_cn':'动画','date':'2026-12-01','nsfw':False,'type':2},
                  {'id':302,'name_cn':'真人作品','date':'2026-12-01','nsfw':False,'type':6},
                  {'id':303,'name_cn':'成人作品','date':'2026-12-01','nsfw':True,'type':2},
                  {'id':363612,'name_cn':'试用条目','date':'2026-12-01','nsfw':False,'type':2}]
        with ZipFile(target,'w') as handle:
            handle.writestr(ZipInfo('subject.jsonlines'),'\n'.join(json.dumps(row) for row in subjects))
            handle.writestr(ZipInfo('episode.jsonlines'),'\n'.join(json.dumps(row) for row in episodes))
        metadata={'name':name,'browser_download_url':calendar_archive.ASSET+name,'size':target.stat().st_size,
                  'digest':'sha256:'+hashlib.sha256(target.read_bytes()).hexdigest()}
        return target,metadata

    def load(self, stamp, episodes):
        path,manifest=self.archive(stamp,episodes)
        return calendar_archive.load_archive(self.store,path,manifest,self.first,self.last)

    def test_cold_open_month_rechecks_before_first_archive_job(self):
        from dataclasses import replace
        self.catalog.config=replace(self.catalog.config,catalog_auto_update=True)
        self.assertEqual(self.calendar.list('2020-10')['retry_after'],15)
        self.catalog.config=replace(self.catalog.config,catalog_auto_update=False)
        self.assertIsNone(self.calendar.list('2020-10')['retry_after'])

    def test_provenance_filter_precision_and_idempotence(self):
        data=[self.episode(50,'2026-12-01'), self.episode(51,'2026-12-31',ordinal=2),
              self.episode(52,'2027-01-01',ordinal=3), self.episode(53,'2026-12',ordinal=4),
              self.episode(54,'2026-12-05',ordinal=4,kind=1), self.episode(55,'2026-12-01',subject=302),
              self.episode(56,'2026-12-01',subject=303)]
        receipt=self.load('2026-12-01',data)
        self.assertEqual(receipt['episodes'],3)
        self.assertTrue(self.load('2026-12-01',data)['unchanged'])
        day_rows=[e for e in self.calendar.list('2026-12')['events'] if e['date'].startswith('2026-12-')]
        self.assertEqual([row['episode_id'] for row in day_rows],[50,51])
        self.assertTrue(all(row['time'] is None and row['date_precision']=='day' and
                            row['date_source']==calendar_archive.ARCHIVE for row in day_rows))
        self.assertFalse(self.calendar.list('2026-12')['complete'])
        self.catalog.save_works([{'id':'local','title':'动画','provider_ids':{'bangumi':'301'},'year':2026,'release_season':'秋'}])
        with self.store.transaction() as db:
            db.execute('INSERT INTO users VALUES(1,?,?,0,0,0)',('user','unused'))
        self.calendar.collections.save(1,'local',{'state':3})
        self.store.set_setting('calendar_timezone:1','UTC-08:00')
        selected=[row for row in self.calendar.list('2026-12','collection',{'id':1})['events'] if row['episode_id']==50]
        self.assertEqual([(row['date'],row['time']) for row in selected],[('2026-12-01',None)])

    def test_new_partial_year_suspends_conflicting_day_but_does_not_erase_it(self):
        self.load('2026-12-01',[self.episode(50,'2026-12-25')])
        self.load('2026-12-08',[self.episode(50,'2099')])
        self.assertEqual(self.calendar.list('2026-12')['events'],[])
        self.assertEqual(self.store.one('SELECT air_date FROM calendar_bangumi_dates')['air_date'],'2026-12-25')
        self.load('2026-12-15',[self.episode(50,'2026-12-30')])
        self.assertEqual([e['date'] for e in self.calendar.list('2026-12')['events']],['2026-12-30'])
        with patch.object(calendar_archive.time,'time',return_value=datetime(2026,12,17,tzinfo=timezone.utc).timestamp()):
            calendar_archive.write_live(self.store,'301',[{'bangumi_episode_id':50,'episode_number':1,'air_date':''}])
            self.assertEqual(len(self.calendar.list('2026-12')['events']),1)
            calendar_archive.write_live(self.store,'301',[{'bangumi_episode_id':50,'episode_number':1,'air_date':'2027-01'}])
            self.assertEqual(self.calendar.list('2026-12')['events'],[])

    def test_failed_integrity_check_leaves_previous_rows(self):
        self.load('2026-12-01',[self.episode(50,'2026-12-01')])
        path,manifest=self.archive('2026-12-08',[self.episode(50,'2026-12-12')])
        manifest['digest']='sha256:'+'0'*64
        with self.assertRaisesRegex(ValueError,'SHA-256'):
            calendar_archive.load_archive(self.store,path,manifest,self.first,self.last)
        self.assertEqual(self.calendar.list('2026-12')['events'][0]['date'],'2026-12-01')

    def test_scheduled_manifest_skips_repeat_and_keeps_last_on_corruption(self):
        feeds=Mock(folder=self.root)
        first,manifest=self.archive('2026-12-01',[self.episode(50,'2026-12-25')])
        feeds.get.return_value=manifest
        now=datetime(2026,12,12,tzinfo=timezone.utc).timestamp()
        config=Config(self.root,self.root/'data',catalog_auto_update=True)
        cat=Catalog(self.store,config,clock=lambda:now)
        self.addCleanup(cat.close)
        def copy(path,size,stopped):
            self.assertEqual(calendar_archive.sync_archive(cat,feeds),'not_due')
            shutil.copyfile(first,path)
        with patch.object(calendar_archive,'download_archive',side_effect=copy) as download:
            self.assertEqual(calendar_archive.sync_archive(cat,feeds),'updated')
            self.assertEqual(calendar_archive.sync_archive(cat,feeds),'not_due')
            now+=86400
            self.assertEqual(calendar_archive.sync_archive(cat,feeds),'unchanged')
            self.assertEqual(download.call_count,1)
            now+=86400
            _,newer=self.archive('2026-12-08',[self.episode(50,'2026-12-30')])
            feeds.get.return_value=newer
            self.assertEqual(calendar_archive.sync_archive(cat,feeds),'failed')
            now+=86400
            feeds.get.side_effect=TimeoutError
            self.assertEqual(calendar_archive.sync_archive(cat,feeds),'failed')
            self.assertEqual(download.call_count,2)
        self.assertEqual(self.calendar.list('2026-12')['events'][0]['date'],'2026-12-25')
        self.assertEqual(self.store.one('SELECT failures FROM catalog_sync WHERE key=?',(calendar_archive.JOB,))['failures'],2)

    def test_resume_rejects_wrong_offset_or_oversized_response(self):
        from io import BytesIO
        def response(code,body,span=''):
            result=BytesIO(body)
            result.status=code
            result.headers={'Content-Range':span}
            return result
        for suffix,second,ok in [('good',response(206,b'cd','bytes 2-3/4'),True),
                                 ('offset',response(206,b'ab','bytes 0-1/4'),False),
                                 ('large',response(206,b'cde','bytes 2-3/4'),False)]:
            path=self.root/suffix
            with self.subTest(suffix), patch('urllib.request.build_opener') as opener, patch.object(calendar_archive.time,'sleep'):
                opener.return_value.open.side_effect=[response(200,b'ab'),second]
                if ok:
                    calendar_archive.download_archive(path,4,lambda:False)
                    self.assertEqual(path.read_bytes(),b'abcd')
                else:
                    with self.assertRaises(ValueError):
                        calendar_archive.download_archive(path,4,lambda:False)

    def test_designated_sandbox_is_excluded_even_if_previously_imported(self):
        receipt = self.load('2026-12-01', [self.episode(50, '2026-12-01'),
                                           self.episode(51, '2026-12-01', subject=363612)])
        self.assertEqual(receipt['episodes'], 1)
        self.assertEqual(receipt['excluded_sandbox_episodes'], 1)
        with self.store.transaction() as db:
            db.execute('INSERT INTO calendar_bangumi_subjects VALUES(?,?,?,?)', (363612, '试用条目', '2026-12-01', 1))
            db.execute('INSERT INTO calendar_bangumi_dates VALUES(?,?,?,?,?,?)',
                       (363612, 51, 1, '2026-12-01', calendar_archive.ARCHIVE, 1))
        self.catalog.save_works([{'id':'sandbox','title':'试用条目','provider_ids':{'bangumi':'363612'},
                                 'year':2026,'release_season':'秋'}])
        self.assertEqual([e['episode_id'] for e in self.calendar.list('2026-12')['events']], [50])

    def test_online_reschedule_survives_restart_and_older_archive(self):
        self.load('2026-12-01',[self.episode(50,'2026-12-22')])
        observed=datetime(2027,1,2,tzinfo=timezone.utc).timestamp()
        self.catalog.public_overview.http=Mock()
        self.catalog.public_overview.http.json.return_value={'total':1,'data':[self.episode(50,'2027-01-12')]}
        with patch.object(calendar_archive.time,'time',return_value=observed):
            self.calendar.fetch_episode_index('301')
        self.load('2026-12-08',[self.episode(50,'2026-12-29')])
        self.catalog.public_overview.http.json.side_effect=ProviderError('UPSTREAM_UNAVAILABLE','offline')
        self.calendar.fetch_episode_index('301')
        reopened=Store(self.root/'data')
        other=Catalog(reopened,Config(self.root,self.root/'data'))
        self.addCleanup(other.close)
        reading=ReleaseCalendar(reopened,other,Collections(reopened,other,Mock()))
        self.assertEqual(reading.list('2026-12')['events'],[])
        self.assertEqual([(row['episode_id'],row['date'],row['date_source']) for row in reading.list('2027-01')['events']],
                         [(50,'2027-01-12',calendar_archive.LIVE)])

    def test_announced_episodes_fill_gaps_and_make_way_for_verified_bangumi_dates(self):
        self.load('2026-12-01',[])
        source='https://example.com/verified-full-season-release'
        entries=[(1,None,'2026-12-10'),(2,602,'2026-12-10')]
        self.assertEqual(calendar_archive.write_announced(self.store,301,2,source,entries),2)
        self.assertEqual(calendar_archive.write_announced(self.store,301,2,source,entries),0)
        events=self.calendar.list('2026-12')['events']
        self.assertEqual([(e['episode'],e['episode_id'],e['season'],e['date_source']) for e in events],
                         [(1,None,2,calendar_archive.ANNOUNCED),(2,602,2,calendar_archive.ANNOUNCED)])
        self.assertTrue(all(e['source_url']==source and e['date_precision']=='day' for e in events))
        calendar_archive.write_live(self.store,301,[{'bangumi_episode_id':601,'episode_number':1,'air_date':'2027-02-05'}])
        self.assertEqual([e['episode'] for e in self.calendar.list('2026-12')['events']],[2])
        events=self.calendar.list('2027-02')['events']
        self.assertEqual([(e['episode_id'],e['date_source']) for e in events],[(601,calendar_archive.LIVE)])
