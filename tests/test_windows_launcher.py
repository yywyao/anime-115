import ctypes
import contextlib
import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from unittest import mock

from mikan115.store import Store
from tools import start_windows
from tools.start_windows import (WindowsJob, configured_storage_backend,
                                 initialize_managed_service, install,
                                 managed_app_environment)


def process_alive(pid):
    """Return whether a Windows process is still running without changing it."""
    kernel32=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel32.OpenProcess.argtypes=[ctypes.c_ulong,ctypes.c_int,ctypes.c_ulong]
    kernel32.OpenProcess.restype=ctypes.c_void_p
    kernel32.GetExitCodeProcess.argtypes=[ctypes.c_void_p,ctypes.POINTER(ctypes.c_ulong)]
    kernel32.GetExitCodeProcess.restype=ctypes.c_int
    kernel32.CloseHandle.argtypes=[ctypes.c_void_p]
    handle=kernel32.OpenProcess(0x1000|0x00100000,False,int(pid))
    if not handle:return False
    try:
        code=ctypes.c_ulong()
        return bool(kernel32.GetExitCodeProcess(handle,ctypes.byref(code))) and code.value==259
    finally:kernel32.CloseHandle(handle)


@unittest.skipUnless(os.name=='nt','Windows job object regression')
class WindowsLauncherTests(unittest.TestCase):
    def test_package_download_retries_truncated_archive_and_cleans_partial(self):
        with tempfile.TemporaryDirectory() as directory:
            home=Path(directory)
            payload=b'synthetic package payload'
            archive=io.BytesIO()
            with zipfile.ZipFile(archive,'w') as bundle:
                bundle.writestr('alist.exe',payload)
            valid=archive.getvalue()
            digest=hashlib.sha256(valid).hexdigest()
            with mock.patch.object(start_windows,'PACKAGES',
                                   {'alist':('synthetic/release.zip',digest,'alist.exe')}), \
                 mock.patch.object(start_windows.urllib.request,'urlopen',
                                   side_effect=[io.BytesIO(b'truncated'),io.BytesIO(valid)]) as fetch:
                with contextlib.contextmanager(install)(home,'alist',None) as executable:
                    self.assertEqual(executable.read_bytes(),payload)
            self.assertEqual(fetch.call_count,2)
            self.assertEqual((home/'alist.zip').read_bytes(),valid)
            self.assertEqual(list(home.glob('tmp*')),[])

    def test_managed_service_admin_is_initialized_once(self):
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory)/'openlist'
            folder.mkdir()
            executable=folder/'openlist.exe'
            completed=subprocess.CompletedProcess([],0)
            with mock.patch('tools.start_windows.subprocess.run',return_value=completed) as run:
                initialize_managed_service('openlist',executable,folder,'synthetic-admin-password',
                                           {'PATH':'isolated-path'})
                self.assertTrue((folder/'.anime115-initialized').is_file())
                run.assert_called_once()
                command=run.call_args.args[0]
                self.assertEqual(command,[str(executable),'--data',str(folder),'admin','set',
                                           'synthetic-admin-password'])
                self.assertEqual(run.call_args.kwargs['cwd'],folder)
                self.assertEqual(run.call_args.kwargs['env']['OPENLIST_ADMIN_PASSWORD'],
                                 'synthetic-admin-password')
                initialize_managed_service('openlist',executable,folder,'different-password',
                                           {'PATH':'isolated-path'})
                run.assert_called_once()

    def test_managed_service_admin_failure_stops_without_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory)/'alist'
            folder.mkdir()
            completed=subprocess.CompletedProcess([],1)
            with mock.patch('tools.start_windows.subprocess.run',return_value=completed):
                with self.assertRaisesRegex(SystemExit,'alist administrator initialization failed'):
                    initialize_managed_service('alist',folder/'alist.exe',folder,
                                               'synthetic-admin-password',{})
            self.assertFalse((folder/'.anime115-initialized').exists())

    def test_managed_services_include_alist_and_openlist_with_selectable_default(self):
        with tempfile.TemporaryDirectory() as directory:
            home=Path(directory)
            store=Store(home/'app')
            self.assertEqual(configured_storage_backend(store),'alist')
            self.assertEqual(configured_storage_backend(store,'openlist'),'openlist')
            environment=managed_app_environment({'PATH':'isolated-path'},home,'openlist')
            self.assertEqual(environment['MIKAN_STORAGE_BACKEND'],'openlist')
            self.assertEqual(environment['ALIST_MANAGED'],'1')
            self.assertEqual(environment['OPENLIST_MANAGED'],'1')
            self.assertEqual(environment['SONARR_MANAGED'],'1')
            self.assertEqual(environment['MIKAN_DATA_DIR'],str(home/'app'))

    def test_managed_service_cannot_be_rebound_after_115_state_exists(self):
        with tempfile.TemporaryDirectory() as directory:
            store=Store(Path(directory)/'app')
            store.set_setting('storage_backend','openlist')
            with store.transaction() as connection:
                connection.execute('INSERT INTO binding VALUES(1,?,?,?,?,?,?,?,?,?)',
                                   ('isolated-uid','isolated-user','encrypted-cookie','root-cid',
                                    'root-name','/isolated',1,1,time.time()))
            with self.assertRaises(SystemExit):
                configured_storage_backend(store,'alist')
            self.assertEqual(store.setting('storage_backend'),'openlist')

    def test_job_close_terminates_child_process_tree(self):
        script='''import os, subprocess, sys, time
from pathlib import Path
root=Path(sys.argv[1])
(root/'parent.pid').write_text(str(os.getpid()))
while not (root/'go').exists():time.sleep(.02)
child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'])
(root/'child.pid').write_text(str(child.pid))
time.sleep(60)
'''
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            parent=None
            job=WindowsJob()
            try:
                parent=subprocess.Popen([sys.executable,'-c',script,str(root)],
                                        stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL,
                                        creationflags=subprocess.CREATE_NO_WINDOW)
                job.assign(parent)
                (root/'go').touch()
                deadline=time.monotonic()+10
                while not (root/'child.pid').is_file() and time.monotonic()<deadline:
                    if parent.poll() is not None:break
                    time.sleep(.05)
                self.assertTrue((root/'child.pid').is_file(),'grandchild did not start')
                child_pid=int((root/'child.pid').read_text())
                self.assertTrue(process_alive(parent.pid))
                self.assertTrue(process_alive(child_pid))
                job.close()
                self.assertIsNotNone(parent.wait(timeout=10))
                deadline=time.monotonic()+10
                while process_alive(child_pid) and time.monotonic()<deadline:
                    time.sleep(.05)
                self.assertFalse(process_alive(child_pid),'grandchild survived job close')
            finally:
                job.close()
                if parent is not None and parent.poll() is None:
                    subprocess.run(['taskkill','/PID',str(parent.pid),'/T','/F'],
                                   stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                    parent.wait(timeout=15)


if __name__=='__main__':
    unittest.main()
