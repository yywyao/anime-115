import * as React from 'react';
import {api,post} from './api.js';

const initial={enabled:true,monthly_limit_bytes:0,reset_day:1,reset_minute:0,timezone:'UTC',disk_floor_bytes:0,bandwidth_limit_bps:0,max_concurrency:1,window_start:0,window_end:0,window_days:[],ffprobe_enabled:false};
const labels={vps_download:'VPS 下载',strm_proxy:'STRM 播放'};
const pretty=value=>{const n=Number(value||0);if(!n)return '0 B';const units=['B','KB','MB','GB','TB'];let i=0,x=n;while(x>=1024&&i<units.length-1){x/=1024;i++;}return `${x.toFixed(i?1:0)} ${units[i]}`;};
const clock=minutes=>`${String(Math.floor(Number(minutes||0)/60)).padStart(2,'0')}:${String(Number(minutes||0)%60).padStart(2,'0')}`;
const minutes=value=>{const match=/^(\d{2}):(\d{2})$/.exec(value);return match?Math.min(1439,Number(match[1])*60+Number(match[2])):0;};
const weekdays=['一','二','三','四','五','六','日'];

export function ResourceLimitsSettings(){
 const {useState,useEffect}=React;
 const [config,setConfig]=useState(initial),[status,setStatus]=useState(null),[busy,setBusy]=useState(false),[error,setError]=useState(''),[message,setMessage]=useState('');
 async function load(signal){const value=await api('/settings/resource-limits',{signal});setConfig({...initial,...value.config});setStatus(value);}
 useEffect(()=>{const request=new AbortController();load(request.signal).catch(e=>{if(e.name!=='AbortError')setError(e.message);});return()=>request.abort();},[]);
 const field=(key,value)=>setConfig(previous=>({...previous,[key]:value}));
 async function save(e){e.preventDefault();setBusy(true);setError('');setMessage('');try{const value=await post('/settings/resource-limits',config);setConfig({...initial,...value.config});setStatus(previous=>({...previous,...value}));setMessage('已保存');}catch(e){setError(e.message);}finally{setBusy(false);}}
 async function toggle(){setBusy(true);setError('');try{const value=await post('/settings/resource-limits',{paused:!status?.gate?.paused});setStatus(previous=>({...previous,gate:value}));}catch(e){setError(e.message);}finally{setBusy(false);}}
 const paused=status?.gate?.paused||status?.config?.enabled===false;
 return <section className="m115-card"><div className="m115-heading"><h2>VPS 限制</h2>{status&&<span className={'m115-pill '+(paused?'error':'ready')}>{paused?'已暂停':'启用'}</span>}</div>
  {error&&<p className="m115-notice error" role="alert">{error}</p>}{message&&<p className="m115-notice" role="status">{message}</p>}
  <form className="m115-form" onSubmit={save}>
   <label className="m115-check"><input type="checkbox" checked={config.enabled} onChange={e=>field('enabled',e.target.checked)}/>允许 VPS 下载</label>
   <label>每月流量（GB）<input type="number" min="0" step="1" value={Math.round(Number(config.monthly_limit_bytes||0)/1073741824)} onChange={e=>field('monthly_limit_bytes',Math.max(0,Number(e.target.value||0))*1073741824)}/></label>
   <label>最低剩余空间（GB）<input type="number" min="0" step="1" value={Math.round(Number(config.disk_floor_bytes||0)/1073741824)} onChange={e=>field('disk_floor_bytes',Math.max(0,Number(e.target.value||0))*1073741824)}/></label>
   <label>下载限速（Mbps）<input type="number" min="0" step="1" value={Math.round(Number(config.bandwidth_limit_bps||0)*8/1000000)} onChange={e=>field('bandwidth_limit_bps',Math.max(0,Number(e.target.value||0))*1000000/8)}/></label>
   <label>并发下载<input type="number" min="1" max="8" step="1" value={config.max_concurrency} onChange={e=>field('max_concurrency',Math.max(1,Number(e.target.value||1)))}/></label>
   <label>每月重置日<input type="number" min="1" max="28" step="1" value={config.reset_day} onChange={e=>field('reset_day',Math.min(28,Math.max(1,Number(e.target.value||1))))}/></label>
   <label>重置时间<input type="time" value={clock(config.reset_minute)} onChange={e=>field('reset_minute',minutes(e.target.value))}/></label>
   <label>时区<input value={config.timezone} onChange={e=>field('timezone',e.target.value)} maxLength="64" placeholder="UTC+08:00" required/></label>
   <details><summary>下载时段</summary><div className="m115-rule-grid"><label>开始<input type="time" value={clock(config.window_start)} onChange={e=>field('window_start',minutes(e.target.value))}/></label><label>结束<input type="time" value={clock(config.window_end)} onChange={e=>field('window_end',minutes(e.target.value))}/></label></div><fieldset><legend>星期</legend>{weekdays.map((day,index)=><label className="m115-check" key={day}><input type="checkbox" checked={config.window_days.includes(index)} onChange={e=>field('window_days',e.target.checked?[...new Set([...config.window_days,index])]:config.window_days.filter(value=>value!==index))}/>周{day}</label>)}</fieldset></details>
   <label className="m115-check"><input type="checkbox" checked={config.ffprobe_enabled} disabled={!config.ffprobe_enabled&&!status?.ffprobe?.available} onChange={e=>field('ffprobe_enabled',e.target.checked)}/>启用媒体检测</label>
   {status?.ffprobe?.available===false&&<span className="muted">FFprobe 不可用</span>}
   <div className="m115-actions"><button className="primary-button" disabled={busy}>保存</button><button type="button" className="secondary-button" disabled={busy} onClick={toggle}>{status?.gate?.paused?'恢复 VPS':'暂停 VPS'}</button></div>
  </form>
  {status?.usage&&<dl className="m115-status"><div><dt>本周期</dt><dd>{status.usage.period}</dd></div>{Object.entries(status.usage).filter(([key])=>key!=='period'&&key!=='total').map(([key,value])=><div key={key}><dt>{labels[key]||key}</dt><dd>{pretty(value)}</dd></div>)}</dl>}
 </section>;
}
