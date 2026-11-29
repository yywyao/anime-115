import {SupportSettings} from './support-settings.jsx';
import {ConnectionSettings} from './connection-settings.jsx';
import {MagnetImportForm} from './magnet-import.jsx';
import {UpdateSettings} from './update-settings.jsx';
import {ResourceModal} from './resources.jsx';
import {ServiceSettings} from './service-settings.jsx';
import {MediaSettings} from './media-settings.jsx';
import {ResourceLimitsSettings} from './resource-limits-settings.jsx';
import {FollowManager,RenameButton} from './tracking.jsx';
import {api,post,errorText,usePolling} from './api.js';
const R=()=>window.Mikan115Runtime.React;
const fonts=document.getElementById('mikan115-fonts');
if(fonts){const show=()=>{fonts.media='all';};if(fonts.sheet)show();else fonts.addEventListener('load',show,{once:true});}
const goTo=path=>{window.location.hash=path;window.scrollTo({top:0,left:0,behavior:'instant'});};
export function Notice({error,children}){return <p role={error?'alert':'status'} className={error?'m115-notice error':'m115-notice'}>{children||error}</p>;}
function SourceNotice(){return null;}
export function displayTitle(work={},scope='default'){return String((scope==='home'&&work.homeTitle)||work.tmdbTitle||work.title||work.name||'未命名作品').trim()||'未命名作品';}
function RatingBadges({work}){const scores=work.ratings||work.rating_sources||{};return <div className="m115-ratings" aria-label="评分">{[['tmdb','TMDB','tmdb-official.svg'],['bangumi','Bangumi','bangumi-official.png'],['mal','MAL','mal-official.svg']].map(([id,name,asset])=>Number(scores[id])>0?<span key={id} className={'m115-rating '+id} aria-label={`${name} 评分 ${Number(scores[id]).toFixed(1)}`}><img src={'/provider-logos/'+asset} alt="" aria-hidden="true"/><b>{Number(scores[id]).toFixed(1)}</b></span>:null)}</div>;}
function AnimeCards({items,go,view='poster',showRatings=true,homeMode=false}){
 const Poster=window.Mikan115Runtime.Poster;
  return <div className={'m115-anime-grid '+(view==='list'?'m115-search-list':'')}>{items.map((work,index)=>{const title=displayTitle(work,homeMode?'home':'default'),poster=homeMode?(work.homePoster||work.homePosterFallback||work.mikan_poster_url||''):(work.poster_url||work.image),fallback=homeMode?(work.homePosterFallback||work.mikan_poster_url||''):(work.mikan_poster_url||'');return <article className="m115-poster-tile" key={work.id||work.canonical_id||work.mikan_id||work.bangumiId}><button className="poster-card product-home-card" aria-label={title} onClick={()=>go('/detail/'+encodeURIComponent(work.id||work.canonical_id||work.mikan_id||work.bangumiId))}><div className="poster-wrap home-poster-wrap">{poster?<Poster src={poster} fallbackSrc={fallback!==poster?fallback:''} alt={title} className="home-cover-media" eager={index<8}/>:<div className="m115-poster-empty">暂无封面</div>}</div><div className="m115-card-caption"><h3 className="home-fallback-title">{title}</h3>{showRatings&&<RatingBadges work={work}/>} {view==='list'&&work.year&&<span className="muted">{work.year}</span>}</div></button></article>})}</div>;
}
const averageScore=work=>{const values=['tmdb','bangumi','mal'].map(k=>Number(work.ratings?.[k]||0)).filter(x=>x>0);return values.length?values.reduce((a,b)=>a+b,0)/values.length:0;};
function Search({go=goTo}){
 const {useState,useEffect}=R(),initial=new URLSearchParams(window.location.search).get('q')||'';
 const [text,setText]=useState(initial),[query,setQuery]=useState(initial),[data,setData]=useState(null),[loading,setLoading]=useState(true),[error,setError]=useState(''),[minimum,setMinimum]=useState(0),[genre,setGenre]=useState(''),[sort,setSort]=useState('score'),[view,setView]=useState('poster'),[retry,setRetry]=useState(0);
 useEffect(()=>{const timer=setTimeout(()=>setQuery(text.trim()),300);return()=>clearTimeout(timer);},[text]);
 useEffect(()=>{setGenre('');},[query]);
 useEffect(()=>{const controller=new AbortController();let timer,polls=0;setError('');setData(null);if(!query){setLoading(false);return()=>controller.abort();}setLoading(true);async function load(){try{const result=await api('/search?q='+encodeURIComponent(query),{signal:controller.signal});setData(result);setLoading(false);if(result.refreshing&&polls++<8)timer=setTimeout(load,1000);}catch(e){if(e.name!=='AbortError'){setError(e.message);setLoading(false);}}}load();return()=>{controller.abort();clearTimeout(timer);};},[query,retry]);
 const results=data?.results||[],genres=[...new Set(results.flatMap(w=>(w.genres||[]).map(g=>typeof g==='string'?g:g.name||'')).filter(Boolean))].sort();
 const filtered=results.filter(w=>averageScore(w)>=minimum&&(!genre||(w.genres||[]).some(g=>(typeof g==='string'?g:g.name)===genre))).sort((a,b)=>sort==='year'?(Number(b.year)||0)-(Number(a.year)||0):averageScore(b)-averageScore(a));
 return <main className="page-shell product-home m115-search-page" aria-label="搜索"><form className="m115-searchbar" onSubmit={e=>{e.preventDefault();setQuery(text.trim());setRetry(x=>x+1);}}><input type="search" aria-label="搜索动漫" placeholder="搜索动漫" value={text} onChange={e=>setText(e.target.value)} autoFocus/><button className="primary-button">搜索</button>{text&&<button className="secondary-button" type="button" onClick={()=>{setText('');setQuery('');}}>清空</button>}</form>{loading&&<p role="status" className="muted">加载中…</p>}{error&&<div className="m115-actions"><Notice error={error}/><button className="secondary-button" onClick={()=>setRetry(x=>x+1)}>重试</button></div>}{query&&data&&<><div className="m115-search-controls"><span>{filtered.length} 部作品</span><select aria-label="评分" value={minimum} onChange={e=>setMinimum(Number(e.target.value))}><option value="0">全部评分</option>{[9,8,7,6,5].map(n=><option key={n} value={n}>{n} 分以上</option>)}</select>{genres.length>0&&<select aria-label="分类" value={genre} onChange={e=>setGenre(e.target.value)}><option value="">全部分类</option>{genres.map(g=><option key={g} value={g}>{g}</option>)}</select>}<select aria-label="排序" value={sort} onChange={e=>setSort(e.target.value)}><option value="score">按评分</option><option value="year">按年份</option></select><div className="m115-view-switch" aria-label="视图"><button aria-pressed={view==='poster'} onClick={()=>setView('poster')}>海报</button><button aria-pressed={view==='list'} onClick={()=>setView('list')}>列表</button></div></div><AnimeCards items={filtered} go={go} view={view}/>{!filtered.length&&!data.refreshing&&<p className="m115-empty" role="status">未找到作品</p>}</>}</main>;
}
function Login({go=goTo}){
 const {useState,useEffect}=R();const [config,setConfig]=useState(null),[username,setUsername]=useState(''),[password,setPassword]=useState(''),[token,setToken]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState(false),[configRetry,setConfigRetry]=useState(0);
 useEffect(()=>{const controller=new AbortController();setError('');api('/auth/config',{signal:controller.signal}).then(setConfig).catch(e=>{if(e.name!=='AbortError')setError(e.message);});return()=>controller.abort();},[configRetry]);
 async function submit(e){e.preventDefault();setError('');setBusy(true);try{if(config?.setup_required)await post('/auth/setup',{username,password,setup_token:token});await post('/auth/login',{username,password});go('/home');window.location.reload();}catch(e){setError(e.message);}finally{setBusy(false);}}
 return <main className="page-shell m115-page"><section className="m115-card m115-login"><h1>{config?.setup_required?'创建管理员':'登录'}</h1><form onSubmit={submit} className="m115-form"><label>用户名<input autoComplete="username" value={username} onChange={e=>setUsername(e.target.value)} minLength="3" maxLength="40" required/></label><label>密码<input type="password" autoComplete={config?.setup_required?'new-password':'current-password'} value={password} onChange={e=>setPassword(e.target.value)} minLength={config?.setup_required?12:1} maxLength="256" placeholder={config?.setup_required?'至少 12 位':''} required/></label>{config?.setup_required&&<label>初始化口令<input type="password" value={token} onChange={e=>setToken(e.target.value)} autoComplete="off" required/></label>}{error&&<Notice error={error}/>}<div className="m115-actions"><button className="primary-button" disabled={busy||!config}>{busy?'处理中…':config?.setup_required?'创建账号':'登录'}</button>{!config&&error&&<button type="button" className="secondary-button" onClick={()=>setConfigRetry(x=>x+1)}>重试</button>}</div></form></section></main>;
}

