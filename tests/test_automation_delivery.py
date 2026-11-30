import json
import socket
import time
from unittest.mock import patch

from mikan115 import releases
from mikan115.follow_calendar import get_timezone, schedule
from mikan115.notifications import KEY, Notifications, PublicHTTPS, emit, report_health
from tests.test_workflow import Harness


class NotificationTests(Harness):
    endpoint='/api/settings/notifications'

    def configure_channel(self,kind,events,**opts):
        return self.request('POST',self.endpoint,{'channel':kind,'events':events,'enabled':True,**opts})

    def test_opt_in_deduplication_and_recovery_through_inbox(self):
        emit(self.store,'vps_ready','fixture-task')
        self.assertEqual(self.app.notifications.inbox()['items'],[])
        self.assertEqual(self.configure_channel('inbox',['vps_ready','rss_failed','service_recovered'])[0],200)
        emit(self.store,'vps_ready','fixture-task')
        emit(self.store,'vps_ready','fixture-task')
        report_health(self.store,'rss_failed','fixture-feed',False)
        self.assertEqual(len(self.app.notifications.inbox()['items']),1)
        report_health(self.store,'rss_failed','fixture-feed',False)
        report_health(self.store,'rss_failed','fixture-feed',False)
        report_health(self.store,'rss_failed','fixture-feed',True)
        report_health(self.store,'rss_failed','fixture-feed',True)
        _,inbox,_=self.request('GET',self.endpoint+'/inbox')
        self.assertEqual([i['event'] for i in inbox['items']],['service_recovered','rss_failed','vps_ready'])
        self.assertNotIn('fixture-feed',json.dumps(inbox))
        self.assertEqual(self.request('POST',self.endpoint+'/read',{},csrf=False)[0],403)
        self.assertEqual(self.request('POST',self.endpoint+'/read',{})[0],200)
        self.assertTrue(all(row['read_at'] for row in self.app.notifications.inbox()['items']))

    def test_webhook_retry_survives_worker_restart_and_destination_change_cancels(self):
        url='https://webhook.example/fixture?key=private-fixture'
        self.assertEqual(self.configure_channel('webhook',['cloud_ready'],secret=url)[0],200)
        for subject in ('a','b'):
            emit(self.store,'cloud_ready',subject)
        now=time.time()+1
        send=[]
        def fail(kind,channel,ident,event):
            send.append((kind,ident,event))
            raise TimeoutError
        Notifications(self.store,sender=fail).tick(now)
        self.assertEqual(len(send),1)
        worker=Notifications(self.store,sender=lambda *args:send.append((args[0],args[2],args[3])) or True)
        worker.tick(now+1)
        self.assertEqual(len(send),1)
        worker.tick(now+16)
        worker.tick(now+34)
        self.assertEqual(len(send),3)
        self.assertEqual(send[0],send[2])
        emit(self.store,'cloud_ready','new-pending')
        self.assertEqual(self.configure_channel('webhook',['cloud_ready'],secret='https://new.example/hooks')[0],200)
        worker.tick(now+90)
        self.assertEqual(len(send),3)
        self.assertNotIn(url,self.store.setting(KEY))
        _,status,_=self.request('GET',self.endpoint)
        self.assertNotIn('new.example',json.dumps(status))
        self.assertEqual(sorted(row['state'] for row in status['deliveries']),['canceled','sent','sent'])
        with self.store.transaction() as db:
            db.execute('UPDATE users SET is_admin=0 WHERE id=?',(self.user['id'],))
        self.assertEqual(self.request('GET',self.endpoint)[0],403)

    def test_public_webhook_rejects_non_public_dns_before_connecting(self):
        self.assertEqual(self.configure_channel('webhook',[],secret='http://localhost/')[0],400)
        records=[(socket.AF_INET,socket.SOCK_STREAM,6,'',('127.0.0.1',443))]
        with patch('socket.getaddrinfo',return_value=records),patch('socket.socket') as sock:
            with self.assertRaises(OSError):
                PublicHTTPS('fixture.example',timeout=1).connect()
            sock.assert_not_called()


