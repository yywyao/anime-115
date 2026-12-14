import * as React from 'react';
import {api,post} from './api.js';

const endpoint='/settings/media';
const names={emby:'Emby',jellyfin:'Jellyfin',plex:'Plex'};
const empty={id:'',provider:'emby',url:'',token:'',enabled:true,libraries:[],source:'.',target:''};

export function MediaSettings(){
 const {useState,useEffect}=React;
 const [servers,setServers]=useState([]),[nfo,setNfo]=useState(false),[origin,setOrigin]=useState('');
 const [form,setForm]=useState(empty),[available,setAvailable]=useState([]),[editing,setEditing]=useState(false);
 const [busy,setBusy]=useState(false),[error,setError]=useState(''),[message,setMessage]=useState('');
 const field=(key,value)=>setForm(form=>({...form,[key]:value}));
 async function load(signal){const result=await api(endpoint,{signal});setServers(result.servers);setNfo(result.nfo_enabled);setOrigin(result.strm_origin);}
 useEffect(()=>{const request=new AbortController();load(request.signal).catch(e=>{if(e.name!=='AbortError')setError(e.message);});return()=>request.abort();},[]);
 async function perform(callback){
  setBusy(true);setError('');setMessage('');
  try{await callback();}catch(e){setError(e.message);}finally{setBusy(false);}
 }
 async function edit(server){await perform(async()=>{
  const [source='.',target='']=Object.entries(server.path_map||{})[0]||[];
  setForm({...empty,...server,source,target});setEditing(true);setAvailable([]);
  const data=await api(endpoint+'/'+encodeURIComponent(server.id)+'/libraries');
  setAvailable(data.libraries.map(row=>({id:String(row.ItemId||row.Id||row.key||''),title:row.Name||row.title||''})).filter(row=>row.id&&row.title));
 });}
 function submit(e){e.preventDefault();perform(async()=>{
  await post(endpoint,{id:form.id,provider:form.provider,url:form.url,token:form.token,enabled:form.enabled,
   libraries:form.libraries,path_map:form.target?{[form.source]:form.target}:{}});
  setForm(empty);setEditing(false);setAvailable([]);await load();setMessage('已保存');
 });}
 function action(server,kind){perform(async()=>{
  if(kind==='clear')await post(endpoint,{id:server.id,clear:true});
  else await post(endpoint+'/'+encodeURIComponent(server.id)+'/'+kind);
  await load();setMessage({clear:'已移除',check:'连接正常',retry:'已重试',refresh:'已请求刷新'}[kind]);
 });}
 return <section className="m115-card">
  <h2>媒体服务</h2>
  {error&&<p className="m115-notice error" role="alert">{error}</p>}
  {message&&<p className="m115-notice" role="status">{message}</p>}
  {servers.map(server=><article className="m115-service-row" key={server.id}>
   <strong>{server.id} · {names[server.provider]}</strong>
   <span className="m115-pill">{!server.enabled?'已停用':server.error?'连接异常':server.ready?'已连接':'待检查'}</span>
   {server.last_refresh&&<small>最近刷新 {new Date(server.last_refresh*1000).toLocaleString()}</small>}
   <div className="m115-actions">
    <button className="secondary-button" disabled={busy} onClick={()=>edit(server)}>编辑</button>
    <button className="secondary-button" disabled={busy} onClick={()=>action(server,'check')}>检查连接</button>
    <button className="secondary-button" disabled={busy||!server.enabled||!server.libraries.length} onClick={()=>action(server,'refresh')}>刷新媒体库</button>
    {server.error&&<button className="secondary-button" disabled={busy} onClick={()=>action(server,'retry')}>重试刷新</button>}
    <button className="secondary-button" disabled={busy} onClick={()=>action(server,'clear')}>移除</button>
   </div>
  </article>)}
  {editing?<form className="m115-form" onSubmit={submit}>
   <label>名称<input value={form.id} onChange={e=>field('id',e.target.value)} maxLength="64" required/></label>
   <label>类型<select value={form.provider} onChange={e=>field('provider',e.target.value)}>{Object.entries(names).map(([id,name])=><option key={id} value={id}>{name}</option>)}</select></label>
   <label>地址<input type="url" value={form.url} onChange={e=>field('url',e.target.value)} required/></label>
   <label>令牌<input type="password" value={form.token} onChange={e=>field('token',e.target.value)} autoComplete="off"/></label>
   <label className="m115-check"><input type="checkbox" checked={form.enabled} onChange={e=>field('enabled',e.target.checked)}/>启用</label>
   {!!available.length&&<fieldset><legend>媒体库</legend>{available.map(row=><label key={row.id} className="m115-check">
    <input type="checkbox" checked={form.libraries.includes(row.id)} onChange={e=>field('libraries',e.target.checked?[...form.libraries,row.id]:form.libraries.filter(id=>id!==row.id))}/>{row.title}
   </label>)}</fieldset>}
   <details><summary>路径映射</summary><div className="m115-rule-grid">
    <label>入库子目录<input value={form.source} onChange={e=>field('source',e.target.value)}/></label>
    <label>媒体服务目录<input value={form.target} onChange={e=>field('target',e.target.value)}/></label>
   </div></details>
   <div className="m115-actions"><button className="primary-button" disabled={busy}>保存</button>
    <button type="button" className="secondary-button" onClick={()=>setEditing(false)}>取消</button></div>
  </form>:<button className="secondary-button" onClick={()=>{setForm(empty);setAvailable([]);setEditing(true);}}>添加服务</button>}
  <details><summary>入库设置</summary>
   <label className="m115-check"><input type="checkbox" checked={nfo} disabled={busy} onChange={e=>{const value=e.target.checked;perform(async()=>{await post(endpoint,{nfo_enabled:value});setNfo(value);});}}/>生成 NFO</label>
   <form className="m115-form" onSubmit={e=>{e.preventDefault();perform(async()=>{await post(endpoint,{strm_origin:origin});await load();setMessage('已保存');});}}>
    <label>STRM 播放地址<input type="url" value={origin} onChange={e=>setOrigin(e.target.value)} placeholder="https://anime.example.com"/></label>
    <button className="secondary-button" disabled={busy}>保存播放地址</button>
   </form>
  </details>
 </section>;
}
