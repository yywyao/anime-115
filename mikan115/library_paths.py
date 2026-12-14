"""Journaled rename of the managed download root, preserving file identities."""
import contextlib
import ctypes
import errno
import json
import os
from pathlib import Path
import re
import secrets
import sys
import time

from .errors import AppError

STORAGE_ROOT_NAME='anime'
CUSTOM_ROOTS_VERSION=1


def contained_directory(root, path):
    """Reject links and directory aliases, including Windows junctions."""
    try:
        relative=path.relative_to(root)
    except ValueError:
        raise AppError('UNSAFE_LIBRARY_PATH','入库路径超出受管目录',409)
    if '..' in relative.parts or path.resolve()!=path:
        raise AppError('UNSAFE_LIBRARY_PATH','入库路径含有目录链接或无效层级',409)
    candidate=root
    for part in relative.parts:
        candidate=candidate/part
        if candidate.is_symlink() or getattr(candidate,'is_junction',lambda:False)():
            raise AppError('UNSAFE_LIBRARY_PATH','入库路径含有目录链接',409)
        if os.path.lexists(candidate) and not candidate.is_dir():
            raise AppError('UNSAFE_LIBRARY_PATH','入库目录不可用',409)
    return path


@contextlib.contextmanager
def hold_download_directory(root, path, approved=None):
    """Pin the destination while a stream is open, including across host renames."""
    contained_directory(root,path)
    protected=approved[0] if approved else root
    if os.name=='nt':
        with hold_windows_directory(path,protected,approved):yield path,None
        return
    if not sys.platform.startswith('linux'):
        path.mkdir(parents=True,exist_ok=True)
        yield contained_directory(root,path),None
        return
    flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW
    descriptor=os.open(path.anchor,flags)
    current=Path(path.anchor)
    try:
        for component in path.parts[1:]:
            current=current/component
            try:child=os.open(component,flags,dir_fd=descriptor)
            except FileNotFoundError:
                if protected.is_relative_to(current):raise AppError('LIBRARY_ROOT_CHANGED','VPS 目录已变化，停止下载',409)
                try:os.mkdir(component,0o750,dir_fd=descriptor)
                except FileExistsError:pass
                child=os.open(component,flags,dir_fd=descriptor)
            os.close(descriptor)
            descriptor=child
            if approved and current==approved[0]:assert_directory_identity(approved,os.fstat(descriptor))
        yield Path('/proc/self/fd')/str(descriptor),descriptor
    except OSError as error:
        if error.errno in {errno.ELOOP,errno.ENOTDIR}:
            raise AppError('UNSAFE_LIBRARY_PATH','入库目录发生变化，停止下载',409) from None
        raise
    finally:
        os.close(descriptor)


def assert_directory_identity(approved,identity):
    if (str(identity.st_dev),str(identity.st_ino))!=approved[1]:
        raise AppError('LIBRARY_ROOT_CHANGED','VPS 目录已变化，未提交入库文件',409)


@contextlib.contextmanager
def hold_windows_directory(path,protected,approved):
    """Hold ancestor handles without share-delete so Windows cannot swap them."""
    from ctypes import wintypes
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    open_directory=kernel.CreateFileW
    open_directory.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,wintypes.LPVOID,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
    open_directory.restype=wintypes.HANDLE
    attributes=kernel.GetFileAttributesW
    attributes.argtypes=[wintypes.LPCWSTR];attributes.restype=wintypes.DWORD
    close_handle=kernel.CloseHandle
    close_handle.argtypes=[wintypes.HANDLE];close_handle.restype=wintypes.BOOL
    invalid=ctypes.c_void_p(-1).value
    handles=[]
    current=Path(path.anchor)
    try:
        for component in path.parts[1:]:
            current=current/component
            if not protected.is_relative_to(current):current.mkdir(exist_ok=True)
            handle=open_directory(str(current),0,0x3,None,3,0x02200000,None)
            if handle==invalid:raise ctypes.WinError(ctypes.get_last_error())
            handles.append(handle)
            flags=attributes(str(current))
            if flags==0xffffffff or not flags&0x10 or flags&0x400:
                raise AppError('UNSAFE_LIBRARY_PATH','入库目录含有目录链接或无效层级',409)
            if approved and current==approved[0]:assert_directory_identity(approved,current.stat())
        yield
    finally:
        for handle in reversed(handles):close_handle(handle)


