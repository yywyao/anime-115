"""OpenList's AList-compatible 115 Cloud adapter.

OpenList documents the same 115 Cloud driver for offline downloads and keeps
the compatible /api/fs and /api/admin endpoints used by this integration.
Credentials and ownership markers remain separate from AList.
"""
from .alist import Alist
from .errors import AppError, ProviderError


class OpenList(Alist):
    backend = 'openlist'
    label = 'OpenList'
    storage_driver = '115 Cloud'
    offline_tool = '115 Cloud'
    marker_suffix = ':openlist'

    @staticmethod
    def _translate_errors(action):
        try:
            return action()
        except AppError as error:
            code = error.code.replace('ALIST_', 'OPENLIST_')
            message = error.message.replace('Alist', 'OpenList').replace('alist', 'OpenList')
            if isinstance(error, ProviderError):
                raise ProviderError(code, message, uncertain=error.uncertain) from error
            raise AppError(code, message, error.status, uncertain=error.uncertain) from error

    def status(self, *, check=False):
        return self._translate_errors(lambda: super(OpenList, self).status(check=check))

    def configure(self, body):
        return self._translate_errors(lambda: super(OpenList, self).configure(body))

    def preflight(self):
        return self._translate_errors(lambda: super(OpenList, self).preflight())

    def inspect_reserved_mount(self, mount, marker, storage_id=None):
        return self._translate_errors(lambda: super(OpenList, self).inspect_reserved_mount(mount, marker, storage_id))

    def provision(self, cookie, uid, cid, mount, marker, storage_id=None):
        return self._translate_errors(lambda: super(OpenList, self).provision(cookie, uid, cid, mount, marker, storage_id))

    def assert_scope(self, sid, cid, mount, marker, uid, expected_cookie=None):
        return self._translate_errors(lambda: super(OpenList, self).assert_scope(sid, cid, mount, marker, uid, expected_cookie))

    def list_files(self, path):
        return self._translate_errors(lambda: super(OpenList, self).list_files(path))

    def submit_cloud(self, task_path, magnet):
        return self._translate_errors(lambda: super(OpenList, self).submit_cloud(task_path, magnet))

    def task_info(self, tid):
        return self._translate_errors(lambda: super(OpenList, self).task_info(tid))

    def proxy_stream(self, path, range_header=None):
        return self._translate_errors(lambda: super(OpenList, self).proxy_stream(path, range_header))