const scheduleCache=new Map();
function Home({go=goTo}){
 const {useState,useEffect,useRef}=R();const now=new Date(),fallback={year:now.getFullYear(),season:['冬','春','夏','秋'][Math.floor(now.getMonth()/3)]};
  const [config,setConfig]=useState(null),[selection,setSelection]=useState(()=>{try{return JSON.parse(sessionStorage.getItem('mikan115-season'))||fallback;}catch{return fallback;}}),[day,setDay]=useState(null),[data,setData]=useState(null),[loading,setLoading]=useState(true),[error,setError]=useState(''),[reload,setReload]=useState(0);const serial=useRef(0);
 useEffect(()=>{api('/seasons').then(setConfig).catch(e=>setError(e.message));},[]);
 useEffect(()=>{
  const key=selection.year+':'+selection.season,request=++serial.current,controller=new AbortController();let timer,polls=0;
  sessionStorage.setItem('mikan115-season',JSON.stringify(selection));setData(scheduleCache.get(key)||null);setLoading(!scheduleCache.has(key));setError('');
  async function load(){try{const result=await api('/season?'+new URLSearchParams({year:selection.year,season:selection.season}),{signal:controller.signal});if(serial.current!==request)return;scheduleCache.set(key,result);setData(result);setLoading(false);setError('');if(result.refreshing&&polls++<5)timer=setTimeout(load,1500);}catch(e){if(e.name==='AbortError'||serial.current!==request)return;setLoading(false);setError(e.message);}}
  load();return()=>{controller.abort();clearTimeout(timer);};
 },[selection.year,selection.season,reload]);
  const all=data?.bangumis||data?.days?.flatMap(g=>g.items)||[],items=day===null?all:(data?.days?.find(g=>Number(g.day)===day)?.items||[]);
   const unique=[...new Map(items.map(x=>[String(x.id||x.canonical_id||x.mikan_id||x.bangumiId),x])).values()];const Poster=window.Mikan115Runtime.Poster;
    return <main className="page-shell product-home m115-home"><section className="m115-seasonbar" aria-label="季度与更新日"><div className="m115-season-selects"><select aria-label="年份" value={selection.year} onChange={e=>{setSelection(s=>({...s,year:Number(e.target.value)}));setDay(null);}}>{(config?.years||Array.from({length:15},(_,i)=>fallback.year-i)).map(y=><option key={y} value={y}>{y}</option>)}</select><select aria-label="季度" value={selection.season} onChange={e=>{setSelection(s=>({...s,season:e.target.value}));setDay(null);}}>{['冬','春','夏','秋'].map(s=><option value={s} key={s}>{s}季</option>)}</select></div><div className="m115-weekdays" role="tablist" aria-label="更新日">{[null,0,1,2,3,4,5,6].map(d=><button key={d??'all'} role="tab" aria-selected={day===d} onClick={()=>setDay(d)}>{d===null?'全部':['周日','周一','周二','周三','周四','周五','周六'][d]}</button>)}</div></section><div className="m115-home-heading"><h1>{day===null?`${selection.year}年${selection.season}季`:['星期日','星期一','星期二','星期三','星期四','星期五','星期六'][day]}</h1><span>{unique.length} 部作品</span>{loading&&<span role="status">加载中…</span>}</div>{error&&<div className="m115-actions"><Notice error={error}/><button className="secondary-button" onClick={()=>setReload(x=>x+1)}>重试</button></div>}<AnimeCards items={unique} go={go} showRatings={false} homeMode/>{!loading&&!error&&!unique.length&&<p className="m115-empty" role="status">暂无作品</p>}</main>;
}

