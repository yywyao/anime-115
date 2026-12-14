import * as React from 'react';
import {episodeRanges} from './collection-plan.js';
import {FollowModal} from './follow-dialog.jsx';
export {FollowModal};
import {api,post,usePolling} from './api.js';
import {Modal,Notice,displayTitle} from './ui.jsx';
import {subtitleVersions as versions,resolutions,codecs,subtitleModes,sourceProfiles} from './release-selection.js';
import {FollowCalendar} from './follow-calendar.jsx';
import {RulesPreferences} from './rules-preferences.jsx';
import {Card} from '@/components/ui/card';
import {Button} from '@/components/ui/button';
import {Badge} from '@/components/ui/badge';
import {Tabs,TabsContent,TabsList,TabsTrigger} from '@/components/ui/tabs';
import {useCatalogueCards} from '../browse-data';
import {MediaPoster} from '../discover/discover-page-header';
const R=()=>React;
export const initialRules={group_ids:[],versions:[],resolutions:[],include:[],exclude:[],dedupe:'episode',wait_minutes:0,allow_batches:false,min_episode:null,max_episode:null,rename:true,season:null,episode_offset:0,episode_title:false,download_to_vps:false,quality_min_score:0,quality_target:{},quality_weights:{}};
const follows={list:null,listeners:new Set()};
export function refreshFollows(list){follows.list=list;for(const notify of follows.listeners)notify(list);}
export function useFollowing(sessionKey='default'){const {useState,useEffect}=R(),[list,setList]=useState([]);useEffect(()=>{const controller=new AbortController();let active=true;setList([]);const listener=value=>{if(active)setList(value||[])};follows.listeners.add(listener);api('/subscriptions',{signal:controller.signal}).then(x=>{if(active)refreshFollows(x.subscriptions||[])}).catch(error=>{if(active&&error.name!=='AbortError')refreshFollows([])});return()=>{active=false;controller.abort();follows.listeners.delete(listener)}},[sessionKey]);return list;}
export function AggregateManager(){
 const {useState,useEffect}=R(),[feeds,setFeeds]=useState([]),[url,setUrl]=useState(''),[title,setTitle]=useState(''),[busy,setBusy]=useState(false),[error,setError]=useState(''),[candidates,setCandidates]=useState({}),[selected,setSelected]=useState({});
 async function load(){try{setFeeds((await api('/subscriptions/aggregate')).feeds||[]);setError('');}catch(e){setError(e.message);}}
 useEffect(()=>{load();},[]);
 async function save(e){e.preventDefault();setBusy(true);setError('');try{await post('/subscriptions/aggregate',{rss_url:url,title:title||'聚合 RSS'});setUrl('');setTitle('');await load();}catch(e){setError(e.message);}finally{setBusy(false);}}
 async function update(id,body){setBusy(true);setError('');try{await post('/subscriptions/aggregate/'+id,body);await load();}catch(e){setError(e.message);}finally{setBusy(false);}}
 async function preview(id){setBusy(true);setError('');try{const result=await post('/subscriptions/aggregate/'+id+'/preview',{});setCandidates(v=>({...v,[id]:result.candidates||[]}));setSelected(v=>({...v,[id]:(result.candidates||[]).filter(x=>x.status==='pending').map(x=>x.item_key)}));}catch(e){setError(e.message);}finally{setBusy(false);}}
 async function confirm(id){setBusy(true);setError('');try{await post('/subscriptions/aggregate/'+id+'/confirm',{item_keys:selected[id]||[]});await preview(id);await load();}catch(e){setError(e.message);}finally{setBusy(false);}}
 return <Card className="space-y-4 p-4"><div className="flex items-center justify-between gap-2"><h3 className="text-base font-semibold">聚合 RSS</h3></div>{error&&<Notice error={error}/>}<form className="grid gap-3 md:grid-cols-[minmax(0,1fr)_minmax(0,16rem)_auto] md:items-end" onSubmit={save}><label className="text-sm">RSS 地址<input className="form-input mt-1 w-full" type="url" value={url} onChange={e=>setUrl(e.target.value)} placeholder="蜜柑个人 RSS" required/></label><label className="text-sm">名称<input className="form-input mt-1 w-full" value={title} onChange={e=>setTitle(e.target.value)} placeholder="可选"/></label><Button type="submit" size="sm" intent="gray-outline" loading={busy}>添加</Button></form>{feeds.map(feed=><div className="space-y-3 rounded-lg border border-[--border] p-3" key={feed.id}><div className="flex flex-wrap items-center justify-between gap-2"><strong>{feed.title}</strong><Badge size="sm" intent={feed.enabled?'success':'gray'}>{feed.enabled?'运行中':'已暂停'}</Badge></div><label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={feed.auto_confirm} disabled={busy} onChange={e=>update(feed.id,{auto_confirm:e.target.checked})}/>自动确认作品</label>{feed.last_error&&<Notice error={feed.last_error}/>}<div className="flex flex-wrap gap-2"><Button size="sm" intent="gray-outline" loading={busy} onClick={()=>update(feed.id,{enabled:!feed.enabled})}>{feed.enabled?'暂停':'启用'}</Button><Button size="sm" intent="gray-outline" disabled={busy||!feed.enabled} loading={busy} onClick={()=>preview(feed.id)}>预览</Button>{(candidates[feed.id]||[]).some(x=>x.status==='pending')&&<Button size="sm" intent="primary" disabled={busy||!(selected[feed.id]||[]).length} loading={busy} onClick={()=>confirm(feed.id)}>确认选中</Button>}</div>{(candidates[feed.id]||[]).map(item=><label className="flex items-start gap-2 border-t border-[--border] pt-2 text-sm" key={item.item_key}><input type="checkbox" disabled={item.status!=='pending'} checked={(selected[feed.id]||[]).includes(item.item_key)} onChange={e=>setSelected(v=>({...v,[feed.id]:e.target.checked?[...(v[feed.id]||[]),item.item_key]:(v[feed.id]||[]).filter(x=>x!==item.item_key)}))}/><span>{item.title||item.scope_key||'待确认作品'}{item.reason&&<small className="block text-xs text-[--muted]">{item.reason}</small>}</span></label>)}</div>)}</Card>;
}
export function ReleaseInfo({release}){if(!release)return null;const covered=release.batch&&Array.isArray(release.episodes)&&release.episodes.length?episodeRanges(release.episodes):'';return <span className="m115-release-tags">{release.episode_review_reason&&<span>{release.episode_review_reason}</span>}{release.group&&<span>{release.group}</span>}<span>{release.version_label||versions[release.version]||'未标注'}</span>{release.resolution&&release.resolution!=='unknown'&&<span>{release.resolution}</span>}{release.codec&&release.codec!=='unknown'&&<span>{codecs[release.codec]||release.codec}</span>}{release.profile&&release.profile!=='unknown'&&<span>{sourceProfiles[release.profile]||release.profile}</span>}{release.subtitle_mode&&release.subtitle_mode!=='unknown'&&<span>{subtitleModes[release.subtitle_mode]||release.subtitle_mode}</span>}{release.batch&&<span>{covered?`合集 · 第 ${covered} 集`:'合集'}</span>}</span>;}
function ApplyGlobalRules({onSaved}){
 const {useState}=R(),[plan,setPlan]=useState(null),[busy,setBusy]=useState(false),[error,setError]=useState('');
 async function run(apply){setBusy(true);setError('');try{
  const next=await post('/settings/following/apply',apply?{digest:plan.digest}:{});
  if(apply){setPlan(null);onSaved?.();}else setPlan(next);
 }catch(e){setError(e.message);}finally{setBusy(false);}}
 return <><button type="button" className="secondary-button" disabled={busy} onClick={()=>run(false)}>预览批量应用</button>
  {error&&!plan&&<Notice error={error}/>}
  {plan&&<Modal title="应用全局规则" close={()=>setPlan(null)} footer={<button className="primary-button" disabled={busy||!plan.items.length} onClick={()=>run(true)}>确认应用</button>}>
   {error&&<Notice error={error}/>}
   {plan.items.length?<ul>{plan.items.map(item=><li key={item.id}>{item.title} · {Object.keys(item.changes).length} 项</li>)}</ul>:<p>没有需要更新的规则</p>}
  </Modal>}
 </>;
}
function Choices({label,values,options,onChange}){return <fieldset className="m115-choices"><legend>{label}</legend><button type="button" className={!values.length?'selected':''} onClick={()=>onChange([])}>不限</button>{Object.entries(options).map(([key,name])=><label key={key}><input type="checkbox" checked={values.includes(key)} onChange={e=>onChange(e.target.checked?[...values,key]:values.filter(v=>v!==key))}/>{name}</label>)}</fieldset>;}
export function RulesEditor({value,onChange,groups,allGroups,fixedGroupId,automation=false,profile=false}){
 const {useState}=R(),[query,setQuery]=useState(''),[other,setOther]=useState(false),set=(key,v)=>onChange({...value,[key]:v});
 const combined=[...new Map([...(groups||[]),...(other?allGroups:[])].map(g=>[String(g.id),g])).values()],shown=combined.filter(g=>g.name.toLowerCase().includes(query.toLowerCase()));
 function move(index,step){const next=[...value.group_ids],target=index+step;if(target<0||target>=next.length)return;[next[index],next[target]]=[next[target],next[index]];set('group_ids',next);}
 const number=(key,e)=>set(key,e.target.value===''?null:Number(e.target.value));
 return <div className="m115-rules">
  {fixedGroupId?<fieldset className="m115-group-picker"><legend>字幕组</legend><span>{combined.find(group=>String(group.id)===String(fixedGroupId))?.name||'字幕组 '+fixedGroupId}</span></fieldset>:<fieldset className="m115-group-picker"><legend>字幕组</legend><div className="m115-actions"><button type="button" className={'secondary-button '+(!value.group_ids.length?'selected':'')} onClick={()=>set('group_ids',[])}>全部字幕组</button><label className="m115-checkbox"><input type="checkbox" checked={other} onChange={e=>setOther(e.target.checked)}/>其他作品字幕组</label></div>
   {value.group_ids.length>0&&<ol className="m115-group-order" aria-label="字幕组优先级">{value.group_ids.map((id,index)=><li key={id}><span>{combined.find(g=>String(g.id)===id)?.name||'字幕组 '+id}</span><button type="button" aria-label={'上移字幕组 '+id} disabled={!index} onClick={()=>move(index,-1)}>↑</button><button type="button" aria-label={'下移字幕组 '+id} disabled={index===value.group_ids.length-1} onClick={()=>move(index,1)}>↓</button><button type="button" aria-label={'移除字幕组 '+id} onClick={()=>set('group_ids',value.group_ids.filter(v=>v!==id))}>×</button></li>)}</ol>}
   <input type="search" aria-label="筛选字幕组" placeholder="搜索字幕组" value={query} onChange={e=>setQuery(e.target.value)}/><div className="m115-group-options">{shown.map(g=><label key={g.id}><input type="checkbox" checked={value.group_ids.includes(String(g.id))} onChange={e=>set('group_ids',e.target.checked?[...value.group_ids,String(g.id)]:value.group_ids.filter(v=>v!==String(g.id)))}/><span>{g.name}<small>{(g.versions||[]).map(v=>versions[v]).filter(Boolean).join(' · ')}{g.works?' · '+g.works+' 部作品':''}</small></span></label>)}{!shown.length&&<span className="muted">暂无字幕组</span>}</div>
  </fieldset>}
  <Choices label="字幕版本" values={value.versions} options={versions} onChange={v=>set('versions',v)}/>
  <Choices label="分辨率" values={value.resolutions} options={resolutions} onChange={v=>set('resolutions',v)}/>
  <details><summary>资源偏好</summary><RulesPreferences value={value} onChange={onChange} groups={groups} allGroups={allGroups}/></details>
  <div className="m115-rule-grid"><label>去重<select value={value.dedupe} onChange={e=>set('dedupe',e.target.value)}><option value="episode">每集保留一份</option><option value="episode_version">每集每种字幕保留一份</option><option value="hash">仅相同资源去重</option></select></label>{automation?<label>等待优选（分钟）<input type="number" min="0" max="1440" value={value.wait_minutes} onChange={e=>set('wait_minutes',Number(e.target.value))}/></label>:<label>等待优选<select value={value.wait_minutes} onChange={e=>set('wait_minutes',Number(e.target.value))}>{[0,5,10,15,30,60].map(v=><option key={v} value={v}>{v===0?'立即':v+' 分钟'}</option>)}</select></label>}</div>
  <details><summary>更多规则</summary>
   <div className="m115-rule-grid">
    <label>必含词<textarea value={value.include.join('\n')} placeholder="每行一个" onChange={e=>set('include',e.target.value.split('\n'))}/></label>
    <label>排除词<textarea value={value.exclude.join('\n')} placeholder="每行一个" onChange={e=>set('exclude',e.target.value.split('\n'))}/></label>
    {!profile&&<><label>起始集数<input type="number" min="0" max="9999" value={value.min_episode??''} onChange={e=>number('min_episode',e)}/></label>
    <label>结束集数<input type="number" min="0" max="9999" value={value.max_episode??''} onChange={e=>number('max_episode',e)}/></label>
    {!automation&&<label>季号<input type="number" min="0" max="99" value={value.season??''} placeholder="按来源" onChange={e=>number('season',e)}/></label>}
    <label title="仅用于未标注季号的总集数，例如 22 改为 9 时填写 -13">集号偏移<input type="number" min="-1000" max="1000" value={value.episode_offset} onChange={e=>set('episode_offset',Number(e.target.value))}/></label></>}
   </div>
   <label className="m115-checkbox"><input type="checkbox" checked={value.allow_batches} onChange={e=>set('allow_batches',e.target.checked)}/>接收合集</label>
   {!profile&&<><label className="m115-checkbox"><input type="checkbox" checked={value.rename} onChange={e=>set('rename',e.target.checked)}/>转存完成后改名</label>
    {value.rename&&<label className="m115-checkbox"><input type="checkbox" checked={value.episode_title} onChange={e=>set('episode_title',e.target.checked)}/>文件名加入 TMDB 单集标题</label>}
    {!automation&&<label>入库位置<select value={value.storage_target||(value.download_to_vps?'vps':'cloud')} onChange={e=>onChange({...value,storage_target:e.target.value,download_to_vps:e.target.value==='vps'})}><option value="cloud">115 网盘</option><option value="vps">VPS 文件</option><option value="strm">STRM</option></select></label>}</>}
  </details>
 </div>;
}
function subscriptionWorkId(subscription){
 return subscription?.work_id||subscription?.work?.id||subscription?.tmdb_id||subscription?.bangumi_id||'';
}

