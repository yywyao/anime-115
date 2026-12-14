import * as React from 'react';
import {api,post} from './api.js';

export function ServiceSettings({service,onConnection}){
  const {useState,useEffect}=React;
  const name=service==='alist'?'AList':service==='openlist'?'OpenList':'Sonarr';
  const usesFileServiceCredentials=service==='alist'||service==='openlist';
  const [status,setStatus]=useState(null);
  const [mode,setMode]=useState('automatic');
  const [url,setUrl]=useState('');
  const [username,setUsername]=useState('admin');
  const [password,setPassword]=useState('');
  const [token,setToken]=useState('');
  const [error,setError]=useState('');
  const [loadError,setLoadError]=useState('');
  const [message,setMessage]=useState('');
  const [busy,setBusy]=useState(false);

  function apply(value){
    setLoadError('');
    setStatus(value);
    setMode(value.mode||'automatic');
    setUrl(value.url||'');
    setUsername(value.username||'admin');
  }

  useEffect(()=>{
    const controller=new AbortController();
    let initial=true,timer=null;
    async function load(){
      try{
        const value=await api('/settings/'+service,{signal:controller.signal});
        if(controller.signal.aborted)return;
        setLoadError('');
        if(initial){apply(value);initial=false;}
        else setStatus(value);
        if(value.ready===false&&value.managed&&value.mode==='automatic'&&value.selected!==false)
          timer=setTimeout(load,8000);
      }catch(e){
        if(e.name==='AbortError')return;
        setLoadError(e.message);
      }
    }
    load();
    return()=>{controller.abort();if(timer)clearTimeout(timer);};
  },[service]);

  async function save(event){
    event.preventDefault();
    setBusy(true);setError('');setMessage('');
    try{
      let body={mode};
      if(mode==='custom'){
        body.url=url.trim();
        if(usesFileServiceCredentials)Object.assign(body,{username:username.trim(),password,token:token.trim()});
        else Object.assign(body,{api_key:token.trim(),api_version:'auto'});
      }
      const value=await post('/settings/'+service,body);
      apply(value);setPassword('');setToken('');
      setMessage('已保存');
      if(value.connection)onConnection?.(value.connection);
    }catch(e){setError(e.message);}
    finally{setBusy(false);}
  }

  async function check(){
    setBusy(true);setError('');setMessage('');
    try{
      const value=await post('/settings/'+service,{check:true});
      setStatus(value);
      if(value.ready)setMessage('连接正常');
    }catch(e){setError(e.message);}
    finally{setBusy(false);}
  }

  return <section className="m115-card" aria-label={name+' 连接'}>
    <div className="m115-heading">
      <h2>{name}</h2>
      <span className={'m115-pill '+(status?.ready?'ready':'')}>
        {status===null?'检查中…':status.ready?'已连接':'未就绪'}
      </span>
    </div>
    <form className="m115-form" onSubmit={save}>
      <label>连接方式
        <select aria-label={name+' 连接方式'} value={mode} onChange={e=>{
          setMode(e.target.value);setError('');setMessage('');
        }}>
          <option value="automatic">自动</option>
          <option value="custom">自定义</option>
        </select>
      </label>
      {mode==='custom'&&<>
        <label>地址<input aria-label={name+' 地址'} type="url" value={url}
          onChange={e=>setUrl(e.target.value)} autoComplete="off" required/></label>
        {usesFileServiceCredentials&&<>
          <label>用户名<input aria-label={name+' 用户名'} value={username}
            onChange={e=>setUsername(e.target.value)} autoComplete="off" required/></label>
          <label>管理员密码<input aria-label={name+' 管理员密码'} type="password" value={password}
            onChange={e=>setPassword(e.target.value)} autoComplete="new-password"/></label>
        </>}
        <label>{usesFileServiceCredentials?'管理令牌':'API Key'}
          <input aria-label={name+(usesFileServiceCredentials?' 管理令牌':' API Key')} type="password" value={token}
            onChange={e=>setToken(e.target.value)} autoComplete="new-password"/>
        </label>
      </>}
      <div className="m115-actions">
        <button className="primary-button" disabled={busy||status===null}>
          {busy?'处理中…':mode==='automatic'?'使用自动配置':'保存'}
        </button>
        <button type="button" className="secondary-button" disabled={busy||status===null} onClick={check}>检查连接</button>
      </div>
    </form>
    {(error||loadError||status?.error)&&<p role="alert" className="m115-notice error">{error||loadError||status.error}</p>}
    {status&&(status.selected===false||status.mode==='custom')&&<p className="m115-notice">服务未启用自动检查，可手动检查连接</p>}
    {message&&<p role="status" className="m115-notice">{message}</p>}
  </section>;
}

export function StorageBackendSettings({onChange}){
  const {useState,useEffect}=React;
  const [value,setValue]=useState(null);
  const [backend,setBackend]=useState('alist');
  const [error,setError]=useState('');
  const [busy,setBusy]=useState(false);

  useEffect(()=>{
    const controller=new AbortController();
    api('/settings/storage-backend',{signal:controller.signal})
      .then(result=>{
        if(controller.signal.aborted)return;
        setValue(result);setBackend(result.backend||'alist');
      })
      .catch(e=>{if(e.name!=='AbortError')setError(e.message);});
    return()=>controller.abort();
  },[]);

  async function save(event){
    event.preventDefault();
    if(!value||backend===value.backend)return;
    setBusy(true);setError('');
    try{
      const result=await post('/settings/storage-backend',{backend});
      setValue(result);setBackend(result.backend||backend);onChange?.(result);
    }catch(e){setError(e.message);}
    finally{setBusy(false);}
  }

  return <section className="m115-card" aria-label="115 存储服务">
    <div className="m115-heading"><h2>115 存储服务</h2></div>
    <form className="m115-form" onSubmit={save}>
      <label>服务
        <select aria-label="115 存储服务" value={backend} disabled={!value||busy}
          onChange={e=>setBackend(e.target.value)}>
          <option value="alist">AList</option>
          <option value="openlist">OpenList</option>
        </select>
      </label>
      <div className="m115-actions">
        <button className="primary-button" disabled={!value||busy||backend===value.backend
          ||!value.can_switch}>
          {busy?'处理中…':'保存'}
        </button>
      </div>
    </form>
    {(!value?.can_switch&&value)&&<p className="m115-notice">请先解除 115 绑定并完成云转存任务</p>}
    {error&&<p role="alert" className="m115-notice error">{error}</p>}
  </section>;
}
