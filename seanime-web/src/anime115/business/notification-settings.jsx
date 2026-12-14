import * as React from 'react';
import {api,post} from './api.js';

const labels={inbox:'站内通知',telegram:'Telegram',webhook:'Webhook'};
const delivery={pending:'等待发送',sending:'发送中',sent:'已发送',failed:'发送失败',canceled:'已取消'};
const endpoint='/settings/notifications';

export function NotificationSettings(){
 const {useState,useEffect}=React;
 const [data,setData]=useState(null),[items,setItems]=useState([]);
 const [channel,setChannel]=useState('inbox'),[enabled,setEnabled]=useState(false),[events,setEvents]=useState([]);
 const [secret,setSecret]=useState(''),[chatId,setChatId]=useState('');
 const [busy,setBusy]=useState(false),[error,setError]=useState(''),[message,setMessage]=useState('');

 function select(result,kind){
  setChannel(kind);setEnabled(result.channels[kind].enabled);setEvents(result.channels[kind].events);
  setSecret('');setChatId('');
 }
 async function refresh(signal){
  const [result,inbox]=await Promise.all([api(endpoint,{signal}),api(endpoint+'/inbox',{signal})]);
  setData(result);setItems(inbox.items);return result;
 }
 useEffect(()=>{
  const request=new AbortController();
  refresh(request.signal).then(result=>select(result,'inbox')).catch(err=>{
   if(err.name!=='AbortError')setError(err.message);
  });
  return()=>request.abort();
 },[]);
 async function action(kind,id='',destination=''){
  setBusy(true);setError('');setMessage('');
  try{
   if(kind==='save'){
    await post(endpoint,{channel,enabled,events,secret,chat_id:chatId});
    select(await refresh(),channel);setMessage('已保存');
   }else{
    if(kind==='test'){await post(endpoint+'/test',{channel});setMessage(channel==='inbox'?'已发送':'已排队');}
    if(kind==='read')await post(endpoint+'/read',{id});
    if(kind==='retry'){await post(endpoint+'/retry',{id,channel:destination});setMessage('已排队');}
    await refresh();
   }
  }catch(e){setError(e.message);}
  finally{setBusy(false);}
 }
 return <section className="m115-card">
  <div className="m115-heading"><h2>通知</h2><button className="secondary-button" onClick={()=>action('refresh')} disabled={busy}>刷新通知</button></div>
  {error&&<p role="alert" className="m115-notice error">{error}</p>}
  {message&&<p role="status" className="m115-notice">{message}</p>}
  {data&&<>
   <details><summary>通知设置</summary>
    <form className="m115-form" onSubmit={e=>{e.preventDefault();action('save');}}>
     <label>渠道<select value={channel} onChange={e=>select(data,e.target.value)} disabled={busy}>
      {Object.entries(labels).map(([key,label])=><option key={key} value={key}>{label}</option>)}
     </select></label>
     <label className="m115-check"><input type="checkbox" checked={enabled} onChange={e=>setEnabled(e.target.checked)}/>启用</label>
     {channel!=='inbox'&&<label>{channel==='telegram'?'Bot Token':'Webhook 地址'}
      <input type="password" autoComplete="off" value={secret} onChange={e=>setSecret(e.target.value)} maxLength="2048"
       placeholder={data.channels[channel].configured?'已保存':''}/>
     </label>}
     {channel==='telegram'&&<label>聊天 ID<input value={chatId} onChange={e=>setChatId(e.target.value)} autoComplete="off" maxLength="32"
      placeholder={data.channels[channel].configured?'已保存':''}/></label>}
     <fieldset><legend>通知事件</legend>
      {Object.entries(data.events).map(([key,label])=><label className="m115-check" key={key}>
       <input type="checkbox" checked={events.includes(key)} onChange={e=>setEvents(e.target.checked?[...events,key]:events.filter(v=>v!==key))}/>{label}
      </label>)}
     </fieldset>
     <div className="m115-support-tools"><button className="primary-button" disabled={busy}>保存</button>
      <button type="button" className="secondary-button" onClick={()=>action('test')} disabled={busy||!data.channels[channel].enabled}>测试发送</button>
     </div>
    </form>
   </details>
   <details><summary>站内通知{items.some(item=>!item.read_at)?' · 有未读':''}</summary>
    {items.some(item=>!item.read_at)&&<button className="secondary-button" onClick={()=>action('read')} disabled={busy}>全部标为已读</button>}
    <ul className="m115-log-list">
     {items.map(item=><li key={item.id} className="m115-log"><strong>{item.message}</strong> · <time>{new Date(item.created_at*1000).toLocaleString()}</time>
      {!item.read_at&&<button className="secondary-button" onClick={()=>action('read',item.id)} disabled={busy}>标为已读</button>}</li>)}
     {!items.length&&<li className="muted">暂无通知</li>}
    </ul>
   </details>
   {!!data.deliveries.length&&<details><summary>发送记录</summary>
    <ul className="m115-log-list">{data.deliveries.map(item=><li key={item.id+item.channel}>
     {labels[item.channel]} · {data.events[item.event]||'通知测试'} · {delivery[item.state]}{' '}
     {item.state==='failed'&&<button className="secondary-button" onClick={()=>action('retry',item.id,item.channel)} disabled={busy}>重试</button>}
    </li>)}</ul>
   </details>}
  </>}
 </section>;
}
