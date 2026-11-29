import concurrent.futures
from pathlib import Path
import tempfile
import threading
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
        user=self.auth.create_user('fixture-user','old-synthetic-password')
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
