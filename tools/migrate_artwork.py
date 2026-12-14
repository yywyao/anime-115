"""Offline, additive migration of verified public artwork. Stop the destination first."""
import argparse, collections, hashlib, json, re, sqlite3, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mikan115.artwork_cache import ArtworkCache, _MIME_EXT
from mikan115.store import Store
from mikan115.errors import AppError

def migrate(source, target):
    source, target = source.resolve(), target.resolve()
    if source == target:
        raise ValueError("Choose a separate destination")
    root = source / "artwork-cache"
    if root.resolve() != root:
        raise ValueError("Source cache must be a real directory")
    counts = collections.Counter()
    db = sqlite3.connect((source / "mikan115.sqlite").as_uri()+"?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    cache = ArtworkCache(Store(target))
    try:
        for row in db.execute("""SELECT cache_key,kind,source_url,file_name,mime_type,sha256,size,
            verified_textless,fetched_at FROM artwork_cache WHERE state='ready'
            AND kind IN ('poster','backdrop','episode') ORDER BY fetched_at DESC"""):
            try:
                k, kind, url = row['cache_key'], row['kind'], row['source_url']
                scope = k.partition(':')[2]
                if kind != 'episode' and not row['verified_textless']:
                    counts['unreviewed'] += 1
                    continue
                if (kind == 'episode' and not re.fullmatch(r'tv:[0-9]+:s[0-9]+:e[1-9][0-9]*', scope)
                        or cache.key(scope,kind) != k or not url or cache.allowed_url(url) != url):
                    raise ValueError()
                prev = cache.store.one('SELECT * FROM artwork_cache WHERE cache_key=?',(k,))
                if prev and (cache._has_file(prev) or prev['source_url'] != url or prev['next_retry']):
                    counts['kept'] += 1
                    continue
                mime, digest, name = row['mime_type'], row['sha256'], row['file_name']
                if not re.fullmatch('[0-9a-f]{64}',digest) or name != digest + _MIME_EXT[mime]:
                    raise ValueError()
                path = root/name
                if path.resolve()!=path or not 0 < path.stat().st_size == row['size'] <= cache.max_bytes:
                    raise ValueError()
                body = path.read_bytes()
                if hashlib.sha256(body).hexdigest() != digest:
                    raise ValueError()
                cache._validate_body(body,mime)
                cache._write(name,body)
                cache._save(k,kind,url,name,mime,len(body),digest,row['fetched_at'],kind!='episode')
                counts[kind] += 1
            except (AppError, OSError, ValueError, KeyError, TypeError):
                counts['invalid_or_missing'] += 1
    finally:
        db.close()
        cache.close()
    return counts

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('target',type=Path)
    args=parser.parse_args()
    print(json.dumps(migrate(args.source,args.target)))
