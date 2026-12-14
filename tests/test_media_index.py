import hashlib
import json
import unittest

from mikan115.errors import ProviderError
from mikan115.media_index import MediaIndex


class MediaIndexTest(unittest.TestCase):
    def test_hash_chain_and_exact_provider_identity_are_required(self):
        key='al-17'
        bucket=hashlib.sha256(key.encode()).hexdigest()[:2]
        release='rel-0123456789abcdef'
        bodies={}
        def put(path,value):
            raw=json.dumps(value).encode();bodies[path]=raw
            return {'path':path.split(release+'/')[-1], 'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()}
        record=put(f'releases/{release}/media/{bucket}/{key}.json',{
            'mediaKey':key,'kind':'ANIME','ids':{'anilist':17,'bangumi':100},
            'images':{'poster':{'url':'https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/17.jpg'}}})
        manifest=put(f'releases/{release}/manifests/media/{bucket}.json',{'files':[{**record,'key':key}]})
        root=put(f'releases/{release}/manifest.json',{'releaseId':release,'contract':'anilife.media','manifests':{'media':{'files':[manifest]}}})
        put('manifest.json',{'releaseId':release,'contract':'anilife.media',
            'releaseManifest':f'releases/{release}/manifest.json','manifestSha256':root['sha256']})
        class HTTP:
            def bytes(self,method,url,**kwargs):return bodies[url.removeprefix(MediaIndex.base)]
        provider=MediaIndex(HTTP())
        self.assertTrue(provider.fetch({'provider_ids':{'anilist':'17','bangumi':'100'}})['images']['poster'])
        with self.assertRaises(ProviderError) as mismatch:
            provider.fetch({'provider_ids':{'anilist':'17','bangumi':'101'}})
        self.assertEqual(mismatch.exception.code,'MEDIA_INDEX_ID_MISMATCH')
        bodies[f'releases/{release}/media/{bucket}/{key}.json']+=b' '
        with self.assertRaises(ProviderError) as corrupt:provider.fetch({'provider_ids':{'anilist':'17'}})
        self.assertEqual(corrupt.exception.code,'MEDIA_INDEX_INTEGRITY')

    def test_missing_release_record_is_not_an_identity_error(self):
        provider=MediaIndex()
        provider.record=lambda *_:{}
        self.assertEqual(provider.fetch({'provider_ids':{'anilist':'17'}}),{})
