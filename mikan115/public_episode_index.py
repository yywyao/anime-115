"""Bounded, versioned public episode crosswalk; never writes manual mappings."""
import json
import re
import sqlite3
import time

MAX_EPISODES=350_000
MAX_TARGETS=100


def release_metadata(manifest):
    if not isinstance(manifest,dict) or type(manifest.get('schemaVersion')) is not int or manifest['schemaVersion']!=1:
        raise ValueError('Invalid public release schema')
    commit=manifest.get('sourceCommit')
    checksum=((manifest.get('files') or {}).get('episodes.json') or {}).get('sha256')
    if not isinstance(commit,str) or not re.fullmatch('[a-f0-9]{40}',commit):
        raise ValueError('Invalid public release version')
    if not isinstance(checksum,str) or not re.fullmatch('[a-f0-9]{64}',checksum):
        raise ValueError('Invalid public episode checksum')
    if type(manifest.get('onlineVerified')) is not bool or manifest.get('sourceDirty') is not False:
        raise ValueError('Invalid public release verification state')
    count=(manifest.get('counts') or {}).get('episodes')
    if type(count) is not int or not 0<count<=MAX_EPISODES:
        raise ValueError('Invalid public episode count')
    return {'source_commit':commit,'episodes_sha256':checksum,
            'online_verified':manifest['onlineVerified'],'generated_at':str(manifest.get('generatedAt') or '')[:100],
            'count':count}


def _id(value):
    return type(value) is int and 0<value<=9_007_199_254_740_991


def _rows(episodes, metadata):
    if (not isinstance(episodes,dict) or type(episodes.get('schemaVersion')) is not int
            or episodes['schemaVersion']!=1 or not isinstance(episodes.get('episodes'),list)):
        raise ValueError('Invalid public episode schema')
    rows=episodes['episodes']
    if len(rows)!=metadata['count']:raise ValueError('Public episode count mismatch')
    seen=set();owners={}
    for row in rows:
        if not isinstance(row,dict) or not _id(row.get('bangumiId')) or not _id(row.get('bangumiEpisodeId')):
            raise ValueError('Invalid public episode identity')
        bid,epid=str(row['bangumiId']),str(row['bangumiEpisodeId'])
        if epid in seen:raise ValueError('Duplicate public episode identity')
        seen.add(epid)
        targets=row.get('targets')
        if not isinstance(targets,list) or len(targets)>MAX_TARGETS:
            raise ValueError('Invalid public episode targets')
        unique=set()
        for target in targets:
            if not isinstance(target,dict) or not _id(target.get('id')):
                raise ValueError('Invalid public episode target')
            if target.get('type')=='movie':
                if set(target)!={'type','id'}:raise ValueError('Invalid public movie target')
                key=('movie',target['id'])
            elif target.get('type')=='tv':
                if (set(target)!={'type','id','season','episode'} or type(target['season']) is not int
                        or not 0<=target['season']<=10000 or not _id(target['episode'])):
                    raise ValueError('Invalid public TV episode target')
                key=('tv',target['id'],target['season'],target['episode'])
                if key in owners:raise ValueError('Conflicting public TV episode ownership')
                owners[key]=(bid,epid)
            else:raise ValueError('Invalid public episode target type')
            if key in unique:raise ValueError('Duplicate public episode target')
            unique.add(key)
        yield (metadata['source_commit'],bid,epid,json.dumps(targets,separators=(',',':')))


