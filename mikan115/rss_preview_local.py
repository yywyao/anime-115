"""Bounded public whole-work RSS index, shared by work and episode previews.

Compatible with the isolated preview's mikan_rss_index(bid,ts,data,size).
References in episode/torrent paths are opaque IDs, never inferred BTIHs.
"""
import datetime
import hashlib
import json
import re
import sqlite3
import urllib.parse
import zlib

from . import releases
from .errors import ProviderError
from .feed_sources import FeedSources

HEX = re.compile(r'[a-f0-9]{40}', re.I)
CAP = 512
RSS_MAX = 1024 * 1024
RETENTION = 7 * 86400
MAX_TOTAL = 24 * 1024 * 1024


def _group_id(value):
    return str(value) if re.fullmatch(r'[1-9][0-9]{0,11}', str(value or '')) else ''


def _valid_key(value):
    return _group_id(value) or re.fullmatch(r'garden:[1-9][0-9]{0,11}',str(value))


def _clean(finder, records, garden=False):
    """The same positive public-field allowlist applies to legacy RSS rows."""
    if not isinstance(records,list):raise ValueError('invalid RSS index')
    result=[];seen=set();bounded=records[:CAP]
    for start in range(0,len(bounded),25):
        raw=bounded[start:start+25]
        flat=[]
        for row in raw:
            if not isinstance(row,dict) or not isinstance(row.get('resource'),dict):raise ValueError('invalid RSS row')
            flat.append({**row['resource'],'release':row.get('release') or {}})
        compact=finder.preview_cache.compact({'items':flat,'status':{}},'garden' if garden else 'mikan')['items']
        for item in compact:
            reference=str(item.get('mikan_reference') or '').lower()
            real=str(item.get('infohash') or '').lower()
            if garden:
                if not HEX.fullmatch(real) or item.get('resourceHash')!=real or real in seen:continue
                seen.add(real)
                release=item.pop('release')
                result.append({'key':real,'title':item.get('title',''),'resource':item,'release':release})
                continue
            if not HEX.fullmatch(reference):continue
            if real and not HEX.fullmatch(real):continue
            identity=real or hashlib.sha1(('mikan-ref:'+reference).encode()).hexdigest()
            if item.get('resourceHash')!=identity:continue
            # Two sources merge only by confirmed BTIH, never by title/episode.
            if identity in seen:continue
            seen.add(identity)
            release=item.pop('release');gid=_group_id(item.get('subgroupId') or release.get('group_id'))
            item.update(subgroupId=gid,infohash=real or None)
            release['group_id']=gid
            result.append({'key':identity,'title':item.get('title',''),'resource':item,'release':release})
    return result


def release_rows(finder, bid, feed, raw=None):
    if feed.provider!='mikan' or feed.kind!='bangumi' or str(feed.mikan_id)!=str(bid):
        raise ProviderError('RSS_SCOPE','蜜柑 RSS 归属不一致')
    reader=FeedSources(finder.catalogue.config,finder.catalogue)
    entries=reader.entries(feed,raw=raw)
    groupmap={}
    for item in finder.store.all('SELECT group_id,name FROM work_groups WHERE bangumi_id=?',(str(bid),)):
        name=str(item['name']).strip().casefold();gid=_group_id(item['group_id'])
        if gid and name:groupmap.setdefault(name,set()).add(gid)
    if _group_id(feed.group_id):
        # A numeric query parameter alone is not proof of a known subtitle group.
        known={g for values in groupmap.values() for g in values}
        if feed.group_id not in known:raise ProviderError('RSS_GROUP_UNVERIFIED','字幕组尚未核实')
    items=[]
    for row in entries:
        reference=str(row.get('resource_hash') or '').lower()
        if not row.get('episode_path') or not HEX.fullmatch(reference):continue
        if row.get('torrent'):
            name=urllib.parse.urlsplit(row['torrent']).path.rsplit('/',1)[-1]
            if name.lower()!=reference+'.torrent':continue
        real=str(row.get('infohash') or '').lower()
        if not HEX.fullmatch(real):real=''
        if not real and not row.get('torrent'):continue
        release=dict(row['release']);group=str(release.get('group') or '')
        exact=groupmap.get(group.strip().casefold(),set())
        gid=_group_id(feed.group_id) or (next(iter(exact)) if len(exact)==1 else '')
        release['group_id']=gid
        identity=real or hashlib.sha1(('mikan-ref:'+reference).encode()).hexdigest()
        resource={'resourceHash':identity,'title':row['title'],'mikan_reference':reference,'provider':'mikan',
                  'sources':['mikan'],'infohash':real or None,'sizeBytes':row.get('size'),
                  'subgroupId':gid,'subgroupName':group,'isBatch':bool(release.get('batch'))}
        if gid:resource.update(preview_group=gid,preview_page=1)
        if row.get('published_at'):
            resource['pubDate']=datetime.datetime.fromtimestamp(row['published_at'],datetime.timezone.utc).isoformat()
        items.append({'key':identity,'title':row['title'],'resource':resource,'release':release})
    return _clean(finder,items)