def relative_directory(root, value):
    if not isinstance(value,str) or len(value)>512:
        raise AppError('UNSAFE_LIBRARY_PATH','VPS 目录无效',400)
    parts=value.split('/') if value else []
    for part in parts:
        if (not part or part.startswith('.') or part.rstrip(' .')!=part or part.lstrip()!=part or len(part)>120
            or any(ord(char)<32 or ord(char)==127 or char in '\\<>:"|?*' for char in part)
            or re.fullmatch(r'(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?',part,re.I)):
            raise AppError('UNSAFE_LIBRARY_PATH','VPS 目录无效',400)
    return contained_directory(root,root.joinpath(*parts))


def browse_directories(library, relative):
    path=relative_directory(library.root,relative)
    if not path.is_dir():raise AppError('LIBRARY_ROOT_CHANGED','VPS 目录不存在',404)
    try:
        items=[]
        for child in path.iterdir():
            if child.name.startswith('.') or not child.is_dir():continue
            name=child.relative_to(library.root).as_posix()
            try:relative_directory(library.root,name)
            except AppError:continue
            items.append({'id':name,'name':child.name})
    except OSError:
        raise AppError('LIBRARY_ROOT_UNAVAILABLE','无法浏览 VPS 目录，请检查读写权限',409)
    return {'items':sorted(items,key=lambda item:item['name'].casefold()),'parent_id':relative}


def resolve_root(library, root_id=None, *, with_identity=False):
    if root_id is None:root_id=library.store.setting('library_selected_root','')
    if not root_id:
        from .cloud_layout import root_name
        legacy=library.store.setting('library_root_name') or storage_root_name(library.store)
        return contained_directory(library.root,library.root/root_name(legacy))
    row=library.store.one('SELECT * FROM library_roots WHERE id=?',(root_id,))
    if not row:raise AppError('LIBRARY_ROOT_NOT_REGISTERED','VPS 目录未获管理员批准',409)
    path=relative_directory(library.root,row['path'])
    try:identity=path.stat()
    except OSError:raise AppError('LIBRARY_ROOT_CHANGED','VPS 目录不可用',409)
    if (str(identity.st_dev),str(identity.st_ino))!=(row['device'],row['inode']) or not os.access(path,os.R_OK|os.W_OK|os.X_OK):
        raise AppError('LIBRARY_ROOT_CHANGED','VPS 目录已变化或不可写',409)
    return (path,(row['device'],row['inode'])) if with_identity else path


def register_root(library, relative, *, create=False, default=True):
    path=relative_directory(library.root,relative)
    try:
        if create:path.mkdir(mode=0o750,exist_ok=True)
        path=relative_directory(library.root,relative)
        if not path.is_dir() or not os.access(path,os.R_OK|os.W_OK|os.X_OK):raise OSError()
        identity=path.stat()
    except OSError:
        raise AppError('LIBRARY_ROOT_UNAVAILABLE','VPS 目录不存在或不可写',409)
    with library.store.transaction() as db:
        row=db.execute('SELECT * FROM library_roots WHERE path=?',(relative,)).fetchone()
        if row and (row['device'],row['inode'])!=(str(identity.st_dev),str(identity.st_ino)):
            raise AppError('LIBRARY_ROOT_CHANGED','已登记目录的身份变化，请检查挂载',409)
        ident=row['id'] if row else secrets.token_hex(16)
        if not row:
            db.execute('INSERT INTO library_roots VALUES(?,?,?,?)',(ident,relative,str(identity.st_dev),str(identity.st_ino)))
        if default:db.execute("INSERT OR REPLACE INTO settings VALUES('library_selected_root',?)",(ident,))
    return {'id':ident,'name':relative or '/', 'default':default}