function subscriptionState(subscription, settings){
 if(subscription?.lifecycle==='archived')return ['已归档','gray'];
 if(subscription?.lifecycle==='completed')return ['已完结','success'];
 if(subscription?.lifecycle==='review')return ['待复核','warning'];
 if(!subscription?.enabled)return ['已暂停','gray'];
 if(settings?.paused)return ['全部暂停','warning'];
 if(!settings?.connection_ready)return ['待连接','warning'];
 return ['追新中','info'];
}

function SubscriptionCard({subscription,settings,scope,calendar,work,busy,action,onEdit,onRemove}){
 const [state,intent]=subscriptionState(subscription,settings);
 const workId=String(subscriptionWorkId(subscription));
 const inventory=calendar.find(row=>String(row.work?.id||row.work_id||'')===workId);
 const rules=subscription.rules||{};
 const counts=subscription.counts||{};
 return <Card className="overflow-hidden p-0 transition-colors hover:bg-[--subtle]/30">
  <div className="grid gap-4 p-4 sm:grid-cols-[96px_minmax(0,1fr)]">
   <div className="min-w-0">{work?<div className="relative aspect-[6/8] overflow-hidden rounded-[--radius] bg-[--subtle]"><MediaPoster work={work}/></div>:<div className="flex aspect-[6/8] items-center justify-center rounded-[--radius] bg-[--subtle] px-2 text-center text-xs text-[--muted]">{subscription.title||'未命名作品'}</div>}</div>
   <div className="min-w-0 space-y-2">
    <div className="flex flex-wrap items-start justify-between gap-2"><h3 className="min-w-0 break-words text-base font-semibold">{subscription.title||work?.title||'未命名作品'}</h3><Badge size="sm" intent={intent}>{state}</Badge></div>
    {scope==='all'&&<p className="text-xs text-[--muted]">{subscription.username}</p>}
    {inventory&&<p className="text-xs text-[--muted]">{({cloud:'115',vps:'VPS',strm:'STRM'}[inventory.destination]||inventory.destination||'存储')} 已入库 {inventory.owned?.length||0} 集{inventory.missing?.length?` · 缺 ${inventory.missing.length} 集`:''}</p>}
    <p className="text-xs leading-5 text-[--muted]">{(subscription.providers||[]).map(provider=>({mikan:'蜜柑',garden:'Anime Garden',dmhy:'动漫花园',nyaa:'Nyaa',acgrip:'ACG.RIP'}[provider]||provider)).join(' / ')||'RSS'} · {rules.versions?.length?rules.versions.map(v=>versions[v]).join(' / '):'全部字幕'} · {rules.group_ids?.length?(subscription.groups||rules.group_ids.map(id=>({name:'字幕组 '+id}))).map(group=>group.name).join(' / '):'全部字幕组'}{rules.resolutions?.length?' · '+rules.resolutions.join(' / '):''}</p>
    <div className="flex flex-wrap gap-2 text-xs text-[--muted]">{[['TRANSFERRED','已转存'],['WAITING','等待'],['FILTERED','过滤'],['DUPLICATE','去重'],['ERROR','失败']].map(([key,label])=>counts[key]>0&&<span key={key}>{label} {counts[key]}</span>)}{subscription.last_polled&&<time dateTime={new Date(subscription.last_polled*1000).toISOString()}>检查于 {new Date(subscription.last_polled*1000).toLocaleString()}</time>}</div>
    {subscription.last_error&&<Notice error={subscription.last_error}/>}<div className="flex flex-wrap gap-2 pt-1"><Button size="sm" intent="gray-outline" onClick={onEdit}>规则与记录</Button><Button size="sm" intent="gray-outline" disabled={!!busy} onClick={()=>action(subscription.id,{enabled:!subscription.enabled})}>{subscription.enabled?'暂停':state==='已归档'?'恢复':'继续'}</Button>{state!=='已归档'&&<Button size="sm" intent="gray-outline" disabled={!!busy} onClick={()=>action(subscription.id,{lifecycle:'archived'})}>归档</Button>}<Button size="sm" intent="gray-basic" disabled={!!busy||!subscription.enabled||settings?.paused||!settings?.connection_ready} onClick={()=>action(subscription.id,{},true)}>检查更新</Button><Button size="sm" intent="gray-basic" onClick={onRemove}>移除</Button></div>
   </div>
  </div>
 </Card>;
}

