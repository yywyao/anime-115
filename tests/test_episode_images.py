import json
from pathlib import Path
import tempfile
import unittest

from mikan115.episode_images import EpisodeImages,episode_image_url
from mikan115.errors import ProviderError
from mikan115.store import Store


class EpisodeImageTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store=Store(Path(self.temp.name))
        self.provider=EpisodeImages(self.store)
        self.work={'provider_ids':{'anilist':'182255','mal':'59978','tvdb':'424536'},
                   'tmdb_mapping':{'status':'episode_scope','episode':29}}

    def test_exact_number_and_airdate_required_for_tvdb_still(self):
        image='https://artworks.thetvdb.com/banners/v4/episode/10719109/screencap/example.jpg'
        self.store.cache_set(self.provider.cache_key(self.work),{'anilist_id':'182255','episodes':[
            {'numbers':[1,29],'air_date':'2026-01-16','image':image}]})
        first={'episode_number':29,'air_date':'2026-01-16'}
        wrong_date={'episode_number':29,'air_date':'2023-09-29'}
        wrong_number={'episode_number':30,'air_date':'2026-01-16'}
        values=self.provider.attach(self.work,[first,wrong_date,wrong_number])
        self.assertEqual(values[0]['still_url'],image)
        self.assertNotIn('still_url',values[1])
        self.assertNotIn('still_url',values[2])
        other={'provider_ids':{'anilist':'154587'}}
        self.assertNotIn('still_url',self.provider.attach(other,[first])[0])
        changed={**self.work,'tmdb_mapping':{'status':'episode_scope','episode':38}}
        self.assertNotIn('still_url',self.provider.attach(changed,[first])[0])
        self.assertFalse(self.provider.fresh(changed))

    def test_mapping_disagreement_is_rejected(self):
        class HTTP:
            def json(self,*args,**kwargs):return {'mappings':{'anilist_id':182255,'mal_id':52991},'episodes':{}}
        provider=EpisodeImages(self.store,HTTP())
        provider.media_index.fetch=lambda *_:{}
        with self.assertRaises(ProviderError) as error:provider.fetch(self.work)
        self.assertEqual(error.exception.code,'ANIZIP_ID_MISMATCH')

    def test_media_index_position_is_converted_only_with_explicit_start(self):
        class HTTP:
            def json(self,*args,**kwargs):return {'mappings':{'anilist_id':182255},'episodes':{}}
        provider=EpisodeImages(self.store,HTTP())
        provider.media_index.fetch=lambda *_:{'episodes':[{'number':1,'airDate':'2026-01-16',
            'still':{'url':'https://image.tmdb.org/t/p/w500/ep29.jpg'}}]}
        provider.fetch(self.work)
        value=provider.attach(self.work,[{'episode_number':29,'bangumi_episode_number':1,'air_date':'2026-01-16'}])[0]
        self.assertEqual(value['still_url'],'https://image.tmdb.org/t/p/w780/ep29.jpg')

    def test_external_still_hosts_are_restricted(self):
        self.assertEqual(episode_image_url('https://evil.example/banners/episodes/1/a.jpg'),'')
        self.assertEqual(episode_image_url('https://artworks.thetvdb.com/banners/episodes/1/a.jpg?token=1'),'')
        self.assertEqual(episode_image_url('http://artworks.thetvdb.com/banners/episodes/1/a.jpg'),'')
