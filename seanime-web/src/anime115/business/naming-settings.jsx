import * as React from 'react';
import {api,post} from './api.js';

const modes={default:'默认',standard:'标准',full:'完整信息',original:'保留原名',custom:'自定义'};
const directories={series:'系列名',season:'系列名 / Season 01',custom:'自定义子目录'};

export function NamingSettings(){
 const {useState,useEffect}=React;
 const [config,setConfig]=useState(null),[sample,setSample]=useState(null);
 const [busy,setBusy]=useState(false),[error,setError]=useState(''),[message,setMessage]=useState('');
 useEffect(()=>{
  const request=new AbortController();
  api('/settings/naming',{signal:request.signal}).then(value=>setConfig(value.config)).catch(e=>{
   if(e.name!=='AbortError')setError(e.message);
  });
  return()=>request.abort();
 },[]);
 function change(key,value){setConfig(config=>({...config,[key]:value}));setSample(null);setMessage('');}
 async function act(save){
  setBusy(true);setError('');setMessage('');
  try{
   if(save){const result=await post('/settings/naming',config);setConfig(result.config);setMessage('已保存');}
   else setSample(await post('/settings/naming/preview',{config}));
  }catch(e){setError(e.message);}
  finally{setBusy(false);}
 }
 return <section className="m115-card">
  <h2>改名</h2>
  {error&&<p className="m115-notice error" role="alert">{error}</p>}
  {message&&<p className="m115-notice" role="status">{message}</p>}
  {config&&<form className="m115-form" onSubmit={e=>{e.preventDefault();if(sample)act(true);}}>
   <label>模式<select value={config.mode} disabled={busy} onChange={e=>change('mode',e.target.value)}>
    {Object.entries(modes).map(([id,label])=><option key={id} value={id}>{label}</option>)}
   </select></label>
   {config.mode==='custom'&&<label>文件名模板<input value={config.template} disabled={busy} required maxLength="240"
    onChange={e=>change('template',e.target.value)} placeholder="{series_zh} - {season_number}{episode_range}"/></label>}
   <label>目录结构<select value={config.directory_mode} disabled={busy} onChange={e=>change('directory_mode',e.target.value)}>
    {Object.entries(directories).map(([id,label])=><option key={id} value={id}>{label}</option>)}
   </select></label>
   {config.directory_mode==='custom'&&<label>目录模板<input value={config.directory_template} disabled={busy} required maxLength="160"
    onChange={e=>change('directory_template',e.target.value)} placeholder="{year} - {season_number}"/></label>}
   {sample&&<p className="m115-notice" role="status">{sample.directory}/{sample.filename}</p>}
   <div className="m115-actions">
    <button type="button" className="secondary-button" disabled={busy} onClick={()=>act(false)}>预览</button>
    <button className="primary-button" disabled={busy||!sample}>保存</button>
   </div>
  </form>}
 </section>;
}
