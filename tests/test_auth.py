import concurrent.futures
import hashlib
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from mikan115 import auth
from mikan115.config import Config
from mikan115.errors import AppError
from mikan115.store import Store


class SessionConsistency(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        config=Config(root=root,data=root/'state',setup_token='fixture-setup-token')
        self.store=Store(config.data)
        self.auth=auth.Auth(self.store,config)

    def test_rejected_setup_does_not_hash_the_password(self):
        with patch('mikan115.auth.password_hash') as hashing, self.assertRaises(AppError) as error:
            self.auth.create_user('fixture-user','fixture-password',first=True,setup_token='测试')
        hashing.assert_not_called()
        self.assertEqual(error.exception.code,'SETUP_TOKEN_REQUIRED')
        self.assertTrue(self.auth.setup_required())

    def test_password_change_between_verification_and_commit_rejects_new_old_password_session(self):
        user=self.auth.create_user('fixture-user','old-synthetic-password',first=True,setup_token='fixture-setup-token')
        old_session,*_=self.auth.login(user['username'],'old-synthetic-password')
        original=auth.password_matches
        verified=threading.Event();resume=threading.Event()
        def paused(password,stored):
            result=original(password,stored)
            if threading.current_thread().name.startswith('fixture-login'):
                verified.set()
                if not resume.wait(10):raise RuntimeError('test synchronization expired')
            return result
        with patch('mikan115.auth.password_matches',side_effect=paused), concurrent.futures.ThreadPoolExecutor(thread_name_prefix='fixture-login') as pool:
            attempt=pool.submit(self.auth.login,user['username'],'old-synthetic-password')
            try:
                self.assertTrue(verified.wait(10))
                self.auth.change_password(user['id'],'old-synthetic-password','new-synthetic-password')
            finally:resume.set()
            with self.assertRaises(AppError) as error:attempt.result(timeout=10)
        self.assertEqual(error.exception.code,'INVALID_CREDENTIALS')
        self.assertIsNone(self.auth.session(old_session))
        self.assertEqual(self.store.all('SELECT 1 FROM sessions'),[])
        self.assertTrue(self.auth.login(user['username'],'new-synthetic-password')[0])

    def test_setup_creates_the_only_administrator_and_registration_is_disabled(self):
        user=self.auth.create_user('fixture-admin','synthetic-password',first=True,setup_token='fixture-setup-token')
        self.assertTrue(user['is_admin'])
        token,_,_=self.auth.login('fixture-admin','synthetic-password')
        self.assertEqual(self.auth.session(token)['user']['id'],user['id'])
        for admin in (False,True):
            with self.assertRaises(AppError) as error:
                self.auth.create_user('another-account','synthetic-password',admin=admin)
            self.assertEqual(error.exception.code,'REGISTRATION_DISABLED')
        self.assertEqual(len(self.store.all('SELECT * FROM users')),1)

    def test_migration_preserves_users_but_rejects_old_regular_and_second_admin_sessions(self):
        hashed=auth.password_hash('synthetic-password')
        with self.store.transaction() as db:
            for ident,name,admin,created in ((1,'historical-user',0,1),(2,'first-admin',1,2),(3,'second-admin',1,3)):
                db.execute('INSERT INTO users VALUES(?,?,?,?,0,?)',(ident,name,hashed,admin,created))
                db.execute('INSERT INTO sessions VALUES(?,?,?,?)',
                           (hashlib.sha256(name.encode()).hexdigest(),ident,'fixture-csrf',time.time()+1000))
        before=self.store.all('SELECT * FROM users ORDER BY id')
        restarted=auth.Auth(self.store,self.auth.config)
        self.assertEqual(self.store.setting('single_admin_user_id'),'2')
        for name in ('historical-user','second-admin'):
            self.assertIsNone(restarted.session(name))
            with self.assertRaises(AppError) as error:restarted.login(name,'synthetic-password')
            self.assertEqual(error.exception.code,'INVALID_CREDENTIALS')
        self.assertEqual(restarted.session('first-admin')['user']['id'],2)
        self.assertTrue(restarted.login('first-admin','synthetic-password')[0])
        self.assertEqual(self.store.all('SELECT * FROM users ORDER BY id'),before)
        # Neither disabling nor demoting the pinned administrator promotes a second one.
        for update in ('disabled=1','disabled=0,is_admin=0'):
            with self.store.transaction() as db:db.execute('UPDATE users SET '+update+' WHERE id=2')
            reopened=auth.Auth(self.store,self.auth.config)
            self.assertIsNone(reopened.session('first-admin'))
            self.assertIsNone(reopened.session('second-admin'))
            with self.assertRaises(AppError):reopened.login('second-admin','synthetic-password')
            self.assertEqual(self.store.setting('single_admin_user_id'),'2')