def snapshot_default_root_id(library, root_id=None):
    """Resolve and pin the current or explicit approved root for a new transfer."""
    if root_id:
        resolve_root(library,root_id)
        return str(root_id)
    selected=library.store.setting('library_selected_root','')
    if selected:
        resolve_root(library,selected)
        return selected
    legacy=library.store.setting('library_root_name') or storage_root_name(library.store)
    return register_root(library,legacy,create=True,default=True)['id']


def rename_directory(source,target):
    rename_noreplace(source,target)


def rename_noreplace(source,target,*,directory_fd=None):
    """Use only atomic, same-filesystem, non-replacing native renames."""
    if os.name=='nt':os.rename(source,target);return
    if sys.platform.startswith('linux'):
        libc=ctypes.CDLL(None,use_errno=True);rename=getattr(libc,'renameat2',None)
        fd=-100 if directory_fd is None else directory_fd
        args=(fd,os.fsencode(source),fd,os.fsencode(target),1)  # RENAME_NOREPLACE
        if rename is not None:
            rename.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint]
            rename.restype=ctypes.c_int
            result=rename(*args)
        else:
            # Some musl builds omit the wrapper. Use the Linux ABI only on
            # known LP64 targets (x86 syscall_64.tbl and asm-generic/unistd.h).
            number={'x86_64':316,'aarch64':276}.get(os.uname().machine)
            syscall=getattr(libc,'syscall',None)
            if number is None or ctypes.sizeof(ctypes.c_long)!=8 or syscall is None:
                raise AppError('LIBRARY_RENAME_UNSUPPORTED','当前系统不支持安全移动',409)
            syscall.restype=ctypes.c_long
            syscall.argtypes=[ctypes.c_long]
            result=syscall(number,*args)
        if result!=0:
            error=ctypes.get_errno()
            if error in (errno.ENOSYS,errno.EOPNOTSUPP,errno.EINVAL):
                raise AppError('LIBRARY_RENAME_UNSUPPORTED','当前文件系统不支持安全移动',409)
            raise OSError(error,os.strerror(error),str(target))
        return
    raise AppError('LIBRARY_RENAME_UNSUPPORTED','当前系统不支持安全移动',409)


def check_cross_device(error):
    if error.errno==errno.EXDEV or getattr(error,'winerror',None)==17:
        raise AppError('LIBRARY_CROSS_DEVICE','无法跨文件系统移动，原文件已保留',409) from None


def storage_root_name(store):
    from .cloud_layout import root_name
    return root_name(store.setting('cloud_root_name',STORAGE_ROOT_NAME))


