from dataclasses import dataclass
import hashlib
import os
from pathlib import Path


@dataclass
class Config:
    root: Path
    data: Path
    host: str = '127.0.0.1'
    port: int = 8788
    alist_url: str = 'http://127.0.0.1:5244'
    alist_username: str = 'admin'
    alist_password: str = ''
    alist_token: str = ''
    mikan_url: str = 'https://mikanani.me'
    secure_cookie: bool = False
    setup_token: str = ''
    worker_interval: float = 5
    rss_interval: int = 60
    session_hours: int = 24
    catalog_auto_update: bool = False
    alist_managed: bool = False
    sonarr_managed: bool = False
    sonarr_url: str = 'http://127.0.0.1:8989'
    sonarr_api_key: str = ''
    sonarr_api_version: str = 'v3'
    sonarr_library_path: str = ''
    storage_backend: str = 'alist'
    openlist_url: str = 'http://127.0.0.1:5244'
    openlist_username: str = 'admin'
    openlist_password: str = ''
    openlist_token: str = ''
    openlist_managed: bool = False
    openlist_mount_suffix: str = ''
    anilist_catalog_enabled: bool = False
    external_episode_artwork_enabled: bool = False

    @staticmethod
    def managed_sonarr_key(alist_password: str) -> str:
        return hashlib.sha256(('mikan115-sonarr-v1:' + alist_password).encode('utf-8')).hexdigest()

    @classmethod
    def from_env(cls):
        root = Path(__file__).resolve().parents[1]
        sonarr_managed = os.environ.get('SONARR_MANAGED','0')=='1'
        sonarr_key = os.environ.get('SONARR_API_KEY','')
        if sonarr_managed and not sonarr_key and os.environ.get('ALIST_PASSWORD'):
            sonarr_key=cls.managed_sonarr_key(os.environ['ALIST_PASSWORD'])
        return cls(root=root, data=Path(os.environ.get('MIKAN_DATA_DIR', root/'data')),
                   host=os.environ.get('MIKAN_HOST', '127.0.0.1'), port=int(os.environ.get('MIKAN_PORT', '8788')),
                   alist_url=os.environ.get('ALIST_URL', 'http://127.0.0.1:5244').rstrip('/'),
                   alist_username=os.environ.get('ALIST_USERNAME', 'admin'),
                   alist_password=os.environ.get('ALIST_PASSWORD', ''), alist_token=os.environ.get('ALIST_TOKEN', ''),
                   mikan_url=os.environ.get('MIKAN_URL', 'https://mikanani.me').rstrip('/'),
                   secure_cookie=os.environ.get('MIKAN_SECURE_COOKIE', '0') == '1',
                   setup_token=os.environ.get('MIKAN_SETUP_TOKEN', ''),
                   worker_interval=float(os.environ.get('MIKAN_WORKER_INTERVAL', '5')),
                   rss_interval=max(60, int(os.environ.get('MIKAN_RSS_INTERVAL', '60'))),
                   catalog_auto_update=os.environ.get('MIKAN_CATALOG_AUTO_UPDATE','1')=='1',
                   alist_managed=os.environ.get('ALIST_MANAGED','0')=='1',
                   sonarr_managed=sonarr_managed,
                   sonarr_url=os.environ.get('SONARR_URL','http://127.0.0.1:8989').rstrip('/'),
                   sonarr_api_key=sonarr_key if sonarr_managed else '',
                   sonarr_api_version=os.environ.get('SONARR_API_VERSION','v3'),
                   sonarr_library_path=os.environ.get('SONARR_LIBRARY_PATH',''),
                   storage_backend=os.environ.get('MIKAN_STORAGE_BACKEND','alist'),
                   openlist_url=os.environ.get('OPENLIST_URL','http://127.0.0.1:5244').rstrip('/'),
                   openlist_username=os.environ.get('OPENLIST_USERNAME','admin'),
                   openlist_password=os.environ.get('OPENLIST_PASSWORD',''),
                   openlist_token=os.environ.get('OPENLIST_TOKEN',''),
                   openlist_managed=os.environ.get('OPENLIST_MANAGED','0')=='1',
                   openlist_mount_suffix=os.environ.get('OPENLIST_MOUNT_SUFFIX',''),
                   anilist_catalog_enabled=os.environ.get('MIKAN_ANILIST_ENABLED','0')=='1',
                   external_episode_artwork_enabled=os.environ.get('MIKAN_EXTERNAL_EPISODE_ARTWORK','0')=='1')