def load(finder,bid):
    if not _valid_key(bid):return [],None
    try:
        with finder.preview_cache._db() as db:
            row=db.execute('SELECT ts,data FROM mikan_rss_index WHERE bid=?',(str(bid),)).fetchone()
        if not row:return [],None
        decoder=zlib.decompressobj();raw=decoder.decompress(row['data'],RSS_MAX+1)
        if len(raw)>RSS_MAX or not decoder.eof or decoder.unused_data:return [],None
        return _clean(finder,json.loads(raw),str(bid).startswith('garden:')),row['ts']
    except (sqlite3.Error,ValueError,TypeError,OSError,zlib.error):return [],None


def save(finder,bid,items):
    if not _valid_key(bid):raise ValueError('invalid RSS identity')
    clean=_clean(finder,items,str(bid).startswith('garden:'))
    if not clean:return False
    raw=json.dumps(clean,ensure_ascii=False,separators=(',', ':'),allow_nan=False).encode()
    if len(raw)>RSS_MAX:return False
    payload=zlib.compress(raw,6);cache=finder.preview_cache
    # Keep the RSS sub-budget inside, rather than in addition to, the global
    # database budget. Eviction only touches this disposable public cache.
    limit=min(MAX_TOTAL,cache.budget//2)
    if len(payload)>limit:return False
    with cache._db() as db:
        db.execute('CREATE TABLE IF NOT EXISTS mikan_rss_index (bid TEXT PRIMARY KEY,ts REAL NOT NULL,data BLOB NOT NULL,size INTEGER NOT NULL)')
        while db.execute('SELECT COALESCE(SUM(size),0) FROM mikan_rss_index WHERE bid<>?',(str(bid),)).fetchone()[0]+len(payload)>limit:
            old=db.execute('SELECT bid FROM mikan_rss_index WHERE bid<>? ORDER BY ts LIMIT 1',(str(bid),)).fetchone()
            if not old:return False
            db.execute('DELETE FROM mikan_rss_index WHERE bid=?',(old[0],))
    reserve=len(payload)*2+32768
    while cache.disk_bytes()+reserve>cache.budget:
        with cache._db() as db:
            old=db.execute('SELECT key FROM snapshots ORDER BY verified LIMIT 1').fetchone()
            if old:db.execute('DELETE FROM snapshots WHERE key=?',(old[0],))
            else:
                old=db.execute('SELECT bid FROM mikan_rss_index WHERE bid<>? ORDER BY ts LIMIT 1',(str(bid),)).fetchone()
                if not old:return False
                db.execute('DELETE FROM mikan_rss_index WHERE bid=?',(old[0],))
    try:
        with cache._db() as db:
            db.execute('INSERT OR REPLACE INTO mikan_rss_index VALUES(?,?,?,?)',
                       (str(bid),cache.clock(),payload,len(payload)))
        return True
    except sqlite3.OperationalError as error:
        if 'full' not in str(error).lower():raise
        return False


def groups(items):
    found={}
    for row in items:
        resource=row['resource'];gid=_group_id(resource.get('subgroupId'))
        if gid and resource.get('subgroupName'):
            found.setdefault(gid,{'id':gid,'name':resource['subgroupName'],'more':False})
    return list(found.values())


def warm(finder,work,bid):
    """Caller owns the shared source rate gate; one whole-work public RSS GET."""
    if not _group_id(bid) or str(work.get('mikan_id') or work.get('mikanBangumiId') or '')!=str(bid):
        raise ProviderError('RSS_SCOPE','未确认蜜柑作品')
    reader=FeedSources(finder.catalogue.config,finder.catalogue)
    source=reader.search({**work,'mikan_id':str(bid)},'mikan')
    old,_=load(finder,bid)
    rows=finder._upstream(lambda:release_rows(finder,bid,source))
    if not rows:raise ProviderError('RSS_PARTIAL_EMPTY','RSS 无可核验条目，不能判定作品无资源')
    old_groups={r['resource']['mikan_reference']:r for r in old if _group_id(r['resource'].get('subgroupId'))}
    merged={}
    for row in rows+old:
        resource=row['resource'];ref=resource['mikan_reference']
        if not resource.get('subgroupId') and ref in old_groups:
            prior=old_groups[ref]['resource'];resource.update(subgroupId=prior['subgroupId'],subgroupName=prior['subgroupName'])
            row['release']['group_id']=prior['subgroupId']
        # One release reference may gain a confirmed BTIH on a later feed read.
        merged.setdefault(ref,row)
    combined=_clean(finder,list(merged.values())[:CAP])
    if not save(finder,bid,combined):raise ProviderError('RSS_CACHE_BUDGET','公开资源缓存空间不足，保留旧快照')
    prior={r['resource']['mikan_reference']:r['resource'] for r in old}
    changed=any(r['resource']['mikan_reference'] not in prior or
                r['resource'].get('resourceHash')!=prior[r['resource']['mikan_reference']].get('resourceHash') or
                (r['resource'].get('subgroupId') and r['resource'].get('subgroupId')!=prior[r['resource']['mikan_reference']].get('subgroupId'))
                for r in rows)
    if changed:
        with finder.preview_cache._db() as db:
            db.execute("UPDATE episode_targets SET complete=0,cursor=1,due=0,last_outcome='pending' WHERE source='mikan' AND source_id=? AND complete=1",(str(bid),))
    page=combined[:finder.PAGE_SIZE]
    return page,page,len(combined)>len(page),{},groups(combined)


def warm_garden(finder,work,subject):
    # FeedSources checks the namespaced subject on each item, including feeds
    # returned unfiltered by an upstream cache. Never infer a hash from a link.
    if not _group_id(subject) or str(finder.catalogue.browse_subject(work))!=str(subject):
        raise ProviderError('RSS_SCOPE','未确认 Bangumi 作品')
    reader=FeedSources(finder.catalogue.config,finder.catalogue,finder.http)
    source=reader.search(work,'garden')
    entries=finder._upstream(lambda:reader.entries(source))
    rows=[]
    for item in entries:
        identity=item.get('infohash') or ''
        if item.get('garden_subject_id')!=str(subject) or not HEX.fullmatch(identity):continue
        stamp=item.get('published_at')
        date=datetime.datetime.fromtimestamp(stamp,datetime.timezone.utc).isoformat() if stamp else ''
        resource={'resourceHash':identity,'infohash':identity,'title':item['title'],'sources':['garden'],
                  'provider':'garden','size_bytes':item.get('size'),'pubDate':date,'seeders':item.get('seeders')}
        rows.append({'resource':resource,'release':item['release']})
    rows=_clean(finder,rows,True)
    if not rows:return None
    key='garden:'+str(subject)
    old,_=load(finder,key)
    prior={r['key'] for r in old}
    combined=_clean(finder,rows+old,True)
    if save(finder,key,combined) and any(r['key'] not in prior for r in rows):
        with finder.preview_cache._db() as db:
            db.execute("UPDATE episode_targets SET complete=0,cursor=1,due=0,last_outcome='pending' WHERE source='garden' AND source_id=? AND complete=1",(str(subject),))
    page=combined[:finder.PAGE_SIZE]
    return page,page,len(combined)>len(page),{},[]


def visible(finder,bid,selection=None,page=1,query='',group=''):
    rows,stamp=load(finder,bid)
    if not rows:return None
    hits=finder.episode_items(rows,selection)
    hits=[row for row in hits if not row['resource'].get('episode_review_required')]
    if selection:
        allowed=finder._strict_episode_preview([{**row['resource'],'release':row['release']} for row in hits],selection)
        hits=[{'resource':{k:v for k,v in row.items() if k!='release'},'release':row['release']} for row in allowed]
    if group:hits=[row for row in hits if str(row['resource'].get('subgroupId'))==str(group)]
    if query:hits=[row for row in hits if query.casefold() in row['resource'].get('title','').casefold()]
    offset=(page-1)*finder.PAGE_SIZE;selected=hits[offset:offset+finder.PAGE_SIZE]
    if not selected:return None
    return {'items':[{**row['resource'],'release':row['release'],'quality_score':releases.quality_score(row['release'])} for row in selected],
            'page':page,'more':len(hits)>offset+finder.PAGE_SIZE,
            'status':{},'source':'garden' if str(bid).startswith('garden:') else 'mikan',
            'groups':[] if str(bid).startswith('garden:') else groups(rows),'preview_cached':True,
            'preview_verified_at':int(stamp),'preview_stale':finder.preview_cache.clock()-stamp>=RETENTION,
            'preview_rss':True,'preview_incomplete':True,'preview_outcome':'ready'}