def install_episode_index(store, episodes, manifest):
    """Install a checksum-verified feed from PublicFeeds, retaining one rollback.

    Validation and INSERTs share one transaction. A malformed late row, failed
    download, or interrupted import leaves the prior active release intact.
    Offline releases retain explicit candidates but cannot confirm one target.
    """
    metadata=release_metadata(manifest)
    commit=metadata['source_commit']
    with store.transaction() as db:
        db.execute('''CREATE TABLE IF NOT EXISTS public_episode_releases(
            source_commit TEXT PRIMARY KEY, episodes_sha256 TEXT NOT NULL, online_verified INTEGER NOT NULL,
            generated_at TEXT NOT NULL, imported_at REAL NOT NULL, episode_count INTEGER NOT NULL)''')
        db.execute('''CREATE TABLE IF NOT EXISTS public_episode_targets(
            source_commit TEXT NOT NULL, bangumi_id TEXT NOT NULL, bangumi_episode_id TEXT NOT NULL,
            targets_json TEXT NOT NULL, PRIMARY KEY(source_commit,bangumi_id,bangumi_episode_id),
            FOREIGN KEY(source_commit) REFERENCES public_episode_releases(source_commit) ON DELETE CASCADE)''')
        db.execute('''CREATE TABLE IF NOT EXISTS public_episode_index_state(
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), active_commit TEXT NOT NULL, previous_commit TEXT)''')
        existing=db.execute('SELECT episodes_sha256,online_verified FROM public_episode_releases WHERE source_commit=?',(commit,)).fetchone()
        if existing and (existing['episodes_sha256']!=metadata['episodes_sha256'] or bool(existing['online_verified'])!=metadata['online_verified']):
            raise ValueError('Public release identity changed')
        state=db.execute('SELECT active_commit,previous_commit FROM public_episode_index_state WHERE singleton=1').fetchone()
        if state and state['active_commit']==commit:
            return {**metadata,'changed':False}
        if not existing:
            db.execute('INSERT INTO public_episode_releases VALUES(?,?,?,?,?,?)',
                       (commit,metadata['episodes_sha256'],int(metadata['online_verified']),metadata['generated_at'],time.time(),metadata['count']))
            db.executemany('INSERT INTO public_episode_targets VALUES(?,?,?,?)',_rows(episodes,metadata))
        previous=state['active_commit'] if state else None
        db.execute('INSERT INTO public_episode_index_state VALUES(1,?,?) ON CONFLICT(singleton) DO UPDATE SET active_commit=excluded.active_commit,previous_commit=excluded.previous_commit',
                   (commit,previous))
        db.execute('DELETE FROM public_episode_releases WHERE source_commit<>? AND source_commit<>?',(commit,previous or commit))
    return {**metadata,'changed':True}


def episode_mappings(store, bangumi_id, episode_ids=None):
    """Read exact episode IDs with provenance; at most 1000 rows per call.

    Only status=verified carries one online-verified target. An ordered list
    with multiple targets is always multiple_targets, never its first element.
    """
    subject=str(bangumi_id or '')
    if not re.fullmatch('[1-9][0-9]{0,15}',subject):return {}
    ids=None if episode_ids is None else list(dict.fromkeys(str(value) for value in episode_ids))
    if ids is not None and (not ids or len(ids)>1000 or any(not re.fullmatch('[1-9][0-9]{0,15}',value) for value in ids)):
        return {}
    try:
        release=store.one('''SELECT r.* FROM public_episode_releases r JOIN public_episode_index_state s
            ON s.active_commit=r.source_commit WHERE s.singleton=1''')
        if not release:return {}
        rows=store.all('SELECT bangumi_id,bangumi_episode_id,targets_json FROM public_episode_targets WHERE source_commit=? AND bangumi_id=?'
                       +(' AND bangumi_episode_id IN ('+','.join('?' for _ in ids)+')' if ids is not None else '')
                       +' ORDER BY CAST(bangumi_episode_id AS INTEGER) LIMIT 1000',
                       (release['source_commit'],subject,*(ids or [])))
    except sqlite3.OperationalError as error:
        if 'no such table' in str(error):return {}
        raise
    verified=bool(release['online_verified'])
    values=[]
    for row in rows:
        targets=json.loads(row['targets_json'])
        status='excluded' if not targets else 'multiple_targets' if len(targets)>1 else 'verified' if verified else 'unverified'
        values.append({'bangumi_id':row['bangumi_id'],'bangumi_episode_id':row['bangumi_episode_id'],
                       'targets':targets,'status':status,'verified':verified})
    return {'source':'open-ani/bangumi-tmdb','source_commit':release['source_commit'],
            'episodes_sha256':release['episodes_sha256'],'online_verified':verified,
            'generated_at':release['generated_at'],'episodes':values}


def rollback_episode_index(store):
    """Explicitly swap the active and previous complete public releases."""
    with store.transaction() as db:
        row=db.execute('SELECT active_commit,previous_commit FROM public_episode_index_state WHERE singleton=1').fetchone()
        if not row or not row['previous_commit']:return False
        db.execute('UPDATE public_episode_index_state SET active_commit=?,previous_commit=? WHERE singleton=1',
                   (row['previous_commit'],row['active_commit']))
    return True
