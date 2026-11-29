import json
from pathlib import Path
import tempfile
import unittest

from mikan115 import releases
from mikan115.episode_alignment import evaluate, for_file
from mikan115.store import Store


class Catalog:
    def tmdb_scope(self,work):
        return 'tv','77',2,work.get('anchor')


class EpisodeAlignmentTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store=Store(Path(self.temp.name))
        self.catalog=Catalog()
        self.work={'episodes':[{'season_number':2,'episode_number':number,'air_date':'2026-10-01'}
                               for number in range(1,13)]}
        self.rule=releases.rules({'season':2,'allow_batches':True})

    def anchor(self,index,raw,target,group='7'):
        key=str(index)
        with self.store.transaction() as db:
            db.execute("""INSERT INTO transfers(id,account_uid,infohash,magnet,title,state,created_at,updated_at)
                       VALUES(?,'mock',?,'','','FILES_READY',0,0)""",(key,key))
            data=json.dumps({'scope_key':'tmdb:tv:77:s2','release':{'group_id':group}})
            db.execute("INSERT INTO transfer_naming VALUES(?,?,1,'DONE',NULL,0)",(key,data))
            db.execute("INSERT INTO rename_operations VALUES(?,?,?,?,3,'DONE',0,'2','3')",
                       (key,'file',raw,target))

    def test_confirmed_history_normalizes_three_episode_file_once(self):
        self.anchor(1,'[Fixture] Demo [25].mp4','测试作品 - S02E01.mp4')
        self.anchor(2,'[Fixture] Demo [26].mp4','测试作品 - S02E02.mp4')
        title='[Fixture] Demo [27-29].mp4'
        item={'title':title,'release':releases.parse(title,'7')}
        alignment=evaluate(self.store,self.catalog,self.work,item,self.rule)
        self.assertEqual(alignment['offset'],-24)
        item['release']['alignment']=alignment
        self.assertEqual(releases.episode_keys({**item,'scope_key':'tmdb:tv:77:s2'},self.rule),
                         ['tmdb:tv:77:s2:e3','tmdb:tv:77:s2:e4','tmdb:tv:77:s2:e5'])
        for text in (title,'S02E03-E05.mp4'):
            self.assertEqual(for_file(releases.parse(text),item['release'],self.rule),([3,4,5],2))
        self.assertEqual(evaluate(self.store,self.catalog,self.work,{'title':title,'release':releases.parse(title,'8')},self.rule),{})

    def test_conflicting_offsets_require_review_and_specials_do_not_supply_offsets(self):
        self.anchor(1,'Demo [25].mp4','测试作品 - S02E01.mp4')
        self.anchor(2,'Demo [26].mp4','测试作品 - S02E03.mp4')
        title='[Fixture] Demo [27].mp4'
        result=evaluate(self.store,self.catalog,self.work,{'title':title,'release':releases.parse(title,'7')},self.rule)
        self.assertEqual(result['state'],'review')
        special='[Fixture] Demo OVA [1].mp4'
        self.assertEqual(evaluate(self.store,self.catalog,self.work,{'title':special,'release':releases.parse(special,'7')},self.rule)['state'],'review')
