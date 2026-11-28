"""Journaled rename of the managed download root, preserving file identities."""
import contextlib
import ctypes
import json
import os
from pathlib import Path
import sys
import time

from .errors import AppError

STORAGE_ROOT_NAME='anime'
CUSTOM_ROOTS_VERSION=1


def rename_directory(source,target):
    """Rename on the same filesystem without replacing an existing target."""
    if os.name=='nt':os.rename(source,target);return
    if sys.platform.startswith('linux'):
        libc=ctypes.CDLL(None,use_errno=True);rename=getattr(libc,'renameat2',None)
        if rename is None:raise AppError('LIBRARY_RENAME_UNSUPPORTED','当前系统不支持安全迁移目录',409)
        rename.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint];rename.restype=ctypes.c_int
        if rename(-100,os.fsencode(source),-100,os.fsencode(target),1)!=0:
            error=ctypes.get_errno();raise OSError(error,os.strerror(error),str(target))
        return
    raise AppError('LIBRARY_RENAME_UNSUPPORTED','当前系统不支持安全迁移目录',409)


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
            except OSError:raise AppError('LIBRARY_ROOT_RENAME_FAILED','目录迁移暂未完成，请重试',409)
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