export function FollowManager({user,embedded=false}){
 const {useState,useEffect,useRef}=R(),[data,setData]=useState(null),[calendar,setCalendar]=useState([]),[scope,setScope]=useState('mine'),[query,setQuery]=useState(''),[state,setState]=useState('all'),[tab,setTab]=useState('following'),[edit,setEdit]=useState(null),[adding,setAdding]=useState(false),[remove,setRemove]=useState(null),[error,setError]=useState(''),[busy,setBusy]=useState(''),[globalRules,setGlobalRules]=useState(initialRules),[globalGroups,setGlobalGroups]=useState([]),initialized=useRef(false);
 const load=usePolling(async signal=>{try{const result=await api('/subscriptions?scope='+scope,{signal});if(signal.aborted)return;setData(result);if(scope==='mine')refreshFollows(result.subscriptions);try{const calendarResult=await api('/subscriptions/calendar?page=1',{signal});if(!signal.aborted)setCalendar(calendarResult.items||[]);}catch(e){if(e.name==='AbortError')throw e;}if(!initialized.current){setGlobalRules({...initialRules,...(result.settings?.global_rules||{})});initialized.current=true;}setError('');}catch(e){if(!signal.aborted)setError(e.message);}},15000,scope);
 async function action(id,body,check=false){setBusy(id);try{await post('/subscriptions/'+id+(check?'/check':''),body);await load();}catch(e){setError(e.message);}finally{setBusy('');}}
 async function settings(body){setBusy('settings');try{await post('/settings/following',body);await load();}catch(e){setError(e.message);}finally{setBusy('');}}
 useEffect(()=>{if(tab!=='preferences'||!user?.is_admin||globalGroups.length)return;const controller=new AbortController();api('/subtitle-groups',{signal:controller.signal}).then(result=>setGlobalGroups(result.groups||[])).catch(error=>{if(error.name!=='AbortError')setError(error.message);});return()=>controller.abort();},[tab,user?.is_admin,globalGroups.length]);
 const allItems=data?.subscriptions||[];
 const activeItems=allItems.filter(subscription=>subscription.lifecycle!=='archived'&&subscription.lifecycle!=='completed');
 const archivedItems=allItems.filter(subscription=>subscription.lifecycle==='archived'||subscription.lifecycle==='completed');
 const rssItems=allItems.filter(subscription=>(subscription.providers||[]).some(provider=>['mikan','garden','dmhy','nyaa','acgrip'].includes(provider)));
 const sourceItems=tab==='archived'?archivedItems:activeItems;
 const items=sourceItems.filter(subscription=>String(subscription.title||'').toLowerCase().includes(query.toLowerCase())&&(state==='all'||(state==='enabled'?!!subscription.enabled:!subscription.enabled)));
 const workIds=(tab==='rss'?rssItems:items).map(subscriptionWorkId).filter(Boolean).map(String);
 const cardQuery=useCatalogueCards(workIds); const cardMap=new Map((cardQuery.data||[]).map(work=>[String(work.id),work]));
 const content=<><div className="flex flex-wrap items-center justify-between gap-3"><div><h1 className="text-2xl font-semibold">追番</h1></div>{(tab==='following'||tab==='archived')&&<Button intent="primary" onClick={()=>setAdding(true)}>添加追番</Button>}</div>{error&&<Notice error={error}/>} {data&&!data.settings?.connection_ready&&<Notice>请先在设置中连接 115</Notice>}
  <Tabs value={tab} onValueChange={setTab} variant="pill"><TabsList className="flex flex-wrap"><TabsTrigger value="following">正在追番</TabsTrigger><TabsTrigger value="rss">RSS 订阅</TabsTrigger><TabsTrigger value="archived">已归档</TabsTrigger>{user?.is_admin&&<TabsTrigger value="preferences">全局偏好</TabsTrigger>}</TabsList>
   <TabsContent value="following" className="mt-4 space-y-4"><FollowCalendar/><Card className="flex flex-wrap items-center gap-3 p-3"><input className="form-input min-w-48 flex-1" type="search" aria-label="搜索追番" placeholder="搜索追番" value={query} onChange={e=>setQuery(e.target.value)}/><select className="form-select" aria-label="追番状态" value={state} onChange={e=>setState(e.target.value)}><option value="all">全部状态</option><option value="enabled">进行中</option><option value="paused">已暂停</option></select>{user?.is_admin&&<select className="form-select" aria-label="追番范围" value={scope} onChange={e=>setScope(e.target.value)}><option value="mine">我的追番</option><option value="all">全部用户</option></select>}</Card><SubscriptionList items={items} cardMap={cardMap} calendar={calendar} data={data} scope={scope} busy={busy} action={action} onEdit={setEdit} onRemove={setRemove}/></TabsContent>
   <TabsContent value="rss" className="mt-4 space-y-4"><div className="flex flex-wrap items-center justify-between gap-2"><h2 className="text-lg font-semibold">单部 RSS</h2><Button size="sm" intent="primary" onClick={()=>setAdding('rss')}>添加 RSS</Button></div><SubscriptionList items={rssItems} cardMap={cardMap} calendar={calendar} data={data} scope={scope} busy={busy} action={action} onEdit={setEdit} onRemove={setRemove}/><AggregateManager/></TabsContent>
   <TabsContent value="archived" className="mt-4 space-y-4"><Card className="flex flex-wrap items-center gap-3 p-3"><input className="form-input min-w-48 flex-1" type="search" aria-label="搜索已归档追番" placeholder="搜索已归档" value={query} onChange={e=>setQuery(e.target.value)}/></Card><SubscriptionList items={items} cardMap={cardMap} calendar={calendar} data={data} scope={scope} busy={busy} action={action} onEdit={setEdit} onRemove={setRemove}/></TabsContent>
   {user?.is_admin&&<TabsContent value="preferences" className="mt-4 space-y-4"><Card className="space-y-3 p-3"><h2 className="text-base font-semibold">默认规则</h2><RulesEditor value={globalRules} onChange={setGlobalRules} groups={globalGroups} allGroups={globalGroups}/><div className="flex flex-wrap gap-2"><Button size="sm" intent="gray-outline" disabled={!!busy} onClick={()=>settings({global_rules:globalRules})}>保存默认规则</Button><ApplyGlobalRules onSaved={load}/></div></Card></TabsContent>}
  </Tabs>{adding&&<FollowModal rssOnly={adding==='rss'} close={()=>setAdding(false)} onSaved={load}/>} {edit&&<FollowModal subscription={edit} close={()=>setEdit(null)} onSaved={load}/>} {remove&&<Modal title="移除追番" close={()=>setRemove(null)} footer={<Button intent="primary" onClick={async()=>{await action(remove.id,{remove:true});setRemove(null);}}>移除</Button>}><p>停止追番，保留已转存文件。</p></Modal>}
 </>;
 return embedded?<section>{content}</section>:<main className="page-shell m115-page">{content}</main>;
}