function DetailHero({work,go}){
 const {useState,useEffect}=R(),[overview,setOverview]=useState(false),[imageIndex,setImageIndex]=useState(0),[logoIndex,setLogoIndex]=useState(0);
 const art=work.detail_artwork||{},images=[...new Set((Array.isArray(art.backdrops)?art.backdrops:[]).filter(url=>typeof url==='string'&&url.trim()))],logos=art.logo_language==='ja'?[...new Set((Array.isArray(art.logos)?art.logos:[]).filter(url=>typeof url==='string'&&url.trim()))]:[],image=images[imageIndex],logo=logos[logoIndex];
 useEffect(()=>{setImageIndex(0);},[work.id,work.mikan_id,images.join('|')]);
 useEffect(()=>{setLogoIndex(0);},[work.id,work.mikan_id,logos.join('|')]);
 useEffect(()=>{setOverview(false);},[work.id,work.mikan_id]);
 const summary=String(work.overviewZh||'').replace(/<br\s*\/?\s*>/gi,'\n').replace(/<[^>]*>/g,'').trim(),genres=(work.genres||[]).map(x=>typeof x==='string'?x:x.name).filter(Boolean);
 const title=displayTitle(work,'home');
 const nextImage=()=>setImageIndex(index=>Math.min(index+1,images.length));
 const nextLogo=()=>setLogoIndex(index=>Math.min(index+1,logos.length));
 return <section className="m115-work-hero has-backdrop" aria-label={title}>{image&&<img key={image} className="m115-work-art" src={image} alt="" aria-hidden="true" onLoad={e=>{if(e.currentTarget.naturalWidth<=e.currentTarget.naturalHeight)nextImage();}} onError={nextImage}/>}<div className="m115-work-shade" aria-hidden="true"/><button className="m115-work-back" aria-label="返回" onClick={()=>go('/home')}>←</button><div className="m115-work-copy"><div className="m115-work-main"><h1 className={'m115-work-title'+(logo?'':' is-empty')}><span className="m115-sr-only">{title}</span>{logo&&<img key={logo} className="m115-work-logo" src={logo} alt="" aria-hidden="true" onError={nextLogo}/>}</h1><div className="m115-work-facts">{(work.air_date||work.first_air_date||work.year)&&<span>{work.air_date||work.first_air_date||work.year}</span>}{genres.map(g=><span key={g}>{g}</span>)}</div>{summary&&<button className="m115-work-overview" aria-label="查看完整简介" onClick={()=>setOverview(true)}>{summary}</button>}</div><div className="m115-work-controls"><div className="m115-work-actions"><TransferButton work={work}/></div><RatingBadges work={work}/></div></div>{overview&&<Modal title={title} close={()=>setOverview(false)}><p className="m115-full-overview">{summary}</p></Modal>}</section>;
}
function Detail({id,go=goTo}){
 const {useState,useEffect}=R(),[work,setWork]=useState(null),[error,setError]=useState(''),[loading,setLoading]=useState(true),[retry,setRetry]=useState(0);
 useEffect(()=>{const controller=new AbortController(),deadline=Date.now()+45000;let timer=null,hasWork=false,active=true;setLoading(true);setWork(null);setError('');const schedule=()=>{if(!active||timer||Date.now()>=deadline)return;timer=setTimeout(()=>{timer=null;load();},1500);};async function load(){try{const data=await api('/catalog/work/'+encodeURIComponent(id),{signal:controller.signal});if(!active)return;hasWork=true;setWork(data);setLoading(false);setError('');if(data.metadata_pending)schedule();}catch(e){if(!active||e.name==='AbortError')return;if(!hasWork){setError(e.message);setLoading(false);}else schedule();}}load();return()=>{active=false;controller.abort();if(timer)clearTimeout(timer);};},[id,retry]);
 if(loading)return <main className="page-shell m115-page"><Notice>加载中…</Notice></main>;
 if(!work)return <main className="page-shell m115-page"><Notice error={error||'作品不存在'}/><button className="secondary-button" onClick={()=>setRetry(x=>x+1)}>重试</button></main>;
 const people=[...(work.credits?.cast||[]),...(work.credits?.crew||[])].filter(p=>p.name).slice(0,24);
 return <main className="m115-detail-page"><DetailHero work={work} go={go}/>{error&&<div className="page-shell"><Notice error={error}/></div>}{people.length>0&&<section className="page-shell m115-cast-section m115-detail-people" aria-label="演职员"><h2>演职员</h2><div className="m115-cast">{people.map((p,i)=><button key={String(p.id||p.name)+i} disabled={!p.id} onClick={()=>go('/person/'+p.id)}>{p.profile_url&&<img src={p.profile_url} alt="" loading="lazy"/>}<strong>{p.name}</strong>{(p.character||p.job)&&<small>{p.character||p.job}</small>}</button>)}</div></section>}</main>;
}
function Person({id,go=goTo}){
 const {useState,useEffect}=R(),[person,setPerson]=useState(null),[loading,setLoading]=useState(true),[error,setError]=useState('');
 useEffect(()=>{const controller=new AbortController();setLoading(true);api('/tmdb/person/'+encodeURIComponent(id),{signal:controller.signal}).then(data=>{setPerson(data.result||{});setLoading(false);}).catch(e=>{if(e.name!=='AbortError'){setError(e.message);setLoading(false);}});return()=>controller.abort();},[id]);
 return <main className="page-shell m115-page m115-person"><button className="secondary-button" onClick={()=>go('/search')}>返回</button>{loading?<Notice>加载中…</Notice>:person?.name?<section className="m115-person-profile">{person.profile_url&&<img src={person.profile_url} alt={person.name}/>}<div><h1>{person.name}</h1>{person.known_for_department&&<p className="muted">{{Acting:'演员',Directing:'导演',Writing:'编剧'}[person.known_for_department]||person.known_for_department}</p>}{person.biography&&<p className="m115-biography">{person.biography}</p>}</div></section>:<Notice error={error||'暂无人物资料'}/>}</main>;
}
function Settings({user,go=goTo}){
 const {useState,useEffect}=R();const [connection,setConnection]=useState(null),[metadata,setMetadata]=useState(null),[tmdb,setTmdb]=useState(''),[error,setError]=useState(''),[message,setMessage]=useState(''),[busy,setBusy]=useState(''),[oldPass,setOldPass]=useState(''),[newPass,setNewPass]=useState('');
 useEffect(()=>{if(user?.is_admin){api('/settings/connection').then(setConnection).catch(e=>setError(e.message));api('/settings/metadata').then(setMetadata).catch(e=>setError(e.message));}},[user?.is_admin]);
 async function saveMetadata(e){e.preventDefault();setError('');setMessage('');setBusy('tmdb');try{setMetadata(await post('/settings/metadata',{tmdb_credential:tmdb}));setTmdb('');setMessage('已保存');}catch(e){setError(e.message);}finally{setBusy('');}}
 async function password(e){e.preventDefault();setError('');setMessage('');setBusy('password');try{await post('/auth/password/change',{old_password:oldPass,new_password:newPass});go('/login');window.location.reload();}catch(e){setError(e.message);}finally{setBusy('');}}
 return <main className="page-shell m115-page m115-settings"><div className="m115-heading"><h1>设置</h1><button className="secondary-button" onClick={()=>go('/requests')}>转存任务</button></div>{error&&<Notice error={error}/>} {message&&<Notice>{message}</Notice>}{user?.is_admin&&<><ServiceSettings service="alist" onConnection={setConnection}/><ServiceSettings service="sonarr"/><MediaSettings/><ResourceLimitsSettings/><UpdateSettings/><ConnectionSettings connection={connection} onChange={setConnection}/><section className="m115-card"><div className="m115-heading"><h2>TMDB</h2><span className={'m115-pill '+(metadata?.tmdb_configured?'ready':'')}>{metadata?.tmdb_configured?'已配置':'未配置'}</span></div><form className="m115-form" onSubmit={saveMetadata}><label>TMDB API<input type="password" value={tmdb} onChange={e=>setTmdb(e.target.value)} placeholder="API Key / Read Access Token" autoComplete="off" required/></label><button className="primary-button" disabled={!!busy}>{busy==='tmdb'?'验证中…':'保存'}</button></form></section><SupportSettings/></>}<section className="m115-card"><h2>账号</h2><dl className="m115-status"><div><dt>用户名</dt><dd>{user?.username}</dd></div></dl><form className="m115-form" onSubmit={password}><label>当前密码<input type="password" autoComplete="current-password" value={oldPass} onChange={e=>setOldPass(e.target.value)} required/></label><label>新密码<input type="password" autoComplete="new-password" minLength="12" maxLength="256" placeholder="至少 12 位" value={newPass} onChange={e=>setNewPass(e.target.value)} required/></label><button className="secondary-button" disabled={!!busy}>{busy==='password'?'保存中…':'修改密码'}</button></form></section></main>;
}
const labels={NEW:'等待中',SUBMITTING:'提交中',SUBMIT_UNKNOWN:'结果待核实',CLOUD_DOWNLOADING:'转存中',WAITING_FILES:'同步中',FILES_READY:'已完成',AUTH_REQUIRED:'需更新 CK',FAILED:'失败',CANCELED:'已停止',PAUSED:'已暂停'};
const eventLabels={CREATED:'已创建',CLOUD_SUBMITTED:'已提交',RECOVERED:'已恢复',FILES_READY:'转存完成'};
function formatSize(n){if(!n)return '0 B';const units=['B','KiB','MiB','GiB','TiB'],i=Math.min(4,Math.floor(Math.log(n)/Math.log(1024)));return (n/1024**i).toFixed(i?1:0)+' '+units[i];}
function TaskSelection({task,checked,onSelect}){if(task.state!=='FILES_READY')return null;return <label className="m115-task-select-control"><input type="checkbox" aria-label={`选择 ${task.title}`} checked={checked} onChange={e=>onSelect(task.id,e.target.checked)}/><span>选择</span></label>}
function BatchDownloadBar({ids,setIds}){
 const {useState,useEffect}=R(),[busy,setBusy]=useState(false),[error,setError]=useState(''),[message,setMessage]=useState(''),[strm,setStrm]=useState(false);
 const visible=!!ids.size;
 useEffect(()=>{if(!visible)return;const request=new AbortController();api('/strm?availability=1',{signal:request.signal}).then(value=>setStrm(value.enabled)).catch(()=>{});return()=>request.abort();},[visible]);
 async function queue(destination){
  setBusy(true);setError('');setMessage('');
  try{const result=await post(destination==='strm'?'/strm/queue':'/library/downloads',{task_ids:[...ids]});
   setIds(new Set((result.failed||[]).map(item=>item.transfer_id)));if(result.failed?.length)setError(`有 ${result.failed.length} 项未开始下载`);
   else if(destination==='strm')setMessage(`已加入 STRM 队列 ${result.queued.length} 项`);
   else setMessage(`已加入 VPS 队列 ${result.tasks.length} 项`);
  }catch(e){setError(e.message);}finally{setBusy(false);}
 }
 if(!visible&&!error&&!message)return null;
 return <div className="m115-batch-download m115-card">
  {visible&&<><button className="secondary-button" disabled={busy||ids.size>100} onClick={()=>queue('vps')}>批量下载到 VPS（{ids.size}）</button>
   {strm&&<button className="secondary-button" disabled={busy||ids.size>25} onClick={()=>queue('strm')}>批量生成 STRM（{ids.size}）</button>}</>}
  {error&&<Notice error={error}/>} {message&&<Notice>{message}</Notice>}
 </div>;
}
function VpsDownloadAction({taskId,files}){
 const {useState,useRef}=R(),[status,setStatus]=useState(null),[selection,setSelection]=useState(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 const submission=useRef(false),revision=useRef(0);
 const current=status?.status,finished=current==='complete',failed=current==='failed';
 const states={queued:'等待下载',paused:'已暂停',downloading:'下载中…',waiting_cloud:'等待转存',waiting_organize:'等待文件整理'};
 const read=usePolling(async signal=>{
  const version=revision.current;
  try{const value=await api(`/tasks/${taskId}/vps-download`,{signal});if(!signal.aborted&&version===revision.current&&!submission.current){setStatus(value);setError('');}}
  catch(e){if(!signal.aborted&&version===revision.current)setError(e.message);}
 },states[current]?5000:0,taskId);
 const completed=new Set((status?.files||[]).filter(file=>file.status==='COMPLETE').map(file=>file.file_id));
 const available=files.map(file=>file.id).filter(id=>!completed.has(id));
 const selected=available.filter(id=>!selection||selection.has(id));
 async function start(){
  if(submission.current)return;submission.current=true;revision.current++;setBusy(true);setError('');
  try{const value=failed?await post(`/tasks/${status.task_id}/vps-download/retry`):await post(`/tasks/${taskId}/vps-download`,{file_ids:selected});setStatus(value);}
  catch(e){setError(e.message);}finally{submission.current=false;setBusy(false);}
 }
 return <div className="m115-vps-download">
  {!!files.length&&!failed&&!states[current]&&!!available.length&&<fieldset className="m115-vps-files"><legend>下载文件</legend>
   <label><input type="checkbox" checked={available.length===selected.length} onChange={e=>setSelection(e.target.checked?new Set(available):new Set())}/>全选</label>
   {files.map(file=><label key={file.id}><input type="checkbox" disabled={completed.has(file.id)} checked={selected.includes(file.id)} onChange={e=>{
    const next=new Set(selected);e.target.checked?next.add(file.id):next.delete(file.id);setSelection(next);
   }}/>{file.name}{completed.has(file.id)?' · 已下载':''}</label>)}
  </fieldset>}
  {!status&&!error&&<span className="muted">检查中…</span>}
  {finished&&<><span className="m115-library-status ready">已下载到 VPS</span>{status.task_id&&<MediaProbeAction taskId={status.task_id} files={files}/>}</>}
  {states[current]&&<span className="muted">{states[current]}</span>}
  {(failed||(!states[current]&&status?.available&&available.length>0))&&<button type="button" className="secondary-button" disabled={busy||(!failed&&!selected.length)} onClick={start}>{busy?'提交中…':failed?'重试 VPS 下载':'下载到 VPS'}</button>}
  {status?.error&&<Notice error={status.error}/>} {error&&<><Notice error={error}/><button className="secondary-button" disabled={busy} onClick={read}>刷新状态</button></>}
 </div>;
}
function CloudStrmAction({taskId}){
 const {useState}=R(),[items,setItems]=useState([]),[enabled,setEnabled]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState(''),[pending,setPending]=useState(false);
 const health={OK:'正常',MISSING_LINK:'链接文件缺失',ALTERED:'链接文件已变化',SOURCE_CHANGED:'云端文件已变化',UNAVAILABLE:'暂不可用',DISABLED:'已停用'};
 const load=usePolling(async signal=>{
  try{const data=await api('/strm?transfer_id='+taskId,{signal});if(!signal.aborted){setEnabled(data.enabled);setPending(data.queue?.some(row=>row.state==='WAITING')||false);setItems(data.items);}}
  catch(e){if(!signal.aborted)setError(e.message);}
 },pending?5000:0,taskId);
 async function action(id,kind){setBusy(true);setError('');try{
  if(id)await post('/strm/'+id+'/'+kind);
  else await post('/transfers/'+taskId+'/strm');
  await load();
 }catch(e){setError(e.message);}finally{setBusy(false);}}
 if(!enabled&&!items.length&&!error)return null;
 return <details><summary>STRM{items.some(item=>item.status==='ACTIVE'&&item.health==='OK')?' · 已入库':pending?' · 待生成':''}</summary>
  {enabled&&<button type="button" className="secondary-button" disabled={busy} onClick={()=>action()}>{busy?'处理中…':'生成 STRM'}</button>}
  {items.map(item=><div className="m115-actions" key={item.id}><span>{item.name}</span>
   {item.status==='ACTIVE'?<><small>{health[item.health]||'待检查'}</small>
    {item.url&&enabled&&item.health==='OK'&&<a className="secondary-button" href={item.url} target="_blank" rel="noreferrer">播放</a>}
    <button className="secondary-button" disabled={busy} onClick={()=>action(item.id,'check')}>检查链接</button>
    {item.health==='MISSING_LINK'&&<button className="secondary-button" disabled={busy} onClick={()=>action(item.id,'repair')}>修复链接</button>}
    <button className="secondary-button" disabled={busy} onClick={()=>action(item.id,'revoke')}>撤销播放</button></>:<span className="muted">已撤销</span>}
  </div>)}{error&&<Notice error={error}/>}</details>;
}
function MediaProbeAction({taskId,files}){
 const {useState,useRef}=R(),[busy,setBusy]=useState(false),[error,setError]=useState(''),[rows,setRows]=useState([]),[provider,setProvider]=useState(null),pending=useRef(false);
 usePolling(async signal=>{
  try{const result=await api(`/tasks/${taskId}/probe`,{signal});if(!signal.aborted){setRows(result.items||[]);setProvider(result.ffprobe);}}
  catch(e){if(!signal.aborted)setError(e.message);}
 },0,taskId);
 async function run(){if(pending.current)return;pending.current=true;setBusy(true);setError('');try{const result=await post(`/tasks/${taskId}/probe`,{});setRows(result.items||[]);}catch(e){setError(e.message);}finally{pending.current=false;setBusy(false);}}
 const labels={video:'视频',audio:'音频',subtitle:'字幕'};
 if(!rows.length&&!provider?.enabled&&!error)return null;
 return <details><summary>媒体检测</summary>
  {provider?.enabled&&provider.available&&<button type="button" className="secondary-button" disabled={busy} onClick={run}>{busy?'检测中…':'检测媒体'}</button>}
  {provider?.enabled&&!provider.available&&<span>FFprobe 不可用</span>}{error&&<Notice error={error}/>}
  {rows.map(row=><div key={row.file_id}><strong>{row.name||files.find(file=>file.id===row.file_id)?.name}</strong>
   {row.status==='READY'?<><div>{[Number(row.payload.format?.duration)>0?Math.round(Number(row.payload.format.duration))+' 秒':'',Number(row.payload.format?.bit_rate)>0?Math.round(Number(row.payload.format.bit_rate)/1000)+' kb/s':''].filter(Boolean).join(' · ')}</div>
    {row.payload.streams?.map((stream,i)=><div key={i}>{[labels[stream.type],stream.codec,stream.width&&stream.height?`${stream.width} × ${stream.height}`:'',Number(stream.bit_depth||stream.bits_per_raw_sample)>0?`${stream.bit_depth||stream.bits_per_raw_sample} bit`:'',stream.pix_fmt,stream.language,stream.channels?`${stream.channels} 声道`:''].filter(Boolean).join(' · ')}</div>)}
   </>:<Notice error={row.error||'检测失败'}/>}</div>)}
 </details>;
}
function TaskCard({task,onUpdate,filesOnly=false}){
 const {useState}=R();const [details,setDetails]=useState(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  async function load(refresh=false){setBusy(true);setError('');try{const data=refresh?await post(`/transfers/${task.id}/refresh`):{task:await api(`/transfers/${task.id}`)};setDetails(data.task);if(refresh)onUpdate?.();}catch(e){setError(e.message);}finally{setBusy(false);}}
 async function retry(){setBusy(true);setError('');try{const data=await post(`/transfers/${task.id}/retry`);setDetails(data.task);onUpdate?.();}catch(e){setError(e.message);}finally{setBusy(false);}}
  return <article className="m115-task"><div className="m115-task-top"><div><h3>{task.title}</h3><p className="muted">{new Date(task.created_at*1000).toLocaleString()}</p></div><span className={'m115-pill '+(task.state==='FILES_READY'?'ready':'')}>{labels[task.state]||task.state}</span></div>{!filesOnly&&<progress aria-label="转存进度" max="100" value={task.progress||0}/>}<div className="m115-actions">{!filesOnly&&<button className="secondary-button" disabled={busy} onClick={()=>load(true)}>刷新</button>}<button className="secondary-button" disabled={busy} onClick={()=>load(false)}>文件</button>{task.state==='FILES_READY'&&task.work_id&&<RenameButton task={task} onUpdate={()=>{setDetails(null);onUpdate?.();}}/>}{!filesOnly&&['FAILED','AUTH_REQUIRED'].includes(task.state)&&<button className="secondary-button" disabled={busy} onClick={retry}>重试</button>}</div>{task.error_message&&<Notice>{errorText(task.error_code,task.error_message)}</Notice>}{error&&<Notice error={error}/>} {details&&<div className="m115-task-details"><VpsDownloadAction taskId={task.id} files={details.files||[]}/>{details.organization?.status==='PUBLISHED'&&<CloudStrmAction taskId={task.id}/>} {details.naming?.error&&<Notice>{details.naming.error}</Notice>}{details.organization?.error&&<Notice error={details.organization.error}/>}{details.files?.length?<ul className="m115-files">{details.files.map(f=><li key={f.id}><span>{f.name}<small>{formatSize(f.size)}</small></span><a className="primary-button" href={f.download_url}>下载到本机</a></li>)}</ul>:<p className="muted">暂无文件</p>}<details className="m115-history"><summary>记录</summary><ol className="m115-events">{details.events?.map((e,i)=><li key={i}>{eventLabels[e.kind]||errorText(e.kind,e.message)}</li>)}</ol></details></div>}</article>;
}
function Task({checked,onSelect,...props}){return <div className="m115-task-select"><TaskSelection task={props.task} checked={checked} onSelect={onSelect}/><TaskCard {...props}/></div>}
function Transfers({user,go=goTo,embedded=false,filesOnly=false}){
 const {useState,useEffect}=R(),[tasks,setTasks]=useState([]),[error,setError]=useState(''),[loaded,setLoaded]=useState(false);
 const [page,setPage]=useState(1),[more,setMore]=useState(false),[ids,setIds]=useState(new Set());
 useEffect(()=>{setPage(1);setIds(new Set());},[filesOnly,user?.id]);
 const load=usePolling(async signal=>{try{
  const result=await api(`/transfers?page=${page}&ready=${filesOnly?1:0}`,{signal});if(signal.aborted)return;
  setTasks(result.tasks||[]);setMore(!!result.has_more);setLoaded(true);setError('');
 }catch(e){if(!signal.aborted)setError(e.message);}},6000,`${user?.id}:${filesOnly}:${page}`);
 const changePage=next=>{setLoaded(false);setPage(next);};
 const select=(id,checked)=>setIds(previous=>{const next=new Set(previous);checked?next.add(id):next.delete(id);return next;});
 const content=<><div className="m115-heading"><h1>{filesOnly?'文件':'转存任务'}</h1>{!embedded&&<button className="secondary-button" onClick={()=>go('/settings')}>设置</button>}</div>
  {!filesOnly&&<section className="m115-card"><MagnetImportForm onCreated={()=>{if(page===1)load();else changePage(1);}}/></section>}
  {error&&<><Notice error={error}/><button className="secondary-button" onClick={load}>重试</button></>}
  <section className="m115-task-list" aria-busy={!loaded&&!error}>{loaded?tasks.map(task=><Task key={task.id} task={task} checked={ids.has(task.id)} onSelect={select} filesOnly={filesOnly} onUpdate={load}/>):!error&&<p role="status">加载中…</p>}
   {loaded&&!tasks.length&&<div className="m115-card m115-empty"><h2>{filesOnly?'暂无文件':'暂无任务'}</h2>{!filesOnly&&page===1&&<button className="secondary-button" onClick={()=>go('/home')}>浏览动漫</button>}</div>}
  </section>
  {loaded&&(page>1||more)&&<nav className="m115-actions" aria-label="任务分页"><button className="secondary-button" disabled={page===1} onClick={()=>changePage(page-1)}>上一页</button><span>第 {page} 页</span><button className="secondary-button" disabled={!more} onClick={()=>changePage(page+1)}>下一页</button></nav>}
  {!filesOnly&&<button className="secondary-button" onClick={()=>go('/following')}>管理追新</button>}
  <BatchDownloadBar ids={ids} setIds={setIds}/></>;
 return embedded?<section>{content}</section>:<main className="page-shell m115-page">{content}</main>;
}
function Admin({user,go=goTo}){
 const {useState}=R();const [tab,setTab]=useState('tasks'),[name,setName]=useState(''),[pass,setPass]=useState(''),[message,setMessage]=useState(''),[error,setError]=useState('');
 async function create(e){e.preventDefault();try{await post('/admin/users',{username:name,password:pass});setName('');setPass('');setMessage('账号已创建');setError('');}catch(e){setError(e.message);}}
 return <main className="page-shell m115-page m115-admin"><nav className="m115-tabs" aria-label="后台导航"><button className={tab==='tasks'?'active':''} onClick={()=>setTab('tasks')}>转存</button><button className={tab==='following'?'active':''} onClick={()=>setTab('following')}>追新</button><button onClick={()=>go('/settings')}>设置</button><button className={tab==='users'?'active':''} onClick={()=>setTab('users')}>账号</button></nav>{tab==='tasks'?<Transfers embedded user={user} go={go}/>:tab==='following'?<FollowManager user={user} embedded/>:<section className="m115-card"><h1>创建账号</h1><form className="m115-form" onSubmit={create}><label>用户名<input minLength="3" maxLength="40" value={name} onChange={e=>setName(e.target.value)} required/></label><label>密码<input type="password" autoComplete="new-password" minLength="12" maxLength="256" placeholder="至少 12 位" value={pass} onChange={e=>setPass(e.target.value)} required/></label><button className="primary-button">创建账号</button></form>{message&&<Notice>{message}</Notice>}{error&&<Notice error={error}/>}</section>}</main>;
}
export function Modal({title,close,children,footer}){
 const {useRef,useEffect}=R(),dialog=useRef(null),closeRef=useRef(close);closeRef.current=close;
 useEffect(()=>{const previous=document.activeElement,root=document.getElementById('root'),inert=root?.inert,overflow=document.body.style.overflow;document.body.style.overflow='hidden';if(root)root.inert=true;dialog.current?.focus();const key=e=>{if(e.key==='Escape'){e.preventDefault();closeRef.current();}if(e.key==='Tab'){const controls=[...dialog.current.querySelectorAll('button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),a[href],[tabindex="0"]')].filter(x=>x.getClientRects().length);if(!controls.length){e.preventDefault();return;}const first=controls[0],last=controls.at(-1);if(e.shiftKey&&(document.activeElement===first||document.activeElement===dialog.current)){e.preventDefault();last.focus();}else if(!e.shiftKey&&(document.activeElement===last||document.activeElement===dialog.current)){e.preventDefault();first.focus();}}};document.addEventListener('keydown',key);return()=>{document.removeEventListener('keydown',key);document.body.style.overflow=overflow;if(root)root.inert=inert;previous?.focus?.();};},[]);
 return window.Mikan115Runtime.createPortal(<div className="m115-overlay" onMouseDown={e=>{if(e.target===e.currentTarget)close();}}><section className="m115-dialog" ref={dialog} tabIndex="-1" role="dialog" aria-modal="true" aria-labelledby="m115-dialog-title"><header><h2 id="m115-dialog-title">{title}</h2><button className="secondary-button" aria-label="关闭" onClick={close}>关闭</button></header><div className="m115-dialog-content">{children}</div>{footer&&<footer>{footer}</footer>}</section></div>,document.body);
}
function TransferButton({work}){
 const {useState}=R(),[open,setOpen]=useState(false);
 return <><button className="primary-button hero-primary-action" onClick={()=>setOpen(true)}>转存至 115</button>{open&&<ResourceModal work={work} close={()=>setOpen(false)}/>}</>;
}
window.Mikan115={csrf:'',api,errorText,Login,Home,Search,Detail,Person,Settings,Transfers,Admin,TransferButton,SourceNotice,FollowManager};
