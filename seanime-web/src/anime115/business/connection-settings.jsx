import * as React from 'react';
import {api,post} from './api.js';
const R=()=>React;

function DirectoryBrowser({cloud,locked,onSave,root,selectCloudRoot=false}){
 const [levels,setLevels]=React.useState([root||{id:cloud?'0':'',name:cloud?'115 根目录':'VPS 媒体目录'}]);
 const [items,setItems]=React.useState(null),[error,setError]=React.useState(''),[busy,setBusy]=React.useState(false),[name,setName]=React.useState('');
 const [path,setPath]=React.useState('');
 const current=levels.at(-1);
 const endpoint=cloud?'/settings/connection/directories':'/settings/library/directories';
 React.useEffect(()=>{
  let live=true;setItems(null);setError('');
  api(endpoint+'?parent_id='+encodeURIComponent(current.id)).then(data=>{if(live)setItems(data.items);})
   .catch(reason=>{if(live){setItems([]);setError(reason.message);}});
  return ()=>{live=false;};
 },[endpoint,current.id]);
 async function save(target){
  setBusy(true);setError('');
  try{await onSave(target);}
  catch(reason){setError(reason.message);}
  finally{setBusy(false);}
 }
 const disabled=locked||busy||items===null;
 return <div className="m115-form">
  <div className="m115-inline"><strong>{levels.map(level=>level.name).join(' / ')}</strong>
   {levels.length>1&&<button type="button" className="secondary-button" disabled={disabled} onClick={()=>setLevels(levels.slice(0,-1))}>返回上一级</button>}
  </div>
  {items===null&&<p role="status">正在读取目录…</p>}
  {items?.length===0&&!error&&<p>当前目录没有子文件夹</p>}
  {items?.length>0&&<div className="m115-inline">{items.map(item=><button key={item.id} type="button" className="secondary-button" disabled={disabled} onClick={()=>setLevels([...levels,item])}>{item.name}</button>)}</div>}
  <div className="m115-inline">
   <button className="primary-button" type="button" disabled={disabled||!!error||(cloud&&current.id==='0')} onClick={()=>save({id:current.id,default:true})}>{selectCloudRoot?'使用此 115 目录':'设为默认目录'}</button>
   {!selectCloudRoot&&<button className="secondary-button" type="button" disabled={disabled||!!error||(cloud&&(!root||current.id===root.id))} onClick={()=>save({id:current.id,default:false})}>加入规则可选目录</button>}
  </div>
  {!cloud&&<div className="m115-inline">
   <label>已有路径（相对 VPS 媒体目录）<input value={path} onChange={event=>setPath(event.target.value)} placeholder="动画/新番" autoComplete="off" /></label>
   <button className="primary-button" type="button" disabled={busy||locked||!path.trim()} onClick={()=>save({id:path.trim(),create:false,default:true})}>验证并保存</button>
  </div>}
  {!cloud&&<div className="m115-inline">
   <label>新建文件夹<input value={name} onChange={event=>setName(event.target.value)} maxLength="120" autoComplete="off" /></label>
   <button className="secondary-button" type="button" disabled={disabled||!name.trim()||/[/\\]/.test(name)} onClick={()=>save({id:[current.id,name.trim()].filter(Boolean).join('/'),create:true,default:true})}>新建并设为默认</button>
  </div>}
  {error&&<p role="alert" className="m115-notice error">{error}</p>}
 </div>;
}

