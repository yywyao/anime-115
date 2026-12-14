"""Schedule and inventory projection for a user's existing following rules."""
from datetime import datetime, timedelta, timezone
import json
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import releases
from .errors import AppError

PUBLICATION_TIME = """CASE WHEN json_valid(payload)
    THEN CASE WHEN json_type(payload,'$.published_at') IN ('integer','real')
        THEN json_extract(payload,'$.published_at') END END"""


def get_timezone(value):
    if value=='UTC':
        return timezone.utc
    match=re.fullmatch(r'UTC([+-])(0[0-9]|1[0-4]):(00|15|30|45)',value)
    if match and not (match[2]=='14' and match[3]!='00'):
        minutes=int(match[2])*60+int(match[3])
        return timezone(timedelta(minutes=minutes if match[1]=='+' else -minutes))
    if not re.fullmatch(r'[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+){1,3}',value):
        raise AppError('INVALID_TIMEZONE','时区格式无效')
    try:
        return ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError):
        raise AppError('INVALID_TIMEZONE','此时区不可用，可使用 UTC 偏移') from None


def schedule(work,zone):
    # Catalog day values are Sunday=0. Convert only when an explicit timestamp
    # with a timezone exists. Date-only local broadcaster data stays date-only.
    raw=work.get('air_datetime')
    if isinstance(raw,str):
        try:
            instant=datetime.fromisoformat(raw.replace('Z','+00:00'))
            if instant.tzinfo is not None:
                local=instant.astimezone(zone)
                return (local.weekday()+1)%7,local.isoformat()
        except (ValueError,OverflowError):
            pass
    day=work.get('air_weekday',work.get('weekday'))
    return (int(day) if str(day) in '0 1 2 3 4 5 6'.split() else None),None


class FollowCalendar:
    PAGE_SIZE=12

    def __init__(self,store,inventory):
        self.store,self.inventory=store,inventory

    def set_timezone(self,user,value):
        if not isinstance(value,str) or len(value)>80:
            raise AppError('INVALID_TIMEZONE','时区格式无效')
        get_timezone(value)
        self.store.set_setting('calendar_timezone:'+str(user['id']),value)
        return {'timezone':value}

    def list(self,user,page='1',*,home=False):
        if not re.fullmatch(r'[1-9][0-9]{0,3}',str(page)):
            raise AppError('INVALID_PAGE','页码无效')
        page=int(page)
        zone_name=self.store.setting('calendar_timezone:'+str(user['id']),'UTC+08:00')
        zone=get_timezone(zone_name)
        clauses="FROM subscriptions WHERE user_id=? AND removed=0 AND work_id!='' AND source_kind!='automatic'"
        page_size=self.PAGE_SIZE
        ordering='title,id'
        args=(user['id'],)
        if home:
            page_size=24
            clauses+=" AND lifecycle!='archived'"
            local_now=datetime.now(zone)
            midnight=local_now.replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
            ordering=f"""(SELECT MAX({PUBLICATION_TIME}) FROM subscription_releases
                WHERE subscription_id=subscriptions.id AND status NOT IN ('FILTERED','ERROR')
                AND ({PUBLICATION_TIME}) BETWEEN ? AND ?) DESC, title,id"""
            args+=(midnight,local_now.timestamp())
        count=self.store.one('SELECT count(*) n '+clauses,(user['id'],))['n']
        rows=self.store.all('SELECT * '+clauses+' ORDER BY '+ordering+' LIMIT ? OFFSET ?',
                            (*args,page_size,(page-1)*page_size))
        snapshots={}
        return {'timezone':zone_name,'page':page,'pages':max(1,(count+page_size-1)//page_size),
                'items':[self.item(user,row,zone,snapshots,publication=home) for row in rows]}

    def item(self,user,row,zone,snapshots,*,publication=False):
        ident=row['work_id']
        if ident not in snapshots:
            try:snapshots[ident]=self.inventory.snapshot(user,ident,cached_only=True)
            except AppError:snapshots[ident]=({}, {})
        context,stock=snapshots[ident]
        work=context.get('work',{})
        day,instant=schedule(work,zone)
        rules=releases.rules(json.loads(row['rules_json']))
        destination=releases.storage_target(rules)
        latest=None
        order=f'({PUBLICATION_TIME}) DESC, first_seen DESC' if publication else 'first_seen DESC'
        entries=self.store.all("""SELECT payload FROM subscription_releases WHERE subscription_id=?
            AND status NOT IN ('FILTERED','ERROR') ORDER BY """+order+" LIMIT 64",(row['id'],))
        for entry in entries:
            record=json.loads(entry['payload']);release=record.get('release') or {}
            eps=releases.normalized_episodes(release,rules) if release.get('episode') is not None or release.get('episodes') else []
            if eps:
                candidate={'episode':max(eps),'published_at':record.get('published_at')}
                if publication:
                    if isinstance(candidate['published_at'],(int,float)) and 0<candidate['published_at']<=datetime.now(timezone.utc).timestamp():
                        latest=candidate
                        break
                elif latest is None or candidate['episode']>latest['episode']:
                    latest=candidate
        if latest and isinstance(latest['published_at'],(int,float)):
            try:latest['published_at']=datetime.fromtimestamp(latest['published_at'],zone).isoformat()
            except (ValueError,OverflowError,OSError):latest['published_at']=None
        else:
            if latest:latest['published_at']=None
        cloud_known=bool(stock.get('cloud_verified'))
        verified=bool(stock) and (destination=='vps' or cloud_known)
        known=verified or (destination=='cloud' and stock.get('cloud_last_verified') is not None)
        owned=self.inventory.owned(stock,destination) if known else set()
        missing=sorted(set(stock.get('aired_episodes',[]))-owned) if verified and stock.get('aired_episodes') else None
        pending=stock.get('pending',{})
        lifecycle=row.get('lifecycle')
        if lifecycle in {'archived','completed','review'}:state=lifecycle
        elif not row['enabled']:state='paused'
        elif row['last_error']:state='error'
        elif stock.get('pending_tasks'):state='organizing'
        elif pending.get('cloud'):state='transferring'
        elif destination=='vps' and pending.get('vps'):state='downloading'
        elif destination=='strm' and pending.get('strm'):state='linking'
        elif owned and missing==[]:state='ready'
        else:state='waiting'
        return {'id':row['id'],'work':{'id':ident,'title':work.get('homeTitle') or row['title'],'mikan_id':context.get('mikan_id')},
                'weekday':day,'air_time':instant,'latest':latest,'state':state,'owned':sorted(owned) if known else None,'verified':verified,
                'enabled':bool(row['enabled']),'missing':missing,'destination':destination}