class CalendarTests(Harness):
    def test_home_prioritizes_new_publications_and_uses_release_time(self):
        with self.store.transaction() as db:
            for number in range(31):
                db.execute("INSERT INTO subscriptions(id,user_id,work_id,bangumi_id,subgroup_id,title,rules_json) VALUES(?,?,?,?,?,?,?)",
                           (str(number),self.user['id'],'fixture-'+str(number),str(number+1),'0',f'{number:02d}','{}'))
            for key,episode,days in [('newer',3,0),('older',12,2)]:
                payload={'release':{'episode':episode,'episodes':[episode]},'published_at':time.time()-days*86400}
                db.execute("INSERT INTO subscription_releases(subscription_id,item_key,payload,status,first_seen,updated_at) VALUES(?,?,?,?,?,?)",
                           ('30',key,json.dumps(payload),'TRANSFERRED',1,1))
        with patch.object(self.app.inventory,'snapshot',return_value=({}, {})):
            code,calendar,_=self.request('GET','/api/subscriptions/calendar')
            self.assertEqual(code,200)
            self.assertNotIn('30',{item['id'] for item in calendar['items']})
            code,home,_=self.request('GET','/api/subscriptions/calendar?page=1&view=home')
            self.assertEqual(code,200)
            self.assertEqual(home['items'][0]['id'],'30')
            self.assertEqual(home['items'][0]['latest']['episode'],3)

    def test_calendar_separates_release_and_airtime_and_marks_missing_by_destination(self):
        row_id='1'*32
        with self.store.transaction() as db:
            db.execute("INSERT INTO subscriptions(id,user_id,work_id,bangumi_id,subgroup_id,title,rules_json) VALUES(?,?,?,?,?,?,?)",
                       (row_id,self.user['id'],'fixture','17','0','测试作品','{"download_to_vps":true}'))
            payload={'release':{'episodes':[2,3]},'published_at':1793390400}
            db.execute("INSERT INTO subscription_releases(subscription_id,item_key,payload,status,first_seen,updated_at) VALUES(?,?,?,?,?,?)",
                       (row_id,'release',json.dumps(payload),'TRANSFERRED',1,1))
        with patch.object(self.app.inventory,'snapshot',return_value=(
            {'work':{'air_datetime':'2026-10-31T19:00:00Z'},'mikan_id':'17'},
            {'vps':[{'episodes':[1]}],'cloud':[{'episodes':[1,2,3]}],'aired_episodes':[1,2,3],'cloud_verified':True}
        )) as snapshot:
            self.assertEqual(self.request('POST','/api/subscriptions/calendar',{'timezone':'UTC+08:00'})[0],200)
            code,result,_=self.request('GET','/api/subscriptions/calendar')
            self.assertEqual(code,200,result)
            item=result['items'][0]
            self.assertEqual(item['weekday'],0)
            self.assertEqual(item['latest']['episode'],3)
            self.assertNotEqual(item['latest']['published_at'],item['air_time'])
            self.assertEqual(item['missing'],[2,3])
            self.assertEqual(item['owned'],[1])
            self.assertTrue(snapshot.call_args.kwargs['cached_only'])
        self.assertEqual(schedule({'air_weekday':3},get_timezone('UTC+08:00')),(3,None))
        self.assertEqual(self.request('POST','/api/subscriptions/calendar',{'timezone':'../timezone'})[0],400)