export function ConnectionSettings({connection,onChange}){
 const {useState,useEffect}=R();
 const storageBackend=connection?.storage_backend==='openlist'?'openlist':'alist';
 const storageName=storageBackend==='openlist'?'OpenList':'AList';
 const storageManaged=connection?.storage_managed??connection?.[storageBackend+'_managed']??connection?.alist_managed;
 const storageConfigured=connection?.storage_configured??connection?.[storageBackend+'_configured']??connection?.alist_configured;
 const [cookie,setCookie]=useState(''),[name,setName]=useState('anime'),[busy,setBusy]=useState(''),[cookieError,setCookieError]=useState(''),[directoryError,setDirectoryError]=useState(''),[message,setMessage]=useState('');
 const [cloudRoot,setCloudRoot]=useState(null);
 useEffect(()=>{
  let live=true;setCloudRoot(null);
  if(connection?.ready)api('/settings/connection/default-directory').then(data=>{if(live)setCloudRoot(data);})
   .catch(e=>{if(live)setDirectoryError(e.message);});
  return ()=>{live=false;};
 },[connection?.ready,connection?.directory_id]);
 const [browser,setBrowser]=useState(''),[vpsRoot,setVpsRoot]=useState(null);
 useEffect(()=>{if(connection)setName(connection.directory_name||'anime');},[connection]);
 useEffect(()=>{let live=true;api('/settings/library/directory').then(data=>{if(live)setVpsRoot(data.selected);}).catch(e=>{if(live)setDirectoryError(e.message);});return ()=>{live=false;};},[]);
 async function refresh(){try{onChange(await api('/settings/connection'));}catch{}}
 async function verify(e){
  e.preventDefault();setBusy('verify');setCookieError('');setMessage('');
  try{const data=await post('/settings/connection/verify',{...(cookie.trim()?{cookie:cookie.trim()}:{}),cookie_source:'third_party'});onChange(data);setCookie('');setMessage('CK 已验证');}
  catch(error){await refresh();setCookieError(error.message);}finally{setBusy('');}
 }
 async function save(e){
  e.preventDefault();setBusy('directory');setDirectoryError('');setMessage('');
  try{const data=await post('/settings/connection/directory',{name:name.trim()||'anime',create:true});onChange(data);setMessage('115 默认目录已保存');}
  catch(error){await refresh();setDirectoryError(error.message);}finally{setBusy('');}
 }
 async function choose(target){
  if(browser==='cloud-root'){
   const data=await post('/settings/connection/directory',{directory_id:target.id});
   onChange(data);setCloudRoot(await api('/settings/connection/default-directory'));
  }else if(browser==='cloud'){
   const data=await post(target.default?(connection?.ready?'/settings/connection/default-directory':'/settings/connection/directory'):'/settings/connection/approve-directory',{directory_id:target.id});
   if(target.default){if(connection?.ready)setCloudRoot(data);else onChange(data);}
  }else{
   const data=await post('/settings/library/directory',{path:target.id,create:!!target.create,default:target.default});
   if(target.default)setVpsRoot(data);
  }
  setMessage(target.default?'新任务的目标目录已保存':'已加入自动下载规则的可选目录');setBrowser('');
 }
 return <section className="m115-card m115-connection">
  <div className="m115-heading"><h2>115</h2><span className={'m115-pill '+(connection?.ready?'ready':'')}>{connection?.ready?'已连接':connection?.cookie_verified?'待设置目录':'未连接'}</span></div>
  {connection?.account_name&&<dl className="m115-status"><div><dt>账号</dt><dd>{connection.account_name}</dd></div>{connection.transfer_folder&&<div><dt>115 挂载目录</dt><dd>{connection.transfer_folder}</dd></div>}<div><dt>{storageName}</dt><dd>{storageManaged?'自动配置':storageConfigured?'已配置':'待配置'}</dd></div></dl>}
  <form className="m115-form" onSubmit={verify}>
   <label>第三方 115 CK<input type="password" name="115-cookie" value={cookie} onChange={e=>setCookie(e.target.value)} placeholder={connection?.cookie_configured?'已保存':'UID=…; CID=…; SEID=…; KID=…'} autoComplete="off" spellCheck="false" required={!connection?.cookie_configured}/></label>
   {(cookieError||connection?.cookie_error)&&<p role="alert" className="m115-notice error">{cookieError||connection.cookie_error}</p>}
   <div className="m115-inline"><button className="secondary-button" disabled={!!busy}>{busy==='verify'?'验证中…':'验证 CK'}</button>{connection?.cookie_verified&&<span className="m115-pill ready">CK 已验证</span>}</div>
  </form>
  {connection?.ready&&<p>115 转存目标 {cloudRoot?.name}{cloudRoot?.id&&<span>（ID {cloudRoot.id}）</span>}</p>}
  <form className="m115-form m115-directory-form" onSubmit={save}>
   {!connection?.ready&&<label>在 115 根目录下新建文件夹<input name="115-directory" value={name} onChange={e=>setName(e.target.value)} placeholder="anime" maxLength="100" autoComplete="off" disabled={!connection?.cookie_verified||!!busy}/></label>}
   {(directoryError||connection?.connection_error)&&<p role="alert" className="m115-notice error">{directoryError||connection.connection_error}</p>}
   <div className="m115-inline">{!connection?.ready&&<button className="primary-button" disabled={!connection?.cookie_verified||!!busy}>{busy==='directory'?'保存中…':'保存 115 目录'}</button>}<button type="button" className="secondary-button" disabled={!connection?.cookie_verified||!!busy} aria-expanded={browser==='cloud'} onClick={()=>setBrowser(browser==='cloud'?'':'cloud')}>浏览 115 目录</button>{connection?.ready&&<button type="button" className="secondary-button" disabled={!connection?.cookie_verified||!!busy} aria-expanded={browser==='cloud-root'} onClick={()=>{setDirectoryError('');setBrowser(browser==='cloud-root'?'':'cloud-root');}}>更换 115 转存目录</button>}</div>
  </form>
  <div className="m115-inline"><span>VPS 下载及入库目录 {vpsRoot?.name||'沿用部署设置'}</span><button type="button" className="secondary-button" disabled={!!busy} aria-expanded={browser==='vps'} onClick={()=>setBrowser(browser==='vps'?'':'vps')}>选择或输入 VPS 路径</button></div>
  {browser==='cloud-root'&&<p className="m115-notice">选择已有文件夹作为新的 115 转存目录。仅影响新任务，原文件不会移动。</p>}
  {browser&&<DirectoryBrowser key={browser} cloud={browser==='cloud'||browser==='cloud-root'} selectCloudRoot={browser==='cloud-root'} root={browser==='cloud'&&connection?.ready?{id:connection.directory_id,name:connection.transfer_folder}:null} locked={!!busy} onSave={choose}/>}
  {message&&<p role="status" className="m115-notice">{message}</p>}
 </section>;
}
