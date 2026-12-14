import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock,patch

from mikan115 import tmdb_paths
from mikan115.errors import ProviderError
from mikan115.metadata import Metadata
from mikan115.store import Store
from tools import fill_posters as tool


class PosterTool(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.store=Store(self.root)
        self.api=Mock()
        self.api.call.return_value={'id':44,'season_number':2,'poster_path':'/default.jpg',
            'images':{'id':44,'posters':[
                {'file_path':'/ja.jpg','iso_639_1':'ja','width':400,'height':600},
                {'file_path':'/unknown.jpg','width':400,'height':600},
                {'file_path':'/ok.jpg','iso_639_1':None,'width':400,'height':600}]}}
        self.add('older',2025,71)
        self.add('newer',2026,72)
        self.add('outside',2023,73)

    def add(self,name,year,ident,subject='42'):
        work={'id':name,'year':year,'provider_ids':{'bangumi':subject,'tmdb':str(ident)},
              'tmdb_mapping':{'type':'tv','id':ident,'season':2,'status':'linked'}}
        with self.store.transaction() as db:
            db.execute('INSERT INTO catalog_works VALUES(?,?,?,?,?,?,?,?)',
                       (name,'',name,year,'',1,json.dumps(work),time.time()))

    def queue(self):
        with self.store.transaction() as db:
            return [(y,s) for y,s,r in tool.plan(db,[2025,2026],time.time()) if r=='pending']

    def test_preview_daily_and_conflicts(self):
        self.add('conflict',2026,72,'99')
        self.assertEqual([y for y,s in self.queue()],[2025])
        with patch.object(sys,'argv',['fill_posters','--data',str(self.root),'--daily']),patch.object(tool,'Store') as store:
            output=io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(tool.main(),0)
            self.assertEqual(len(output.getvalue().splitlines()),1)
            store.assert_not_called()

    def test_checkpoint_and_cached_fields_survive_reopen(self):
        queue=self.queue()
        self.assertEqual([y for y,s in queue],[2026,2025])
        scope=queue[0][1]
        self.store.cache_set(tmdb_paths.cache_key(scope),{'scope':list(scope),'episodes':[{'id':7}],
            'posters':[{'file_path':'/legacy.jpg'}]})
        self.assertEqual(tool.run(self.store,self.api,queue,1,10),0)
        self.store=Store(self.root)
        saved=tmdb_paths.load(self.store,scope)
        self.assertEqual(saved['episodes'],[{'id':7}])
        self.assertEqual([p['file_path'] for p in saved['posters']],['/ok.jpg','/legacy.jpg'])
        self.assertEqual(self.queue(),queue[1:])
        self.assertEqual(tool.fill(self.store,self.api,scope),'candidate')
        self.api.call.assert_called_once()

    def test_rate_limit_retry_and_spacing(self):
        error=ProviderError();error.provider_status=429;error.retry_after='121'
        self.api.call.side_effect=error
        queue=self.queue()
        self.assertEqual(tool.run(self.store,self.api,queue,2,10),2)
        self.assertGreater(self.store.cache_get(Metadata.RATE_LIMIT_KEY),time.time()+115)
        self.assertEqual(self.queue(),queue)
        self.assertEqual(tool.run(self.store,self.api,queue,2,10),2)
        self.api.call.assert_called_once()
        self.store.cache_set(Metadata.RATE_LIMIT_KEY,0,0)
        self.api.call.side_effect=None
        sleep=Mock()
        self.assertEqual(tool.run(self.store,self.api,self.queue(),2,15,sleep),0)
        sleep.assert_called_once_with(15)
        self.assertEqual(self.queue(),[])

    def test_wrong_season_and_default_only_are_not_imported(self):
        queue=self.queue()
        self.api.call.side_effect=[{'id':44,'season_number':1},
                                   {'id':55,'season_number':2,'poster_path':'/default.jpg'}]
        tool.run(self.store,self.api,queue,2,10,Mock())
        for _,scope in queue:
            self.assertFalse(tmdb_paths.load(self.store,scope))
        self.assertEqual(self.queue(),[])

