import pathlib
import tempfile
import unittest

from mikan115.errors import ProviderError
from mikan115.public_presentation import PublicOverview
from mikan115.store import Store


class FakeHTTP:
    def __init__(self, response=None, error=None):
        self.response=response;self.error=error;self.calls=[]

    def json(self, method, url, **kwargs):
        self.calls.append((method,url,kwargs))
        if self.error:raise self.error
        return self.response


class PublicOverviewTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.store=Store(pathlib.Path(self.temp.name))

    def tearDown(self):self.temp.cleanup()

    def test_exact_bangumi_id_fetches_and_caches_chinese_summary(self):
        http=FakeHTTP({'id':624085,'summary':'这是一个公开的中文简介。','images':{'large':'https://lain.bgm.tv/pic/cover/l/c6/8d/624085_5dXDL.jpg'}})
        client=PublicOverview(self.store,http,ttl=600)
        self.assertEqual(client.refresh('624085'),'这是一个公开的中文简介。')
        self.assertEqual(client.cached('624085'),'这是一个公开的中文简介。')
        self.assertEqual(http.calls[0][1],'https://api.bgm.tv/v0/subjects/624085')
        self.assertEqual(client.refresh('624085'),'这是一个公开的中文简介。')
        self.assertEqual(len(http.calls),1)

    def test_keeps_chinese_when_bangumi_includes_the_japanese_original(self):
        chinese='少女在未來城鎮和朋友一起冒險。'
        japanese='少女はその町で出会った友達といっしょにいろいろな場所を旅していきます。新しい仲間との物語です。'
        http=FakeHTTP({'id':624085,'summary':chinese+'\r\n\r\n'+japanese})
        client=PublicOverview(self.store,http)
        self.assertEqual(client.refresh('624085'),'少女在未来城镇和朋友一起冒险。')

    def test_same_response_caches_exact_cover_without_duplicate_fetch(self):
        large='https://lain.bgm.tv/pic/cover/l/c6/8d/624085_5dXDL.jpg'
        medium='https://lain.bgm.tv/pic/cover/m/c6/8d/624085_5dXDL.jpg'
        http=FakeHTTP({'id':624085,'summary':'这是一个公开的中文简介。',
                       'images':{'large':large,'medium':medium,'small':'https://invalid.example/pic/cover/foreign.jpg'}})
        client=PublicOverview(self.store,http,ttl=600)
        result=client.refresh('624085',need_poster=True)
        self.assertEqual(result['poster_url'],large)
        self.assertEqual(client.cached_poster('624085'),large)
        self.assertEqual(client.cached_poster_urls('624085'),[large,medium])
        self.assertEqual(client.cached_posters(['624085']),{'624085':large})
        self.assertFalse(client.should_refresh('624085',need_overview=True,need_poster=True))
        self.assertEqual(len(http.calls),1)

    def test_foreign_summary_does_not_replace_stale_chinese_text(self):
        self.store.cache_set('bangumi:overview-zh:624085','旧的中文简介。',-1)
        http=FakeHTTP({'id':624085,'summary':'これは日本語の概要です。','images':{}})
        client=PublicOverview(self.store,http,retry_ttl=600)
        self.assertEqual(client.refresh('624085'),'旧的中文简介。')
        self.assertEqual(client.cached('624085',stale=True),'旧的中文简介。')
        self.assertEqual(client.refresh('624085'),'旧的中文简介。')
        self.assertEqual(len(http.calls),1)

    def test_upstream_failure_keeps_stale_text_and_uses_retry_window(self):
        self.store.cache_set('bangumi:overview-zh:624085','旧的中文简介。',-1)
        http=FakeHTTP(error=ProviderError('UPSTREAM_UNAVAILABLE','暂不可用'))
        client=PublicOverview(self.store,http,retry_ttl=600)
        self.assertEqual(client.refresh('624085'),'旧的中文简介。')
        self.assertFalse(client.should_refresh('624085'))
        self.assertEqual(client.refresh('624085'),'旧的中文简介。')
        self.assertEqual(len(http.calls),1)

    def test_blank_legacy_cache_is_refreshed_and_invalid_cover_is_rejected(self):
        self.store.cache_set('bangumi:overview-zh:624085','',600)
        self.store.cache_set('bangumi:poster:624085','https://lain.bgm.tv/pic/cover/0.jpg',600)
        http=FakeHTTP({'id':624085,'summary':'新的中文简介。','images':{'large':'https://lain.bgm.tv/pic/cover/0.jpg','medium':'https://lain.bgm.tv/r/800/pic/cover/l/c6/8d/624085_5dXDL.jpg'}})
        client=PublicOverview(self.store,http,ttl=600)
        self.assertTrue(client.should_refresh('624085',need_overview=True,need_poster=True))
        result=client.refresh('624085',need_poster=True)
        self.assertEqual(result['overview'],'新的中文简介。')
        self.assertEqual(result['poster_url'],'https://lain.bgm.tv/r/800/pic/cover/l/c6/8d/624085_5dXDL.jpg')

    def test_cover_allowlist_rejects_credentials_queries_fragments_and_zero(self):
        good='https://lain.bangumi.tv/pic/cover/l/c6/8d/624085_5dXDL.jpg'
        self.assertEqual(PublicOverview.poster_url(good),good)
        for url in [
            'https://user:pass@lain.bgm.tv/pic/cover/a.jpg',
            'https://lain.bgm.tv/pic/cover/a.jpg?x=1',
            'https://lain.bgm.tv/pic/cover/a.jpg#fragment',
            'http://lain.bgm.tv/pic/cover/a.jpg',
            'https://lain.bgm.tv/pic/cover/0.jpg',
            'https://example.com/pic/cover/a.jpg',
            'https://lain.bgm.tv/r/0/pic/cover/a.jpg',
            'https://lain.bgm.tv/images/a.jpg',
        ]:self.assertEqual(PublicOverview.poster_url(url),'')

    def test_wrong_id_response_is_not_cached(self):
        http=FakeHTTP({'id':624086,'summary':'错误作品'})
        client=PublicOverview(self.store,http,retry_ttl=600)
        self.assertEqual(client.refresh('624085'),'')
        self.assertEqual(client.cached('624085',stale=True),'')

    def test_detail_accepts_public_arrays_and_retries_partial_outages(self):
        class DetailHTTP:
            def __init__(self):self.episode_failure=False
            def json(self,method,url,*,allow_list=False,**kwargs):
                if url.endswith('/624085'):return {'id':624085,'type':2,'eps_count':1}
                if url.endswith('/characters') and allow_list:return [{'id':10,'name':'角色'}]
                if url.endswith('/subjects') and allow_list:return [{'id':20,'name':'前传'}]
                if '/episodes?' in url and 'subject_id=624085' in url:
                    if self.episode_failure:raise ProviderError()
                    return {'data':[{'id':30,'sort':1,'name_cn':'第一集'},{'id':31,'sort':1.5}]}
                raise ProviderError('UPSTREAM_INVALID_JSON')
        http=DetailHTTP()
        client=PublicOverview(self.store,http)
        result=client.refresh_detail('624085',ttl=0)
        self.assertTrue(result['complete'])
        self.assertEqual(result['characters'][0]['id'],10)
        self.assertEqual(result['relations'][0]['id'],20)
        self.assertEqual([item['episode_number'] for item in result['episodes']],[1])
        http.episode_failure=True
        partial=client.refresh_detail('624085')
        self.assertFalse(partial['complete'])
        self.assertEqual(partial['episodes'],result['episodes'])
        self.assertFalse(client.should_refresh_detail('624085'))

    def test_large_subject_fallback_is_cached_once_and_paged(self):
        class EpisodeHTTP:
            def __init__(self):self.calls=[]
            def json(self,method,url,**kwargs):
                self.calls.append(url)
                if '/v0/episodes' in url:raise ProviderError()
                return {'id':975,'type':2,'eps':[{'id':episode,'sort':episode,'type':0,
                    'name_cn':'正片','duration':'24m'} for episode in range(1,101)]
                    + [{'sort':101,'type':1,'name_cn':'特别节目'}]}
        http=EpisodeHTTP();client=PublicOverview(self.store,http)
        first=client.fetch_episode_page('975',0,24)
        second=client.fetch_episode_page('975',24,24)
        self.assertEqual((len(first['episodes']),second['total']),(24,100))
        self.assertEqual([row['episode_number'] for row in second['episodes']],list(range(25,49)))
        self.assertEqual(second['episodes'][0]['duration'],24)
        self.assertEqual(len(http.calls),2)

    def test_invalid_ids_never_call_public_source(self):
        http=FakeHTTP({'id':1,'summary':'不应请求'})
        client=PublicOverview(self.store,http)
        self.assertEqual(client.refresh('624085x'),'')
        self.assertEqual(client.cached('624085x'),'')
        self.assertEqual(http.calls,[])

    def test_exact_subject_detail_is_cached_separately_for_relations(self):
        response={'id':624085,'type':2,'eps_count':12,
                  'relations':[{'id':624086,'relation':'续作','name_cn':'下一季'}],
                  'characters':[{'id':1,'name':'角色'}]}
        http=FakeHTTP(response)
        client=PublicOverview(self.store,http)
        result=client.refresh_detail('624085')
        self.assertEqual(result['eps_count'],12)
        self.assertEqual(client.cached_detail('624085')['relations'][0]['id'],624086)
        calls_after=len(http.calls)
        self.assertGreaterEqual(calls_after,2)
        self.assertEqual(client.refresh_detail('624085')['id'],624085)
        self.assertEqual(len(http.calls),calls_after)


if __name__=='__main__':unittest.main()