class FollowingAutomationTests(Harness):
    def setUp(self):
        super().setUp()
        self.work={'id':'236','title':'测试动画','mikan_id':'236','series_title':'测试动画',
                   'tmdb_id':77,'tmdb_season':2,'tmdb_mapping':{'status':'linked','type':'tv','id':77,'season':2}}
        self.catalog.work=lambda ident:dict(self.work)

    def test_aggregate_review_confirmation_and_archive_cannot_recreate_rule(self):
        endpoint='/api/subscriptions/aggregate'
        feed={'rss_url':self.mock.base+'/RSS/MyBangumi?token=fixture-personal-rss'}
        _,result,_=self.request('POST',endpoint,feed);aid=result['id']
        self.assertEqual(self.request('POST',endpoint,feed)[1],{'id':aid,'existing':True})
        rows=[{'key':'a','title':'已确认资源','bangumi_id':'236','release':releases.parse('测试 S02E01','7')},
              {'key':'b','title':'未确认资源','bangumi_id':'','release':releases.parse('其他 [01]')}]
        with patch.object(self.app.rss.feeds,'entries',return_value=rows),patch.object(self.app.rss,'identify',side_effect=lambda item:item):
            code,preview,_=self.request('POST',endpoint+'/'+aid+'/preview',{})
        self.assertEqual(code,200,preview)
        self.assertEqual({row['status'] for row in preview['candidates']},{'pending','review'})
        self.assertEqual(self.store.all('SELECT * FROM subscriptions'),[])
        keys=[row['item_key'] for row in preview['candidates']]
        with patch.object(self.app.rss,'read',return_value=[]):
            _,result,_=self.request('POST',endpoint+'/'+aid+'/confirm',{'item_keys':keys})
        self.assertEqual((result['created'],result['skipped']),(1,1))
        sub=self.store.one('SELECT id FROM subscriptions')
        self.assertEqual(self.request('POST','/api/subscriptions/'+sub['id'],{'lifecycle':'archived'})[0],200)
        with patch.object(self.app.rss.feeds,'entries',return_value=rows),patch.object(self.app.rss,'identify',side_effect=lambda item:item):
            self.request('POST',endpoint+'/'+aid+'/preview',{})
        self.assertEqual(self.request('POST',endpoint+'/'+aid+'/confirm',{'item_keys':keys})[1]['created'],0)
        self.assertEqual(self.store.one('SELECT enabled,lifecycle FROM subscriptions'),{'enabled':0,'lifecycle':'archived'})

    def test_bulk_preferences_preserve_explicit_override_and_require_current_preview(self):
        with patch.object(self.app.rss,'read',return_value=[]):
            sub=self.app.rss.create(self.user,{'bangumi_id':'236','rules':{'resolutions':['720p']}})
        endpoint='/api/settings/following'
        self.assertEqual(self.request('POST',endpoint,{'global_rules':{'resolutions':['1080p'],'codec_priority':['h265']}})[0],200)
        code,plan,_=self.request('POST',endpoint+'/apply',{})
        self.assertEqual(code,200,plan)
        self.assertEqual(plan['items'][0]['changes'],{'codec_priority':['h265']})
        self.assertEqual(self.request('POST',endpoint+'/apply',{'digest':'stale'})[0],409)
        self.assertEqual(self.request('POST',endpoint+'/apply',{'digest':plan['digest']})[1],{'updated':1})
        stored=json.loads(self.app.rss.authorize(self.user,sub['id'])['rules_json'])
        self.assertEqual(stored['resolutions'],['720p'])
        self.assertEqual(stored['codec_priority'],['h265'])

    def test_global_apply_advances_waiting_vps_queue_revision(self):
        self.bind()
        with patch.object(self.app.rss,'read',return_value=[]):
            sub=self.app.rss.create(self.user,{'bangumi_id':'236','rules':{'download_to_vps':True}})
        task=self.app.workflow.create(self.user,'magnet:?xt=urn:btih:'+'a'*40,'[组] 测试动画 - 01 [1080p]','236')
        with self.store.transaction() as db:
            db.execute('INSERT INTO following_downloads(subscription_id,transfer_id,revision,episodes_json) VALUES(?,?,?,?)',
                       (sub['id'],task['id'],1,'[1]'))
        self.assertEqual(self.request('POST','/api/settings/following',
                                      {'global_rules':{'codec_priority':['h265']}})[0],200)
        _,plan,_=self.request('POST','/api/settings/following/apply',{})
        self.assertEqual(self.request('POST','/api/settings/following/apply',{'digest':plan['digest']})[1],{'updated':1})
        row=self.store.one('SELECT revision,submitted,next_retry FROM following_downloads WHERE transfer_id=?',(task['id'],))
        self.assertEqual(dict(row),{'revision':2,'submitted':0,'next_retry':0})

        self.assertEqual(self.request('POST','/api/subscriptions/'+sub['id'],{'rules':{'storage_target':'cloud'}})[0],200)
        self.app.rss.enqueue_downloads(self.app.library)
        self.assertEqual(self.store.one('SELECT submitted FROM following_downloads WHERE transfer_id=?',(task['id'],))['submitted'],2)
        self.assertEqual(self.store.all('SELECT * FROM library_requests'),[])
        self.assertEqual(self.store.all('SELECT * FROM library_tasks'),[])

    def test_preferences_rank_allowed_resources_without_rejecting_unpreferred_variants(self):
        first={'key':'a','title':'作品 [01] [1080p] [HEVC] [简日] [内封] [WEB-DL]'}
        second={'key':'b','title':'作品 [01] [2160p] [AV1] [简日] [外挂] [BDRip]'}
        for item in (first,second):item['release']=releases.parse(item['title'],'7')
        rule=releases.rules({'codecs':['h265','av1'],'resolution_priority':['2160p']})
        self.assertEqual([releases.admit(item,rule) for item in (first,second)],['',''])
        self.assertLess(releases.priority(second,rule),releases.priority(first,rule))
        self.assertEqual(releases.admit(second,releases.rules({'codecs':['h265']})),'视频编码不符')