function SubscriptionList({items,cardMap,calendar,data,scope,busy,action,onEdit,onRemove}){
 return items.length?<div className="grid gap-3 xl:grid-cols-2">{items.map(subscription=><SubscriptionCard key={subscription.id} subscription={subscription} settings={data?.settings||{}} scope={scope} calendar={calendar} work={cardMap.get(String(subscriptionWorkId(subscription)))} busy={busy} action={action} onEdit={()=>onEdit(subscription)} onRemove={()=>onRemove(subscription)}/>)}</div>:<Card className="p-8 text-center text-sm text-[--muted]">暂无追番</Card>;
}

export function FollowingRuntimeSettings(){
 const {useState,useEffect}=R(),[settings,setSettings]=useState(null),[interval,setIntervalValue]=useState(10),[busy,setBusy]=useState(false),[error,setError]=useState('');
 useEffect(()=>{const controller=new AbortController();api('/subscriptions',{signal:controller.signal}).then(result=>{if(controller.signal.aborted)return;setSettings(result.settings||{});setIntervalValue(Math.max(1,Math.round((result.settings?.interval_seconds||600)/60)));}).catch(e=>{if(e.name!=='AbortError')setError(e.message);});return()=>controller.abort();},[]);
 async function save(body){setBusy(true);setError('');try{const result=await post('/settings/following',body);setSettings(result);if(result.interval_seconds)setIntervalValue(Math.round(result.interval_seconds/60));}catch(e){setError(e.message);}finally{setBusy(false);}}
 return <Card className="space-y-3 p-4"><h2 className="text-base font-semibold">追番运行</h2>{error&&<Notice error={error}/>}<div className="flex flex-wrap items-end gap-3"><label className="text-sm">检查间隔（分钟）<input className="form-input mt-1 w-32" type="number" min="1" max="1440" value={interval} onChange={e=>setIntervalValue(Number(e.target.value))}/></label><Button size="sm" intent="gray-outline" disabled={busy} onClick={()=>save({interval_seconds:Math.round(interval*60)})}>保存</Button>{settings&&<Button size="sm" intent="gray-outline" disabled={busy} onClick={()=>save({paused:!settings.paused})}>{settings.paused?'恢复追番':'暂停追番'}</Button>}</div></Card>;
}
export function RenameButton({task,onUpdate}){
 const {useState}=R(),[open,setOpen]=useState(false),[plan,setPlan]=useState(null),[busy,setBusy]=useState(false),[error,setError]=useState(''),[season,setSeason]=useState(''),[mode,setMode]=useState('default'),[template,setTemplate]=useState('');
 const override=()=>{const value={};if(season!=='')value.season=Number(season);if(mode!=='default')value.naming_template={mode,template};return value;};
 async function preview(){setOpen(true);setBusy(true);setError('');try{setPlan(await post(`/transfers/${task.id}/rename`,{preview:true,rename_rules:override()}));}catch(e){setError(e.message);}finally{setBusy(false);}}
 async function apply(){setBusy(true);setError('');try{await post(`/transfers/${task.id}/rename`,{digest:plan.digest,rename_rules:override()});setOpen(false);onUpdate?.();}catch(e){setError(e.message);}finally{setBusy(false);}}
 return <><button className="secondary-button" onClick={preview}>改名</button>{open&&<Modal title="改名预览" close={()=>setOpen(false)} footer={<button className="primary-button" disabled={busy||!plan?.files.length||!!error||!!plan?.coverage?.missing.length} onClick={apply}>{busy?'处理中…':'确认改名'}</button>}><div className="m115-rule-grid"><label>季号<input type="number" min="0" max="99" placeholder="按追新规则" value={season} onChange={e=>{setSeason(e.target.value);setPlan(null);}}/></label><label>模式<select value={mode} onChange={e=>{setMode(e.target.value);setPlan(null);}}><option value="default">默认</option><option value="standard">标准</option><option value="full">完整信息</option><option value="original">保留原名</option><option value="custom">自定义</option></select></label>{mode==='custom'&&<label>模板<input value={template} placeholder="{series_zh} - {season_number}{episode_range}" onChange={e=>{setTemplate(e.target.value);setPlan(null);}}/></label>}<button className="secondary-button" disabled={busy} onClick={preview}>更新预览</button></div>{error&&<Notice error={error}/>} {busy&&!plan&&<Notice>加载中…</Notice>}{plan?.coverage&&(plan.coverage.expected.length>1||plan.coverage.recognized.length>1)&&<p className="m115-notice">已识别 {plan.coverage.recognized.length} 集{plan.coverage.missing.length>0?'，缺少：'+episodeRanges(plan.coverage.missing):''}</p>}{plan?.files.map(f=><div className="m115-rename-row" key={f.file_id}><span>{f.old_name}</span><strong>→ {f.new_name}</strong></div>)}{plan&&!plan.files.length&&<p>无需改名</p>}{plan?.skipped.map((s,i)=><p className="muted" key={i}>{s.name} · {s.reason}</p>)}</Modal>}</>;
}
