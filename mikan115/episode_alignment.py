"""Numbering evidence for an already confirmed work and season."""
import datetime
import posixpath
import re

from . import releases


EXTRAS=re.compile(r'(?i)\b(?:OVA|OAD|SP|SPECIAL|MOVIE)\b|特别篇|特別篇|剧场版|劇場版')


def _declared_offset(work,source,season):
    """Read only an explicit offset attached to the already linked work.

    This is intentionally not inferred from a title.  Catalog adapters may
    provide ``episode_offsets`` as ``{"1": 12}`` (or ``season_offsets``) when
    they have verified a split/continuous numbering relationship.
    """
    if source is None:return None
    for key in ('episode_offsets','season_offsets'):
        mapping=work.get(key)
        if not isinstance(mapping,dict):continue
        value=mapping.get(str(source),mapping.get(source))
        if isinstance(value,int) and not isinstance(value,bool) and -1000<=value<=1000:
            return value
    return None


def _continuous_offset(catalog,ident,season,numbers,dated,published_at):
    if season<2 or not dated or not published_at or not hasattr(catalog,'public_tmdb_data'):return None
    seasons={row.get('season_number'):row.get('episode_count')
             for row in catalog.public_tmdb_data('tv',ident).get('seasons',[])}
    counts=[seasons.get(number) for number in range(1,season+1)]
    if any(type(count) is not int or count<=0 for count in counts):return None
    if any(number<=counts[-1] for number in numbers):return None
    offset=-sum(counts[:-1]); mapped=[number+offset for number in numbers]
    if any(not 1<=number<=counts[-1] or number not in dated for number in mapped):return None
    try:
        release_date=datetime.datetime.fromtimestamp(published_at,datetime.timezone.utc).date()
        air_date=datetime.date.fromisoformat(dated[max(mapped)])
    except (TypeError,ValueError,OverflowError,OSError):return None
    return offset if 0<=(release_date-air_date).days<=2 else None


def history(store,scope_key,group_id,source_season,target_season):
    if not scope_key or not group_id:
        return {},0
    rows=store.all("""SELECT o.old_path,o.new_path FROM rename_operations o
        JOIN transfer_naming n ON n.transfer_id=o.transfer_id
        WHERE o.status='DONE' AND json_extract(n.metadata,'$.scope_key')=?
        AND json_extract(n.metadata,'$.release.group_id')=?
        ORDER BY o.updated_at DESC LIMIT 80""",(scope_key,group_id))
    result={};anchors=0
    for row in rows:
        old=releases.parse(posixpath.basename(row['old_path']))
        new=releases.parse(posixpath.basename(row['new_path']))
        if old['season']!=source_season or new['season']!=target_season or not old['episodes'] or len(old['episodes'])!=len(new['episodes']):
            continue
        anchors+=1
        for source,target in zip(old['episodes'],new['episodes']):
            if 0<source<=9999 and 0<target<=9999:
                result.setdefault(source,set()).add(target)
    return result,anchors


