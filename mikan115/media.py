"""Optional media-server refresh, NFO generation and scoped STRM support.

The module intentionally keeps provider credentials and 115 access out of
metadata files.  Media-server credentials are encrypted by :class:`Store` and
STRM files contain a revocable, single-file application URL only.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import time
import urllib.parse
import xml.etree.ElementTree as ET

from .errors import AppError, ProviderError
from .http_client import HTTP
from .notifications import report_health


_PROVIDERS = {"emby", "jellyfin", "plex"}
_VIDEO_EXTENSIONS = {".mkv", ".mp4", ".avi", ".mov", ".webm", ".ts", ".m2ts", ".flv", ".wmv"}


def _url(value: str) -> str:
    value = str(value or "").strip().rstrip("/")
    try:
        parsed = urllib.parse.urlsplit(value)
        parsed.port
    except (ValueError, TypeError):
        raise AppError("INVALID_MEDIA_URL", "媒体服务地址无效")
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment or ".." in parsed.path.split("/")
            or len(value) > 2048 or any(ord(char) < 33 for char in value)):
        raise AppError("INVALID_MEDIA_URL", "媒体服务地址无效")
    return value


def _bounded_text(value, max_length=300):
    if value is None:
        return ""
    text = str(value).strip()
    if len(text) > max_length or any(ord(char) < 32 and char not in "\t\n" for char in text):
        raise AppError("INVALID_MEDIA_SETTINGS", "媒体服务设置无效")
    return text


def _safe_relative(path: Path, root: Path) -> Path:
    path = Path(path).resolve()
    root = Path(root).resolve()
    if not path.is_relative_to(root):
        raise AppError("UNSAFE_MEDIA_PATH", "媒体路径不在受控目录内")
    return path


class MediaServerManager:
    """Manage optional refresh-only integrations for Emby, Jellyfin and Plex."""

    def __init__(self, store, root=None, http=None):
        self.store = store
        self.root = Path(root or (Path(store.data) / "library")).resolve()
        self.http = http or HTTP(timeout=8)
        with self.store.transaction() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS media_servers (
                  id TEXT PRIMARY KEY, provider TEXT NOT NULL, url TEXT NOT NULL,
                  enabled INTEGER NOT NULL DEFAULT 1, config_encrypted TEXT NOT NULL,
                  libraries_json TEXT NOT NULL DEFAULT '[]', path_map_json TEXT NOT NULL DEFAULT '{}',
                  last_refresh REAL NOT NULL DEFAULT 0, last_checked REAL NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '',
                  updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS media_refreshes (
                  id INTEGER PRIMARY KEY, server_id TEXT NOT NULL REFERENCES media_servers(id),
                  paths_json TEXT NOT NULL, status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '',
                  created_at REAL NOT NULL, finished_at REAL NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS media_refresh_outbox (
                  id INTEGER PRIMARY KEY, task_id TEXT NOT NULL, server_id TEXT NOT NULL,
                  paths_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'QUEUED',
                  attempts INTEGER NOT NULL DEFAULT 0, next_retry REAL NOT NULL DEFAULT 0,
                  error TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL,
                  UNIQUE(task_id,server_id)
                );
                CREATE INDEX IF NOT EXISTS media_refresh_outbox_due ON media_refresh_outbox(status,next_retry);
                """
            )
            columns={row['name'] for row in db.execute('PRAGMA table_info(media_servers)')}
            if 'last_checked' not in columns:db.execute("ALTER TABLE media_servers ADD COLUMN last_checked REAL NOT NULL DEFAULT 0")

    def _row(self, server_id):
        return self.store.one("SELECT * FROM media_servers WHERE id=?", (str(server_id),))

    def set_root(self, root):
        self.root = Path(root).resolve()

    def _config(self, row):
        return json.loads(self.store.decrypt(row["config_encrypted"]))

    def list(self):
        rows = self.store.all("SELECT * FROM media_servers ORDER BY id")
        return [self._public(row) for row in rows]

    def _public(self, row):
        return {
            "id": row["id"], "provider": row["provider"], "url": row["url"],
            "enabled": bool(row["enabled"]),
            "libraries": json.loads(row["libraries_json"] or "[]"),
            "path_map": json.loads(row["path_map_json"] or "{}"),
            "last_refresh": row["last_refresh"] or None,
            "error": row["last_error"] or None,
        }

    def configure(self, server_id, body):
        if not isinstance(body, dict) or set(body) - {"id", "provider", "url", "token", "api_key", "enabled", "libraries", "path_map", "clear", "check"}:
            raise AppError("INVALID_MEDIA_SETTINGS", "媒体服务设置无效")
        server_id = str(server_id or body.get("id") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", server_id):
            raise AppError("INVALID_MEDIA_SETTINGS", "媒体服务名称无效")
        row = self._row(server_id)
        if body.get("clear") is True:
            with self.store.transaction() as db:
                db.execute("DELETE FROM media_refresh_outbox WHERE server_id=?", (server_id,))
                db.execute("DELETE FROM media_refreshes WHERE server_id=?", (server_id,))
                db.execute("DELETE FROM media_servers WHERE id=?", (server_id,))
            return {"deleted": True, "id": server_id}
        provider = str(body.get("provider") or (row["provider"] if row else "")).lower()
        if provider not in _PROVIDERS:
            raise AppError("INVALID_MEDIA_SETTINGS", "请选择 Emby、Jellyfin 或 Plex")
        url = _url(body.get("url") or (row["url"] if row else ""))
        old = self._config(row) if row else {}
        previous_secret=old.get('token','') if (old.get('url'),old.get('provider'))==(url,provider) else ''
        secret = _bounded_text(body.get("token") or body.get("api_key") or previous_secret, 4096)
        if not secret or any(ord(char)<33 for char in secret):
            raise AppError("MEDIA_CREDENTIALS_REQUIRED", "请填写媒体服务令牌")
        libraries = body.get("libraries", json.loads(row["libraries_json"]) if row else [])
        path_map = body.get("path_map", json.loads(row["path_map_json"]) if row else {})
        if not isinstance(libraries, list) or len(libraries) > 100:
            raise AppError("INVALID_MEDIA_SETTINGS", "媒体库设置无效")
        libraries = [_bounded_text(item, 200) for item in libraries]
        if not isinstance(path_map, dict) or len(path_map) > 100:
            raise AppError("INVALID_MEDIA_SETTINGS", "路径映射设置无效")
        path_map = {_bounded_text(key, 500): _bounded_text(value, 500) for key, value in path_map.items()}
        if any((key!='.' and (_safe_relative(self.root/key,self.root)==self.root)) or not value
               or any(ord(char)<32 for char in value) for key,value in path_map.items()):
            raise AppError('INVALID_MEDIA_SETTINGS','路径映射无效')
        if 'enabled' in body and type(body['enabled']) is not bool:
            raise AppError('INVALID_MEDIA_SETTINGS','媒体服务设置无效')
        candidate = {"provider": provider, "url": url, "token": secret}
        now = time.time()
        with self.store.transaction() as db:
            db.execute(
                """INSERT INTO media_servers(id,provider,url,enabled,config_encrypted,libraries_json,path_map_json,updated_at)
                   VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET provider=excluded.provider,url=excluded.url,
                   enabled=excluded.enabled,config_encrypted=excluded.config_encrypted,libraries_json=excluded.libraries_json,
                   path_map_json=excluded.path_map_json,updated_at=excluded.updated_at""",
                (server_id, provider, url, int(body.get("enabled",bool(row['enabled']) if row else True)),
                 self.store.encrypt(json.dumps(candidate)), json.dumps(libraries), json.dumps(path_map), now),
            )
            if row and (provider,url)!=(row['provider'],row['url']):
                db.execute("DELETE FROM media_refresh_outbox WHERE server_id=?",(server_id,))
                db.execute("UPDATE media_servers SET last_checked=0,last_refresh=0,last_error='' WHERE id=?",(server_id,))
        if body.get("check") is True:
            self.check(server_id)
        return self.status(server_id)

    def status(self, server_id=None):
        if server_id is not None:
            row = self._row(server_id)
            if not row:
                return {"configured": False, "id": str(server_id)}
            pending=self.store.one("SELECT COUNT(*) AS count FROM media_refresh_outbox WHERE server_id=? AND status IN ('QUEUED','RETRY')",(str(server_id),))
            return {"configured": True, "ready": bool(row['last_checked'] and not row['last_error']), "checked": bool(row['last_checked']), "pending_refreshes": int(pending['count']) if pending else 0, **self._public(row)}
        return {"servers": [self.status(row["id"]) for row in self.store.all("SELECT id FROM media_servers ORDER BY id")]}

    def _ready(self, row):
        try:
            self._provider_call(row, "system")
            return True
        except AppError:
            return False

    def _headers(self, config):
        token = config["token"]
        if config["provider"] == "plex":
            return {"X-Plex-Token": token}
        return {"X-Emby-Token": token}

    def _provider_call(self, row, action, body=None, query=None):
        config = self._config(row)
        provider, url = config["provider"], config["url"]
        if action == "system":
            if provider == 'plex':
                return self._provider_call(row,'libraries')
            data=self.http.json('GET',url+'/System/Info',headers=self._headers(config))
            if not isinstance(data.get('Id'),str) or not data['Id']:
                raise ProviderError('INVALID_MEDIA_RESPONSE','媒体服务响应无效')
            return data
        if action == "libraries":
            path = "/library/sections" if provider == "plex" else "/Library/VirtualFolders"
            data=self.http.json('GET',url+path,headers=self._headers(config),allow_list=provider!='plex')
            if provider=='plex':
                container=data.get('MediaContainer')
                if not isinstance(container,dict):raise ProviderError('INVALID_MEDIA_RESPONSE','媒体服务响应无效')
                data=container.get('Directory',[])
            if not isinstance(data,list) or any(not isinstance(value,dict) for value in data):
                raise ProviderError('INVALID_MEDIA_RESPONSE','媒体服务响应无效')
            return data
        if action == "refresh":
            if provider == "plex":
                libraries=self._library_ids(row)
                if not libraries:raise AppError('MEDIA_LIBRARY_REQUIRED','请选择媒体库',409)
                for library_id in libraries:
                    self.http.open("POST", f"{url}/library/sections/{urllib.parse.quote(str(library_id), safe='')}/refresh", headers=self._headers(config)).close()
                return {"accepted": True}
            payload = {"Updates": [{"Path": path,"UpdateType":"Created"} for path in (body or [])]}
            self.http.open("POST", url + "/Library/Media/Updated", body=payload, headers=self._headers(config)).close()
            return {"accepted": True}
        raise AppError("INVALID_MEDIA_ACTION", "媒体服务操作无效")

    def _library_ids(self, row):
        configured = json.loads(row["libraries_json"] or "[]")
        if configured:
            return configured
        rows=self._provider_call(row,'libraries')
        key='key' if row['provider']=='plex' else 'Id'
        return [value[key] for value in rows if value.get(key)]

    def libraries(self, server_id):
        row = self._row(server_id)
        if not row:
            raise AppError("MEDIA_SERVER_NOT_FOUND", "媒体服务不存在", 404)
        return self._provider_call(row,'libraries')

    def check(self, server_id):
        row = self._row(server_id)
        if not row:
            raise AppError("MEDIA_SERVER_NOT_FOUND", "媒体服务不存在", 404)
        try:
            self._provider_call(row, "system")
        except AppError as error:
            with self.store.transaction() as db:
                db.execute("UPDATE media_servers SET last_checked=?,last_error=? WHERE id=?", (time.time(),error.code, server_id))
            raise
        with self.store.transaction() as db:
            db.execute("UPDATE media_servers SET last_checked=?,last_error='' WHERE id=?", (time.time(),server_id))
        return self.status(server_id)

    def refresh(self, server_id, paths):
        row = self._row(server_id)
        if not row or not row["enabled"]:
            raise AppError("MEDIA_SERVER_NOT_FOUND", "媒体服务未启用", 404)
        if not isinstance(paths, list) or not paths or len(paths) > 100:
            raise AppError("INVALID_MEDIA_PATH", "媒体路径无效")
        verified = []
        for value in paths:
            try:
                path = _safe_relative(Path(value), self.root)
                ready=path.is_file()
            except (OSError,TypeError,ValueError):
                raise AppError("INVALID_MEDIA_PATH", "媒体路径无效") from None
            if not ready or (path.suffix.lower() not in _VIDEO_EXTENSIONS and not (
                    path.suffix.lower()=='.strm' and self.store.one("SELECT 1 FROM strm_items WHERE target_path=? AND status='ACTIVE'",(str(path),)))):
                raise AppError("MEDIA_FILE_NOT_READY", "媒体文件尚未完成入库", 409)
            verified.append(str(path))
        stamp = time.time()
        try:
            mapping=json.loads(row['path_map_json'])
            mapped=[]
            for value in verified:
                path=Path(value)
                for folder,destination in sorted(mapping.items(),key=lambda pair:-len(pair[0])):
                    source=_safe_relative(self.root/folder,self.root)
                    if path.is_relative_to(source):
                        suffix=path.relative_to(source).as_posix()
                        mapped.append(destination.rstrip('/\\')+'/'+suffix)
                        break
                else:mapped.append(value)
            self._provider_call(row, "refresh", body=mapped)
        except AppError as error:
            with self.store.transaction() as db:
                db.execute("INSERT INTO media_refreshes(server_id,paths_json,status,error,created_at) VALUES(?,?,?,?,?)", (server_id, json.dumps(verified), "FAILED", error.code, stamp))
                db.execute("UPDATE media_servers SET last_error=? WHERE id=?", (error.code, server_id))
            report_health(self.store,'media_refresh_failed',server_id,False,threshold=1)
            raise
        with self.store.transaction() as db:
            db.execute("INSERT INTO media_refreshes(server_id,paths_json,status,created_at,finished_at) VALUES(?,?,?,?,?)", (server_id, json.dumps(verified), "COMPLETE", stamp, time.time()))
            db.execute("UPDATE media_servers SET last_refresh=?,last_error='' WHERE id=?", (time.time(), server_id))
        report_health(self.store,'media_refresh_failed',server_id,True,threshold=1)
        return {"accepted": True, "server_id": server_id, "count": len(verified)}

    def refresh_selected(self,server_id):
        row=self._row(server_id)
        if not row or not row['enabled']:
            raise AppError('MEDIA_SERVER_NOT_FOUND','媒体服务未启用',404)
        ids=json.loads(row['libraries_json'])
        if not ids:
            raise AppError('MEDIA_LIBRARY_REQUIRED','请先选择媒体库',409)
        config=self._config(row)
        for ident in ids:
            ident=urllib.parse.quote(ident,safe='')
            path=f'/library/sections/{ident}/refresh' if row['provider']=='plex' else f'/Items/{ident}/Refresh?Recursive=true'
            self.http.open('POST',config['url']+path,headers=self._headers(config)).close()
        with self.store.transaction() as db:
            db.execute("UPDATE media_servers SET last_refresh=?,last_error='' WHERE id=?",(time.time(),server_id))
        return {'accepted':True}

    def enqueue_paths(self, task_id, paths):
        if not isinstance(paths, list) or not paths:
            return {"queued": 0}
        now=time.time();queued=0
        for server in self.store.all("SELECT id,enabled FROM media_servers WHERE enabled=1"):
            safe=[]
            for value in paths:
                try:safe.append(str(_safe_relative(Path(value),self.root)))
                except (OSError,TypeError,ValueError):raise AppError('INVALID_MEDIA_PATH','媒体路径无效') from None
            with self.store.transaction() as db:
                row=db.execute("INSERT OR IGNORE INTO media_refresh_outbox(task_id,server_id,paths_json,status,next_retry,created_at,updated_at) VALUES(?,?,?,'QUEUED',0,?,?)",(str(task_id),server['id'],json.dumps(safe),now,now))
                queued+=row.rowcount
        return {"queued":queued}

    def retry_failed(self, server_id):
        row = self.store.one("SELECT * FROM media_refreshes WHERE server_id=? AND status='FAILED' ORDER BY id DESC LIMIT 1", (server_id,))
        if not row:
            raise AppError("MEDIA_REFRESH_NOT_FOUND", "没有待重试的刷新任务", 404)
        return self.refresh(server_id, json.loads(row["paths_json"]))

    def tick(self, limit=3):
        """Deliver a bounded durable refresh outbox with exponential backoff."""
        retried = []
        now=time.time()
        rows = self.store.all("SELECT * FROM media_refresh_outbox WHERE status IN ('QUEUED','RETRY') AND next_retry<=? ORDER BY id LIMIT ?", (now,max(0, int(limit))))
        for row in rows:
            try:
                retried.append(self.refresh(row["server_id"], json.loads(row["paths_json"])))
                with self.store.transaction() as db:
                    db.execute("UPDATE media_refresh_outbox SET status='DONE',error='',updated_at=? WHERE id=?",(time.time(),row['id']))
            except AppError as error:
                attempts=int(row['attempts'])+1
                delay=min(3600,30*(2**min(attempts,7)))
                with self.store.transaction() as db:
                    db.execute("UPDATE media_refresh_outbox SET status='RETRY',attempts=?,next_retry=?,error=?,updated_at=? WHERE id=?",(attempts,time.time()+delay,error.code,time.time(),row['id']))
                continue
        return retried


def _xml_text(parent, tag, value):
    if value is None or value == "":
        return
    ET.SubElement(parent, tag).text = str(value)


class NfoWriter:
    """Write optional Kodi/Emby-compatible NFO files from explicit metadata."""

    def __init__(self, root):
        self.root = Path(root).resolve()

    def write(self, video_path, metadata, episode=None, *, series_path=None, overwrite=False, strm=False):
        video = _safe_relative(Path(video_path), self.root)
        if not video.is_file() or video.suffix.lower() not in (_VIDEO_EXTENSIONS|{'.strm'} if strm else _VIDEO_EXTENSIONS):
            raise AppError("MEDIA_FILE_NOT_READY", "媒体文件尚未完成入库", 409)
        if not isinstance(metadata, dict):
            raise AppError("INVALID_MEDIA_METADATA", "媒体元数据无效")
        title = metadata.get("title_zh") or metadata.get("title")
        root = ET.Element("movie" if str(metadata.get("media_type") or metadata.get("type") or "series").lower() == "movie" else "episodedetails")
        _xml_text(root, "title" if root.tag == "movie" else "showtitle", title)
        _xml_text(root, "originaltitle", metadata.get("original_title"))
        _xml_text(root, "year", metadata.get("year"))
        _xml_text(root, "title", (episode or {}).get("title") if root.tag != "movie" and isinstance(episode, dict) else None)
        if root.tag != "movie" and isinstance(episode, dict):
            _xml_text(root, "season", episode.get("season"))
            _xml_text(root, "episode", episode.get("episode"))
            _xml_text(root, "aired", episode.get("air_date"))
        if root.tag=="movie" and str(metadata.get('tmdb_id') or '').isdigit():
            ET.SubElement(root,'uniqueid',type='tmdb',default='true').text=str(metadata['tmdb_id'])
        if root.tag != "movie":
            series_dir=_safe_relative(Path(series_path),self.root) if series_path is not None else video.parent
            if not video.is_relative_to(series_dir):raise AppError('UNSAFE_MEDIA_PATH','系列目录不匹配',409)
            show = series_dir / "tvshow.nfo"
            if not show.exists() or overwrite:
                show_root = ET.Element("tvshow")
                _xml_text(show_root, "title", title)
                _xml_text(show_root, "originaltitle", metadata.get("original_title"))
                _xml_text(show_root, "year", metadata.get("year"))
                if str(metadata.get('tmdb_id') or '').isdigit():
                    ET.SubElement(show_root,'uniqueid',type='tmdb',default='true').text=str(metadata['tmdb_id'])
                self._atomic(show, show_root)
            if video.parent!=series_dir and isinstance(episode,dict) and type(episode.get('season')) is int:
                season_file=video.parent/'season.nfo'
                if not season_file.exists():
                    season_root=ET.Element('season')
                    _xml_text(season_root,'seasonnumber',episode['season'])
                    self._atomic(season_file,season_root)
        else:
            show = None
        nfo = video.with_suffix(".nfo")
        if nfo.exists() and not overwrite:
            return {"show": str(show) if show else None, "episode": str(nfo), "written": False}
        self._atomic(nfo, root)
        return {"show": str(show) if show else None, "episode": str(nfo), "written": True}

    @staticmethod
    def _atomic(path, root):
        payload = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        temp = path.with_name("." + path.name + ".tmp-" + secrets.token_hex(6))
        try:
            with open(temp, "xb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            try:os.link(temp,path)
            except FileExistsError:pass
        finally:
            if temp.exists():
                temp.unlink()


class StrmManager:
    """Create owner-scoped STRM files without placing provider credentials in them."""

    def __init__(self, store, root, endpoint="/api/strm", ttl=0):
        self.store, self.root, self.endpoint, self.ttl = store, Path(root).resolve(), endpoint.rstrip("/"), int(ttl)
        with self.store.transaction() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS strm_items (
                  id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE, transfer_id TEXT NOT NULL,
                  file_id TEXT NOT NULL, owner_user_id INTEGER NOT NULL, target_path TEXT NOT NULL,
                  source_name TEXT NOT NULL, size INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'ACTIVE',
                  expires_at REAL NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS strm_owner ON strm_items(owner_user_id,status);
                """
            )

    def _secret(self):
        value = self.store.setting("strm_signing_secret")
        if not value:
            value = self.store.encrypt(secrets.token_urlsafe(48))
            self.store.set_setting("strm_signing_secret", value)
        return self.store.decrypt(value).encode()

    def set_root(self, root):
        self.root = Path(root).resolve()

    def _token(self, payload):
        raw = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).rstrip(b"=")
        signature = hmac.new(self._secret(), raw, hashlib.sha256).digest()
        return raw.decode() + "." + base64.urlsafe_b64encode(signature).rstrip(b"=").decode()

    def _decode(self, token):
        try:
            raw, signature = str(token).split(".", 1)
            raw_bytes = raw.encode()
            expected = hmac.new(self._secret(), raw_bytes, hashlib.sha256).digest()
            supplied = base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4))
            if not hmac.compare_digest(expected, supplied):
                raise ValueError
            payload = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
            if not isinstance(payload, dict) or (int(payload.get("exp", 0)) > 0 and int(payload.get("exp", 0)) < int(time.time())):
                raise ValueError
            return payload
        except (ValueError, TypeError, KeyError, json.JSONDecodeError, UnicodeError):
            raise AppError("STRM_TOKEN_INVALID", "STRM 播放链接已失效", 401)

    def create(self, transfer_id, file_id, owner_user_id, video_path, source_name, size, *, base_url="", owner_is_admin=False):
        video = _safe_relative(Path(video_path), self.root)
        if not video.is_file() or video.suffix.lower() not in _VIDEO_EXTENSIONS:
            raise AppError("MEDIA_FILE_NOT_READY", "媒体文件尚未完成入库", 409)
        if int(size) != video.stat().st_size:
            raise AppError("MEDIA_FILE_CHANGED", "媒体文件已改变", 409)
        item_id = secrets.token_hex(16)
        payload = {"id": item_id, "transfer": str(transfer_id), "file": str(file_id), "owner": int(owner_user_id), "admin": bool(owner_is_admin), "exp": int(time.time()) + self.ttl if self.ttl > 0 else 0}
        token = self._token(payload)
        now = time.time()
        with self.store.transaction() as db:
            db.execute("INSERT INTO strm_items(id,token_hash,transfer_id,file_id,owner_user_id,target_path,source_name,size,expires_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)", (item_id, hashlib.sha256(token.encode()).hexdigest(), str(transfer_id), str(file_id), int(owner_user_id), str(video), _bounded_text(source_name, 500), int(size), payload["exp"], now, now))
        target = video.with_suffix(".strm")
        self._write_strm(target, (base_url.rstrip("/") + self.endpoint + "/" + token) if base_url else self.endpoint + "/" + token)
        return {"id": item_id, "path": str(target), "url": self.endpoint + "/" + token, "expires_at": payload["exp"]}

    def create_cloud(self, transfer_id, file_id, owner_user_id, target_path, source_name, size, *, base_url):
        """Create a STRM sidecar for a verified cloud file without a VPS video."""
        target = _safe_relative(Path(target_path), self.root).with_suffix('.strm')
        if Path(source_name).suffix.lower() not in _VIDEO_EXTENSIONS:
            raise AppError("MEDIA_FILE_NOT_READY", "文件不是支持的视频格式", 409)
        if int(size) <= 0:
            raise AppError("MEDIA_FILE_CHANGED", "文件大小无效", 409)
        origin=_url(base_url)
        target.parent.mkdir(parents=True, exist_ok=True)
        existing = self.store.one("""SELECT id,token_hash,expires_at,target_path FROM strm_items
            WHERE transfer_id=? AND file_id=? AND owner_user_id=? AND status IN ('ACTIVE','WRITING')""",
            (transfer_id,file_id,owner_user_id))
        if existing:
            # Retain the existing capability and path when the cloud folder is renamed.
            token=self._token({'id':existing['id'],'exp':int(existing['expires_at'])})
            if hashlib.sha256(token.encode()).hexdigest()!=existing['token_hash']:
                raise AppError('STRM_CONFLICT','STRM 记录不一致',409)
            item_id=existing['id'];target=_safe_relative(Path(existing['target_path']),self.root)
        else:
            now=time.time();item_id=secrets.token_hex(16)
            token=self._token({'id':item_id,'exp':0})
            if target.exists() or self.store.one("SELECT 1 FROM strm_items WHERE target_path=? AND status IN ('ACTIVE','WRITING')",(str(target),)):
                raise AppError('STRM_CONFLICT','STRM 文件已存在，未覆盖',409)
            with self.store.transaction() as db:
                db.execute("""INSERT INTO strm_items(id,token_hash,transfer_id,file_id,owner_user_id,target_path,source_name,size,status,expires_at,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,'WRITING',0,?,?)""",
                           (item_id,hashlib.sha256(token.encode()).hexdigest(),transfer_id,file_id,
                            owner_user_id,str(target),source_name,int(size),now,now))
        url=self.endpoint+'/'+token
        value=origin+url+'\n'
        try:
            if not target.exists():self._write_strm(target,value.rstrip('\n'))
            if target.stat().st_size>8192 or target.read_text(encoding='utf-8')!=value:
                raise AppError('STRM_CONFLICT','STRM 文件已变化，未覆盖',409)
        except (OSError,UnicodeError):
            raise AppError('STRM_WRITE_FAILED','STRM 写入失败，请重试',409) from None
        with self.store.transaction() as db:
            db.execute("UPDATE strm_items SET status='ACTIVE',updated_at=? WHERE id=? AND status='WRITING'",(time.time(),item_id))
        return {'id':item_id,'url':url,'name':target.name}

    def _write_strm(self, target, url):
        _safe_relative(target, self.root)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name("." + target.name + ".tmp-" + secrets.token_hex(6))
        try:
            with open(temp, "x", encoding="utf-8") as handle:
                handle.write(url + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.link(temp, target)
        finally:
            if temp.exists():
                temp.unlink()

    def resolve(self, token, owner_user_id=None):
        if not isinstance(token,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,1024}\.[A-Za-z0-9_-]{43}',token):
            raise AppError('STRM_TOKEN_INVALID','STRM 播放链接已失效',401)
        payload = self._decode(token)
        row = self.store.one("SELECT * FROM strm_items WHERE id=? AND token_hash=? AND status='ACTIVE'", (payload.get("id"), hashlib.sha256(str(token).encode()).hexdigest()))
        if not row:
            raise AppError("STRM_NOT_FOUND", "STRM 文件不存在或已失效", 404)
        if owner_user_id is not None and row['owner_user_id']!=owner_user_id:
            raise AppError("STRM_ACCESS_DENIED", "无权访问此媒体", 403)
        return {"id": row["id"], "transfer_id": row["transfer_id"], "file_id": row["file_id"], "owner_user_id": row["owner_user_id"], "owner_is_admin": bool(payload.get("admin")), "path": row["target_path"], "size": row["size"], "source_name": row["source_name"]}

    def revoke(self, item_id, owner_user_id):
        with self.store.transaction() as db:
            updated = db.execute("UPDATE strm_items SET status='REVOKED',updated_at=? WHERE id=? AND owner_user_id=? AND status='ACTIVE'", (time.time(), str(item_id), int(owner_user_id)))
        if updated.rowcount != 1:
            raise AppError("STRM_NOT_FOUND", "STRM 文件不存在", 404)
        return {"revoked": True, "id": str(item_id)}

    def inventory(self, owner_user_id=None, transfer_id=''):
        if owner_user_id is None:
            return self.store.all("SELECT id,transfer_id,file_id,target_path,source_name,size,status,expires_at,created_at,updated_at FROM strm_items ORDER BY created_at DESC")
        return self.store.all("""SELECT id,transfer_id,file_id,target_path,source_name,size,status,expires_at,created_at,updated_at
            FROM strm_items WHERE owner_user_id=? AND (?='' OR transfer_id=?) ORDER BY created_at DESC LIMIT 1000""",
                              (int(owner_user_id),transfer_id,transfer_id))