def plan_root(library,target=None):
    from .cloud_layout import root_name
    store=library.store;root=library.root.resolve()
    desired=root_name(target if target is not None else storage_root_name(store))
    saved=store.setting('library_root_rename');intent=json.loads(saved) if saved else None
    current=store.setting('library_root_name')
    if not current:current='mikan' if os.path.lexists(root/'mikan') else STORAGE_ROOT_NAME
    old=root/root_name(current);new=root/desired
    if intent:
        old=Path(intent['old']);new=Path(intent['new'])
        if target is not None and new.name!=desired:raise AppError('LIBRARY_MIGRATION_BUSY','请先完成当前目录迁移',409)
    if (not root.is_relative_to(Path(store.data).resolve()) or old.parent!=root or new.parent!=root
        or old.resolve().parent!=root or new.resolve().parent!=root or old.is_symlink() or new.is_symlink()):
        raise AppError('UNSAFE_LIBRARY_PATH','入库目录未通过校验',409)
    exists=os.path.lexists(old);target_exists=os.path.lexists(new)
    changes=old!=new or bool(intent)
    if changes and store.one("SELECT 1 FROM library_tasks WHERE status='DOWNLOADING' AND lease_until>? LIMIT 1",(time.time(),)):
        raise AppError('LIBRARY_MIGRATION_BUSY','等待当前下载结束后修改目录',409)
    if old!=new and target_exists and not intent:raise AppError('LIBRARY_ROOT_CONFLICT','VPS 已存在同名目录，请换一个名称',409)
    if exists and not old.is_dir():raise AppError('UNSAFE_LIBRARY_PATH','原入库目录未通过校验',409)
    if target_exists and not new.is_dir():raise AppError('UNSAFE_LIBRARY_PATH','目标入库目录未通过校验',409)
    updates=[]
    if old!=new:
        for table,column in [('library_tasks','root_path'),('library_items','target_path')]:
            for row in store.all(f'SELECT id,{column} FROM {table}'):
                try:relative=Path(row[column]).relative_to(old)
                except ValueError:continue
                if '..' in relative.parts:raise AppError('UNSAFE_LIBRARY_PATH','入库路径未通过校验',409)
                updates.append((table,column,row['id'],str(new/relative)))
    if not exists and target_exists and updates and not intent:
        raise AppError('LIBRARY_ROOT_CONFLICT','原目录与目标目录归属未确认',409)
    if not exists and not intent:
        for row in store.all("SELECT target_path FROM library_items WHERE status='COMPLETE'"):
            if Path(row['target_path']).is_relative_to(old):raise AppError('LIBRARY_ROOT_CHANGED','原入库目录未找到，请检查存储',409)
    return root,old,new,desired,intent,updates


def migrate_library(library):
    store=library.store
    if store.setting('update_maintenance')=='1':raise AppError('UPDATE_IN_PROGRESS','更新中，请稍后再试',503)
    lock=getattr(library.workflow,'connection_lock',None)
    with lock if lock is not None else contextlib.nullcontext():
        if store.setting('library_selected_root') and not store.setting('library_root_rename'):return
        root,old,new,desired,intent,updates=plan_root(library)
        version='anime:'+str(root)
        if store.setting('library_directory_version')==version and store.setting('library_root_name')==desired and not intent:
            if not new.is_dir():raise AppError('LIBRARY_ROOT_CHANGED','入库目录未找到，请检查存储',409)
            return
        exists=os.path.lexists(old)
        if old!=new and exists:
            identity=old.stat()
            if intent and (intent['device']!=identity.st_dev or intent['inode']!=str(identity.st_ino)):
                raise AppError('LIBRARY_ROOT_CHANGED','原入库目录已变化，已停止迁移',409)
            intent={'old':str(old),'new':str(new),'device':identity.st_dev,'inode':str(identity.st_ino)}
            store.set_setting('library_root_rename',json.dumps(intent))
            try:rename_directory(old,new)
            except FileExistsError:raise AppError('LIBRARY_ROOT_CONFLICT','目标目录已存在，未覆盖',409)
            except OSError as error:
                check_cross_device(error)
                raise AppError('LIBRARY_ROOT_RENAME_FAILED','目录迁移暂未完成，请重试',409)
        elif intent:
            if not new.is_dir():raise AppError('LIBRARY_ROOT_CHANGED','迁移目录未找到，请检查存储',409)
        else:new.mkdir(exist_ok=True)
        if intent:
            identity=new.stat()
            if identity.st_dev!=intent['device'] or str(identity.st_ino)!=intent['inode']:
                raise AppError('LIBRARY_ROOT_CHANGED','迁移目录已变化，已停止更新路径',409)
        with store.transaction() as db:
            for table,column,ident,path in updates:db.execute(f'UPDATE {table} SET {column}=? WHERE id=?',(path,ident))
            db.execute("DELETE FROM settings WHERE key='library_root_rename'")
            for key,value in [('library_directory_version',version),('library_root_name',new.name)]:
                db.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(key,value))
        if old!=new:store.log('info','storage','VPS_ROOT_CHANGED')
        if new.name!=desired:migrate_library(library)