def evaluate(store,catalog,work,item,rule):
    scope=catalog.tmdb_scope(work)
    release=item['release']
    if not scope or scope[0]!='tv':
        return {}
    if not release.get('episodes'):
        return {'state':'review','reason':'特别篇需要独立核对季集'} if EXTRAS.search(item.get('title','')) else {}
    season=scope[2]
    source=release['season']
    numbers=release['episodes']
    if rule.get('episode_offset') and source is None:
        return {}  # An explicit rule takes precedence.
    key=f'tmdb:tv:{scope[1]}:s{season}'
    episodes=work.get('episodes') or []
    if scope[3] is not None:
        cached=store.cache_get(f'cloud-naming-season:{scope[1]}:{season}',stale=True)
        if cached and str(cached.get('tmdb_id'))==scope[1] and cached.get('defaultSeason')==season:
            episodes=cached.get('episodes',[])
    dated={episode['episode_number']:episode.get('air_date') for episode in episodes
           if episode.get('season_number')==season and type(episode.get('episode_number')) is int}
    if season==0 or EXTRAS.search(item.get('title','')):
        if season==0 and all(number in dated for number in numbers) and (source==0 or (scope[3] and numbers==[scope[3]])):
            return {'state':'confirmed','source_season':source,'season':0,'offset':0,'evidence':'special_catalog'}
        return {'state':'review','reason':'特别篇需要独立核对季集'}
    evidence,anchors=history(store,key,release.get('group_id'),source,season)
    offsets={target-original for original,targets in evidence.items() for target in targets}
    if len(offsets)>1:
        return {'state':'review','reason':'该字幕组的历史集号存在冲突'}
    if anchors>=2 and len(evidence)>=2 and len(offsets)==1:
        offset=next(iter(offsets))
        normalized=[number+offset for number in numbers]
        if (source!=season and source is not None or offset) and all(n in dated for n in normalized):
            if offset and all(n in dated for n in numbers) and not all(n in evidence for n in numbers):
                return {'state':'review','reason':'原集号和偏移后集号都能匹配','season':season,'offset':offset}
            return {'state':'confirmed','source_season':source,'season':season,'offset':offset,'evidence':'history'}
    # An exact catalog mapping is stronger than a title heuristic and also
    # handles split seasons with three-or-more episode collections.  It is
    # accepted only for this linked TMDB scope and only when every episode is
    # present in the verified season catalog.
    declared_offset=_declared_offset(work,source,season)
    if declared_offset is not None:
        normalized=[number+declared_offset for number in numbers]
        if all(number in dated for number in normalized):
            return {'state':'confirmed','source_season':source,'season':season,
                    'offset':declared_offset,'evidence':'catalog_offset'}
        return {'state':'review','reason':'目录偏移映射与集数不完整','season':season,
                'offset':declared_offset}
    if source not in (None,season):
        return {'state':'review','reason':'资源季号与已关联的 TMDB 季号不一致','season':season}
    if source is None and scope[3] is None:
        continuous=_continuous_offset(catalog,scope[1],season,numbers,dated,item.get('published_at'))
        if continuous is not None:
            if offsets and offsets!={continuous}:
                return {'state':'review','reason':'连续编号与该字幕组历史记录冲突'}
            return {'state':'confirmed','source_season':source,'season':season,'offset':continuous,'evidence':'continuous_catalog'}
    anchor=scope[3]
    if source is None and anchor and anchor>1 and item.get('published_at') and dated:
        try:
            published=datetime.datetime.fromtimestamp(item['published_at'],datetime.timezone.utc).date()
            candidate=numbers[0]+anchor-1
            air=datetime.date.fromisoformat(dated[candidate])
            old=datetime.date.fromisoformat(dated[numbers[0]]) if numbers[0] in dated and dated[numbers[0]] else None
            if 0<=(published-air).days<=2 and (old is None or (published-old).days>2):
                return {'state':'review','reason':'分割季度可能使用从第 1 集开始的编号','season':season,'offset':anchor-1}
        except (KeyError,TypeError,ValueError,OverflowError,OSError):
            pass
    declared=work.get('series_status') or work.get('status')
    if dated and declared in {'Ended','Canceled'} and any(n not in dated for n in numbers):
        return {'state':'review','reason':'资源集号超出已确认的完结季度','season':season}
    return {}


def for_file(parsed,release,rule):
    alignment=release.get('alignment') or {}
    if alignment.get('state')!='confirmed' or not parsed.get('episodes'):
        return releases.normalized_episodes(parsed,rule),parsed.get('season')
    season=alignment['season']
    if parsed.get('season')==season and set(parsed['episodes'])<=set(releases.normalized_episodes(release,rule)):
        return parsed['episodes'],season
    if parsed.get('season') in (None,alignment['source_season']):
        return [episode+alignment['offset'] for episode in parsed['episodes']],season
    return parsed['episodes'],parsed['season']
