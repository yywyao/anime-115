"""Initialize private deployment values without replacing existing credentials."""
import os
import argparse
from pathlib import Path
import secrets

def selected_storage_backend(profiles=None):
    """Choose the managed storage service enabled for a new installation."""
    if profiles is None:
        profiles=os.environ.get('COMPOSE_PROFILES','')
    enabled={profile.strip() for profile in profiles.split(',') if profile.strip()}
    return 'openlist' if 'openlist' in enabled else 'alist'

def configure(root):
    root=Path(root).resolve()
    dest=root/'.env'
    uid=os.getuid() if hasattr(os,'getuid') else 10001
    gid=os.getgid() if hasattr(os,'getgid') else 10001
    if uid==0:uid=gid=10001
    target=root/'runtime'/'app'
    library=target/'library'
    if not target.resolve().is_relative_to(root) or library.resolve().parent!=target.resolve() or library.is_symlink():
        raise SystemExit('Unsafe runtime directory')
    existing=dest.is_file()
    if existing and target.is_dir() and library.is_dir():
        print('Existing private configuration retained.')
        return
    if existing and hasattr(os,'geteuid') and os.geteuid()==0:
        saved={}
        for line in dest.read_text(encoding='utf-8-sig').splitlines():
            name,separator,value=line.partition('=')
            name=name.strip()
            if separator and name in {'APP_UID','APP_GID'}:
                value=value.split('#',1)[0].strip().strip('\"\'')
                if not value.isascii() or not value.isdecimal():raise SystemExit(f'Invalid {name} in .env')
                saved[name]=int(value)
        uid=saved.get('APP_UID',10001);gid=saved.get('APP_GID',10001)
    for directory in (target,library):
        if directory.is_dir():continue
        directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        directory.chmod(0o700)
        if hasattr(os,'geteuid') and os.geteuid()==0:os.chown(directory,uid,gid)
    if dest.exists():
        print('Existing private configuration retained.')
        return
    storage_backend=selected_storage_backend()
    settings={
        'MIKAN_SETUP_TOKEN':secrets.token_urlsafe(32),
        'ALIST_PASSWORD':secrets.token_urlsafe(32),
        'SONARR_API_KEY':secrets.token_hex(32),
        'OPENLIST_ADMIN_PASSWORD':secrets.token_urlsafe(32),
        'MIKAN_STORAGE_BACKEND':storage_backend,
        'OPENLIST_MANAGED':'1' if storage_backend=='openlist' else '0',
        'ALIST_MANAGED':'1' if storage_backend=='alist' else '0',
        'MIKAN_ANILIST_ENABLED':'0',
        'APP_UID':str(uid),'APP_GID':str(gid),'MIKAN_PORT':'8788',
        'MIKAN_SECURE_COOKIE':'0','MIKAN_URL':'https://mikanani.me',
    }
    try:fd=os.open(dest,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    except FileExistsError:
        print('Existing private configuration retained.')
        return
    with os.fdopen(fd,'w',encoding='utf-8',newline='\n') as output:
        output.write('# Private deployment values. Never share or package this file.\n')
        for key,value in settings.items():output.write(key+'='+value+'\n')
    print('Private deployment configuration created.')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description='Initialize private deployment values.')
    parser.add_argument('--sonarr',action='store_true',help=argparse.SUPPRESS)
    parser.parse_args()
    configure(Path(__file__).resolve().parents[1])
