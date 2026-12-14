import json
import time
import urllib.parse
from tests.mock_services import COOKIE
from tests.test_workflow import Harness


class DiagnosticTests(Harness):
    def test_logs_persist_codes_but_never_provider_body_cookie_or_path(self):
        self.store.log('error','naming','NAMING_REVIEW',code='NAME_UNCONFIRMED',cookie=COOKIE,message=COOKIE,path='C:/private',source={'cookie':COOKIE})
        row=self.store.one('SELECT * FROM diagnostic_logs')
        self.assertEqual(json.loads(row['details']),{'code':'NAME_UNCONFIRMED'})
        self.assertNotIn(COOKIE,json.dumps(self.app.diagnostics.logs()))
        self.store.log('error','naming','NAMING_REVIEW',code='NAME_UNCONFIRMED')
        self.assertEqual(self.store.one('SELECT occurrences FROM diagnostic_logs')['occurrences'],2)

    def test_retention_is_bounded_by_age_and_count(self):
        now=time.time()
        with self.store.transaction() as db:
            db.executemany('INSERT INTO diagnostic_logs(created_at,last_seen,level,component,event,task_id,details) VALUES(?,?,?,?,?,?,?)',
                [(now,now,'info','server','WORKER_FAILED','','{}')]*5001+[(now-15*86400,now-15*86400,'error','server','WORKER_FAILED','','{}')])
        self.store.log('info','feedback','FEEDBACK_PREPARED')
        self.assertEqual(self.store.one('SELECT count(*) n FROM diagnostic_logs')['n'],5000)
        self.assertFalse(self.store.one('SELECT 1 FROM diagnostic_logs WHERE last_seen<?',(now-14*86400,)))

    def test_feedback_redacts_credentials_private_urls_and_paths_before_preview(self):
        self.bind();secret='fixture-password-long-value';self.store.set_setting('alist_credentials',self.store.encrypt(json.dumps({'password':secret})))
        key='a1b2'*8;self.store.set_setting('tmdb_credentials',self.store.encrypt(key))
        body={'title':'改名错误 '+key,'description':'文件：[DMG&SumiSora][Chiramune][17][1080P][GB].mp4\nCookie: '+COOKIE+'\n'+secret+'\nAPI Key='+key+'\nhttps://private.example/RSS?token=private-token\nC:\\private\\secret.env\n192.0.2.10\n网站密码：unknown-sensitive-value','include_logs':True}
        status,data,_=self.request('POST','/api/settings/feedback',body);self.assertEqual(status,200,data)
        exported=json.dumps(data,ensure_ascii=False)+urllib.parse.unquote(data['issue_url'])
        for value in (COOKIE,secret,key,'private-token','192.0.2.10','C:\\private','unknown-sensitive-value'):self.assertNotIn(value,exported)
        self.assertIn('[DMG&SumiSora][Chiramune][17][1080P][GB].mp4',data['body'])
        parsed=urllib.parse.urlsplit(data['issue_url']);self.assertEqual(parsed.netloc,'github.com');self.assertEqual(parsed.path,'/yywyao/anime-115/issues/new')
        self.assertEqual(self.store.one("SELECT count(*) n FROM diagnostic_logs WHERE event='FEEDBACK_PREPARED'")['n'],1)

    def test_large_feedback_uses_bounded_draft_and_keeps_complete_local_report(self):
        body={'title':'问题标题','description':'这是详细问题描述。'*400,'include_logs':False}
        result=self.app.diagnostics.feedback(body)
        self.assertLessEqual(len(result['issue_url']),7500);self.assertTrue(result['shortened'])
        self.assertIn(body['description'],result['body']);self.assertNotIn('logs',result['report'])

    def test_feedback_redacts_bare_openlist_credentials(self):
        secrets={'openlist_password':'isolated-openlist-config-secret','openlist_token':'isolated-openlist-config-token',
                 'openlist_mount_password':'isolated-openlist-mount-secret','openlist_connection':'isolated-openlist-ui-secret',
                 'openlist_credentials':'isolated-openlist-legacy-token'}
        self.config.openlist_password=secrets['openlist_password']
        self.config.openlist_token=secrets['openlist_token']
        for key, value in secrets.items():
            if key in {'openlist_password','openlist_token'}:continue
            payload=value if key.endswith('mount_password') else json.dumps({'token':value})
            self.store.set_setting(key,self.store.encrypt(payload))
        result=self.app.diagnostics.feedback({'title':'OpenList 问题','description':'\n'.join(secrets.values()),'include_logs':False})
        exported=result['body']+urllib.parse.unquote(result['issue_url'])
        for value in secrets.values():self.assertNotIn(value,exported)

    def test_admin_authorization_csrf_and_invalid_filters(self):
        for path in ('/api/settings/logs','/api/settings/diagnostics'):
            status,_,_=self.request('GET',path);self.assertEqual(status,200)
        status,_,_=self.request('GET','/api/settings/logs?level=raw');self.assertEqual(status,400)
        status,_,_=self.request('POST','/api/settings/feedback',{'title':'问题','description':'详情'},csrf=False);self.assertEqual(status,403)
        with self.store.transaction() as db:db.execute('UPDATE users SET is_admin=0 WHERE id=?',(self.user['id'],))
        for path in ('/api/settings/logs','/api/settings/diagnostics'):
            status,_,_=self.request('GET',path);self.assertEqual(status,401)
        status,_,_=self.request('POST','/api/settings/feedback',{'title':'问题','description':'详情'});self.assertEqual(status,401)

    def test_error_log_does_not_record_request_body_or_query(self):
        status,_,_=self.request('POST','/api/settings/connection/verify?token=private-query-secret',{'cookie':'secret-cookie-value'})
        self.assertEqual(status,400)
        status,logs,_=self.request('GET','/api/settings/logs?level=warning');self.assertEqual(status,200)
        raw=json.dumps(logs);self.assertNotIn('secret-cookie-value',raw);self.assertNotIn('private-query-secret',raw)
        self.assertIn('INVALID_COOKIE',raw)
