import time
from unittest.mock import patch

from mikan115 import releases
from mikan115.errors import AppError
from tests.test_workflow import Harness


class AutoDownloaderTests(Harness):
    endpoint = '/api/auto-downloader'

    def setUp(self):
        super().setUp()
        self.catalog.save_works([{'id': 'mikan:236', 'mikan_id': '236', 'title': 'Fixture Show',
            'series_title': 'Fixture Show', 'provider_ids': {'bangumi': '101'},
            'tmdb_id': 77, 'tmdb_season': 2, 'tmdb_mapping': {'status': 'linked', 'id': 77, 'type': 'tv', 'season': 2}}])
        self.app.rss.episode_aligner = None
        self.app.rss.collections = self.app.collections
        self.feeds = self.app.rss.feeds
        self.current = {'mikan': [], 'garden': []}
        self.read = patch.object(self.feeds, 'entries', side_effect=self.entries)
        self.read.start()
        self.addCleanup(self.read.stop)

    def entries(self, source):
        result = self.current[source.provider]
        if isinstance(result, Exception):
            raise result
        return [{**item, 'source_key': source.key, 'garden_subject_id': source.subject_id} for item in result]

    @staticmethod
    def release(episode, ident, provider='mikan', published=None, size=512_000_000):
        title = f'[Fixture] Fixture Show S02E{episode:02d} [1080p][简日]'
        return {'key': format(ident, '064x'), 'legacy_key': format(ident, '064x'), 'title': title,
                'release': releases.parse(title, '7' if provider == 'mikan' else 'garden:fixture'),
                'published_at': published, 'size': size, 'provider': provider, 'bangumi_id': '236' if provider == 'mikan' else '',
                'infohash': format(ident, '040x'), 'magnet': 'magnet:?xt=urn:btih:' + format(ident, '040x'), 'torrent': ''}

    def command(self, name, **args):
        code, data, _ = self.request('POST', self.endpoint, {'action': name, **args})
        return code, data

    def save(self, **values):
        ident = values.pop('id', None)
        args = {'data': {'work_ids': ['mikan:236'], **values}, **({'id': ident} if ident else {})}
        code, preview = self.command('preview', **args)
        self.assertEqual(code, 200, preview)
        code, saved = self.command('save', token=preview['token'], **args)
        self.assertEqual(code, 200, saved)
        return saved['ids'][0]

    def poll(self, sid):
        self.app.rss.poll({'id': sid})

    def state_for(self, sid, key):
        _, state, _ = self.request('GET', self.endpoint)
        return next(row['state'] for row in state['items'] if row['id'] == key and row['rule_id'] == sid)

    def test_opt_in_baseline_partial_failure_review_and_safe_retries(self):
        historical = self.release(1, 1)
        new = self.release(2, 2)
        self.current['mikan'] = [historical]
        self.current['garden'] = AppError('SOURCE_OFFLINE', '来源暂不可用', 502)
        sid = self.save(mode='review', rules={'rename': False})
        self.poll(sid)
        self.assertEqual(self.store.all('SELECT * FROM subscription_releases'), [])
        self.assertEqual(self.command('check', id=sid)[0], 409)
        self.assertEqual(self.command('settings', data={'enabled': True})[0], 200)
        self.app.rss.tick()
        self.assertEqual(self.state_for(sid, historical['key']), 'BASELINE')
        self.current['mikan'] = [historical, new]
        self.assertEqual(self.command('check', id=sid), (200, {'queued': 1}))
        self.app.rss.tick()
        self.assertEqual(self.state_for(sid, new['key']), 'REVIEW')
        self.assertEqual(self.state.submit_count, 0)
        self.assertEqual(self.command('approve', id=sid, item_id=new['key'])[0], 200)
        self.assertEqual(self.command('approve', id=sid, item_id=new['key'])[0], 409)
        self.app.rss.tick()
        self.assertEqual(self.state_for(sid, new['key']), 'APPROVED_ERROR')
        self.assertEqual(self.store.all('SELECT * FROM subscription_claims'), [])
        self.bind()
        self.assertEqual(self.command('retry', id=sid, item_id=new['key'])[0], 200)
        self.app.rss.tick()
        self.assertEqual(self.state.submit_count, 1)
        self.app.rss.tick()
        self.assertEqual(self.state.submit_count, 1)
        self.assertNotIn(sid, [row['id'] for row in self.app.rss.list(self.user)])

    def test_preview_token_profiles_rule_isolation_and_deduped_sources(self):
        instant = time.time()
        mikan = self.release(1, 1, published=instant, size=100)
        garden = self.release(1, 1, 'garden', published=instant, size=550_000_000)
        self.current.update(mikan=[mikan], garden=[garden])
        code, profile = self.command('profile', data={'name': '高清', 'global': True, 'min_size': '500 MB',
            'minimum_score': 300, 'conditions': [{'term': '简日', 'action': 'score', 'score': 50}]})
        self.assertEqual(code, 200, profile)
        draft = {'work_ids': ['mikan:236'], 'include_existing': True}
        self.assertEqual(self.command('save', data=draft, token='0'*32)[0], 409)
        code, preview = self.command('preview', data=draft)
        self.assertEqual(code, 200, preview)
        self.assertEqual([(item['provider'], item['admitted']) for item in preview['series'][0]['items']], [('garden', True)])
        self.assertEqual(self.command('save', data={**draft, 'priority': 2}, token=preview['token'])[0], 409)
        sid = self.command('save', data=draft, token=preview['token'])[1]['ids'][0]
        self.assertEqual(self.command('save', data=draft, token=preview['token'])[0], 409)
        for method, suffix, data in [('POST', '', {'rules': {'storage_target': 'strm'}}),
                                     ('POST', '/check', {}), ('POST', '/preview', {}), ('GET', '/history', None)]:
            with self.subTest(suffix=suffix):
                self.assertEqual(self.request(method, '/api/subscriptions/' + sid + suffix, data)[0], 404)
        self.assertEqual(self.request('GET', '/api/subscriptions/calendar')[1]['items'], [])
        with self.assertRaisesRegex(AppError, '此规则不支持 STRM'), self.store.transaction() as db:
            self.app.strm_library.put(db, self.user, 'fixture', following=(sid, 1))
        copy = self.save(enabled=False)
        self.assertNotEqual(sid, copy)
        self.assertEqual(self.command('delete_profile', id=profile['id'])[0], 200)
        other=self.legacy_user('otheruser','different-fixture-password')
        self.assertEqual(self.app.rss.automation.state(other)['rules'], [])
        with self.assertRaises(AppError) as error:self.app.rss.automation.command(other,{'action':'delete','id':sid})
        self.assertEqual(error.exception.status,404)
        client=self.legacy_client('otheruser','different-fixture-password')
        self.assertEqual(self.request('GET',self.endpoint,client=client)[0],401)

    def test_scheduled_xml_garden_only_and_shared_hash_keep_sources_on_replay(self):
        self.bind()
        self.read.stop()
        feeds={'mikan':[], 'garden':[]}
        def xml(source):
            items=''.join(f'<item><title>[Fixture] Fixture Show S02E{n:02d} [{resolution}]</title>'
                          f'<subjectId>101</subjectId><enclosure url="magnet:?xt=urn:btih:{n:040x}"/></item>'
                          for n,resolution in feeds[source.provider])
            return f'<rss><channel>{items}</channel></rss>'.encode()
        with patch.object(self.feeds,'fetch',side_effect=xml):
            sid=self.save(mode='auto',rules={'rename':False,'resolutions':['1080p']})
            self.assertEqual(self.command('settings',data={'enabled':True})[0],200)
            self.app.rss.tick()
            feeds.update(mikan=[(2,'1080p')],garden=[(1,'1080p'),(2,'1080p'),(3,'720p')])
            for replay in range(2):
                if replay:feeds['mikan'].append((1,'1080p'))
                with self.store.transaction() as db:
                    db.execute('UPDATE subscriptions SET last_polled=0 WHERE id=?',(sid,))
                self.app.rss.tick()
                rows=self.request('GET',self.endpoint)[1]['items']
                self.assertEqual(len(rows),3)
                by_ep={r['release']['episodes'][0]:r for r in rows}
                self.assertEqual(by_ep[1]['providers'],['garden','mikan'] if replay else ['garden'])
                self.assertEqual(by_ep[2]['providers'],['garden','mikan'])
                self.assertFalse(by_ep[3]['transfer_id'])
                self.assertEqual(len({r['transfer_id'] for r in rows if r['transfer_id']}),2)
                self.assertEqual(len(self.store.all('SELECT id FROM transfers')),2)

    def test_torrent_page_match_is_stable_when_page_disappears(self):
        self.bind()
        self.read.stop()
        episode='a'*40
        btih='b'*40
        row={'resourceHash':episode,'torrentUrl':'https://mikanani.me/Download/a.torrent',
             'magnetUrl':'magnet:?xt=urn:btih:'+btih}
        page={'subgroups':[{'resources':[row]}]}
        feeds={'mikan':'','garden':''}
        def xml(source):
            return ('<rss><channel>'+feeds[source.provider]+'</channel></rss>').encode()
        with patch.object(self.feeds,'fetch',side_effect=xml):
            sid=self.save(mode='auto',rules={'rename':False})
            self.command('settings',data={'enabled':True})
            self.app.rss.tick()
            title='<item><title>[Fixture] Fixture Show S02E01 [1080p]</title>'
            feeds['mikan']=title+f'<link>/Home/Episode/{episode}</link><enclosure url="/Download/a.torrent"/></item>'
            feeds['garden']=title+f'<subjectId>101</subjectId><infoHash>{btih}</infoHash></item>'
            with patch.object(self.catalog,'mikan_detail',return_value=page), patch.object(self.app.rss,'cached_source',return_value={'bangumi_id':'236','group_id':'7'}):
                for attempt in range(2):
                    if attempt:
                        page['subgroups']=[]
                        feeds['garden']=''
                    self.poll(sid)
                    rows=self.request('GET',self.endpoint)[1]['items']
                    self.assertEqual(len(rows),1)
                    self.assertEqual(rows[0]['providers'],['garden','mikan'])
                    self.assertTrue(rows[0]['transfer_id'])
                    self.assertEqual(len(self.store.all('SELECT id FROM transfers')),1)

    def test_torrent_only_baseline_survives_new_hash_then_garden_only(self):
        self.read.stop()
        episode='a'*40
        btih='b'*40
        title='<item><title>[Fixture] Fixture Show S02E01 [1080p]</title>'
        feeds={'mikan':title+f'<link>/Home/Episode/{episode}</link><enclosure url="/Download/a.torrent"/></item>',
               'garden':''}
        def xml(source):
            return ('<rss><channel>'+feeds[source.provider]+'</channel></rss>').encode()
        page={'subgroups':[]}
        with patch.object(self.feeds,'fetch',side_effect=xml), patch.object(self.catalog,'mikan_detail',return_value=page), \
                patch.object(self.app.rss,'cached_source',return_value={'bangumi_id':'236','group_id':'7'}):
            sid=self.save(mode='review',rules={'rename':False})
            self.command('settings',data={'enabled':True})
            self.app.rss.tick()
            page['subgroups']=[{'resources':[{'resourceHash':episode,'torrentUrl':'/Download/a.torrent',
                                             'magnetUrl':'magnet:?xt=urn:btih:'+btih}]}]
            feeds['garden']=title+f'<subjectId>101</subjectId><infoHash>{btih}</infoHash></item>'
            self.poll(sid)
            feeds['mikan']=''
            self.poll(sid)
            rows=self.store.all('SELECT status FROM subscription_releases WHERE subscription_id=?',(sid,))
            self.assertEqual([r['status'] for r in rows],['BASELINE'])
            self.assertEqual(self.state.submit_count,0)

    def test_vps_waits_for_published_layout_and_verified_coverage(self):
        self.bind()
        self.current['mikan'] = [self.release(1, 66)]
        sid = self.save(include_existing=True, mode='auto', rules={'storage_target': 'vps', 'rename': False})
        self.assertEqual(self.command('settings', data={'enabled': True})[0], 200)
        self.poll(sid)
        pending = self.store.one('SELECT transfer_id,submitted FROM following_downloads WHERE subscription_id=?', (sid,))
        self.assertEqual(pending['submitted'], 0)
        transfer = pending['transfer_id']
        with self.store.transaction() as db:
            db.execute("UPDATE transfers SET state='FILES_READY' WHERE id=?", (transfer,))
            db.execute("UPDATE following_downloads SET episodes_json='[1,2]' WHERE subscription_id=?", (sid,))
        with patch.object(self.app.library, 'enqueue', return_value={'id': 'fixture'}) as enqueue:
            self.app.rss.enqueue_downloads(self.app.library)
            enqueue.assert_not_called()
            files = [{'transfer_id': transfer, 'file_id': 'fixture-file-1', 'episodes': [1]}]
            with patch.object(self.app.layout, 'ready', return_value=True), patch.object(self.app.inventory, 'snapshot') as snapshot:
                snapshot.return_value = ({}, {'cloud': files, 'cloud_verified': True})
                self.app.rss.enqueue_downloads(self.app.library)
                enqueue.assert_not_called()
                files.append({'transfer_id': transfer, 'file_id': 'fixture-file-2', 'episodes': [2]})
                snapshot.return_value = ({}, {'cloud': files, 'cloud_verified': False})
                with self.store.transaction() as db:
                    db.execute('UPDATE following_downloads SET next_retry=0')
                self.app.rss.enqueue_downloads(self.app.library)
                enqueue.assert_not_called()
                snapshot.return_value = ({}, {'cloud': files, 'cloud_verified': True})
                with self.store.transaction() as db:
                    db.execute('UPDATE following_downloads SET next_retry=0')
                self.app.rss.enqueue_downloads(self.app.library)
                enqueue.assert_called_once()
                self.assertEqual(enqueue.call_args.args[2], {'file_ids': ['fixture-file-1', 'fixture-file-2']})
                self.app.rss.enqueue_downloads(self.app.library)
                enqueue.assert_called_once()

    def test_mikan_naive_timestamp_and_sizes_remain_conservative(self):
        source = self.feeds.normalize(self.mock.base + '/RSS/Bangumi?bangumiId=236')
        raw = b'''<rss xmlns:mikan="https://mikanani.me/0.1/"><channel><item>
            <title>Test Show S02E01</title><mikan:torrent><mikan:contentLength>520000000</mikan:contentLength>
            <mikan:pubDate>2026-08-12T06:12:15.638227</mikan:pubDate></mikan:torrent>
            <enclosure url="magnet:?xt=urn:btih:9790de304a9bc36b37b4fc564f2ceb56924660b4" length="730000000"/>
            </item></channel></rss>'''
        self.read.stop()
        item = self.feeds.entries(source, raw)[0]
        self.assertEqual(item['size'], 520_000_000)
        self.assertIsNone(item['published_at'])
        self.assertIsNone(item['seeders'])

    def test_recent_preview_respects_local_progress_but_selected_can_fill_a_gap(self):
        self.app.collections.save(self.user['id'], 'mikan:236', {'progress': 1})
        self.current['mikan'] = [self.release(1, 11), self.release(2, 22)]
        base = {'work_ids': ['mikan:236'], 'include_existing': True}
        code, result = self.command('preview', data=base)
        self.assertEqual(code, 200, result)
        items = {item['release']['episodes'][0]: item for item in result['series'][0]['items']}
        self.assertEqual(items[1]['reason'], '已看过的剧集')
        self.assertTrue(items[2]['admitted'])
        code, result = self.command('preview', data={**base, 'episode_mode': 'selected', 'episodes': [1]})
        self.assertEqual(code, 200, result)
        items = {item['release']['episodes'][0]: item for item in result['series'][0]['items']}
        self.assertTrue(items[1]['admitted'])
        self.assertEqual(items[2]['reason'], '不在所选集数内')
