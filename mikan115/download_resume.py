"""Validate resumable HTTP streams and prevent overlapping writes after takeover."""
import contextlib
import hashlib
import os
import re
import stat

from .errors import AppError, ProviderError


@contextlib.contextmanager
def item_lock(path):
    flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(path, flags, 0o600)
    try:
        opened, named = os.fstat(fd), path.lstat()
        if not stat.S_ISREG(named.st_mode) or not os.path.samestat(opened, named) or opened.st_nlink != 1:
            raise AppError('UNSAFE_LIBRARY_PATH', '下载锁文件无效', 409)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ProviderError('LIBRARY_LEASE_LOST', '上一下载进程尚未释放文件，请稍后重试') from None
        yield
    finally:
        os.close(fd)


def validator(stream):
    value = getattr(stream, 'headers', {}).get('ETag') or ''
    if len(value) <= 256 and re.fullmatch(r'"[!#-~]+"', value):
        return hashlib.sha256(value.encode('ascii')).hexdigest()
    return ''


def response_matches(stream, size, *, offset=0, etag=''):
    headers = getattr(stream, 'headers', {})
    status = getattr(stream, 'status', 200)
    if (headers.get('Content-Encoding') or 'identity').lower() != 'identity':
        return False
    if offset and (not etag or validator(stream) != etag):
        return False
    if status == 206:
        range_value = headers.get('Content-Range') or ''
        if range_value != f'bytes {offset}-{size-1}/{size}':
            return False
    elif offset or status != 200:
        return False
    length = headers.get('Content-Length')
    return length is None or length == str(size - offset)


def partial_identity(info):
    if stat.S_ISREG(info.st_mode) and info.st_ino and info.st_nlink == 1:
        return f'{info.st_dev}:{info.st_ino}'
    return ''
