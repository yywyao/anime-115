import * as React from 'react';
import {api,post} from './api.js';
import {Notice} from './ui.jsx';
import {ReleaseInfo} from './tracking.jsx';

export function MagnetImportForm({onCreated}){
 const {useState,useEffect}=React;
 const [text,setText]=useState(''),[parsed,setParsed]=useState(false),[plan,setPlan]=useState(null),[selected,setSelected]=useState(null);
 const [bindings,setBindings]=useState({}),[destination,setDestination]=useState('cloud'),[revision,setRevision]=useState(0);
 const [queries,setQueries]=useState({}),[results,setResults]=useState({}),[busy,setBusy]=useState(false),[error,setError]=useState(''),[message,setMessage]=useState(''),[pendingRevision,setPendingRevision]=useState(0);
 const body=()=>({text,bindings,destination,...(selected===null?{}:{selected:[...selected]})});
 useEffect(()=>{
  if(!parsed)return;const controller=new AbortController();let active=true;setBusy(true);setError('');
  const timer=setTimeout(async()=>{try{const result=await api('/transfers/import',{method:'POST',body:JSON.stringify(body()),signal:controller.signal});if(active)setPlan(result);}
   catch(e){if(active&&e.name!=='AbortError'){setError(e.message);setPlan(null);}}finally{if(active)setBusy(false);}},180);
  return()=>{active=false;clearTimeout(timer);controller.abort();};
 },[parsed,bindings,destination,selected,revision]);
 const groups=Object.values((plan?.items||[]).reduce((groups,item)=>{const key=item.group_key;(groups[key]??={key,title:item.series_label,name:item.release.group||'未标注字幕组',items:[]}).items.push(item);return groups;},{}));
 const checked=new Set((plan?.items||[]).filter(item=>item.selected).map(item=>item.infohash));
 function toggle(items){const next=new Set(selected===null?checked:selected),all=items.filter(item=>!item.reason).every(item=>next.has(item.infohash));for(const item of items){if(item.reason)continue;all?next.delete(item.infohash):next.add(item.infohash);}setSelected(next);}
 async function search(group){setError('');try{const result=await api('/subscriptions/search?q='+encodeURIComponent(queries[group.key]??group.title));setResults(old=>({...old,[group.key]:result.results.filter(work=>work.id&&!work.needs_season)}));}catch(e){setError(e.message);}}
 async function submit(){if(!plan||busy)return;setBusy(true);setError('');try{const result=await post('/transfers/import',{...body(),digest:plan.digest});setMessage((destination==='cloud'?'已提交转存 ':'已加入 VPS 下载队列 ')+result.tasks.length+' 项'+(result.pending?.length?' · 已保存待确认 '+result.pending.length+' 项':'')+(result.merged?' · 合并 '+result.merged+' 项':''));setPendingRevision(v=>v+1);if(result.failed?.length){setError('有 '+result.failed.length+' 项未完成');setSelected(new Set(result.failed.map(item=>item.infohash)));setRevision(v=>v+1);}else{setParsed(false);setPlan(null);setText('');setBindings({});setSelected(null);}onCreated?.();}catch(e){setError(e.message);setRevision(v=>v+1);}finally{setBusy(false);}}
 return <div className="m115-form m115-manual">
  <label>磁力链接<textarea aria-label="磁力链接" rows="4" maxLength="60000" value={text} onChange={e=>{setText(e.target.value);setParsed(false);setPlan(null);setSelected(null);setBindings({});setMessage('');}} placeholder="粘贴一个或多个 magnet 链接"/></label>
  <div className="m115-actions"><button type="button" className="secondary-button" disabled={busy||!text.trim()} onClick={()=>{setParsed(true);setRevision(v=>v+1);}}>读取链接</button></div>
  {error&&<Notice error={error}/>} {message&&<Notice>{message}</Notice>}
  {plan&&<>
   <div className="m115-destination-tabs" role="group" aria-label="磁力保存位置">{[['cloud','转存至 115'],['vps','下载到 VPS']].map(([key,name])=><button type="button" key={key} aria-pressed={destination===key} disabled={busy} onClick={()=>setDestination(key)}>{name}</button>)}</div>
   <div className="m115-inventory-summary"><span>{plan.items.length} 个资源 · {groups.length} 组</span>{plan.duplicates>0&&<span>已合并重复链接 {plan.duplicates} 个</span>}</div>
   {groups.map(group=><section className="m115-magnet-group" key={group.key}>
    <div className="m115-resource-group-heading"><h3>{group.title}<small>{group.name} · {group.items.length} 项</small></h3><button className="secondary-button" disabled={busy} onClick={()=>toggle(group.items)}>{group.items.filter(item=>!item.reason).every(item=>checked.has(item.infohash))?'取消全选':'全选'}</button></div>
    <details className="m115-magnet-binding" onToggle={e=>{if(e.currentTarget.open&&!results[group.key])search(group);}}><summary>{bindings[group.key]?'已关联动漫':'关联动漫'}</summary>
     <div className="m115-search"><input aria-label={'搜索 '+group.title} value={queries[group.key]??group.title} onChange={e=>setQueries({...queries,[group.key]:e.target.value})}/><button className="secondary-button" onClick={()=>search(group)}>搜索</button></div>
     <select aria-label={'作品 '+group.key} value={bindings[group.key]||''} onChange={e=>{const next={...bindings};e.target.value?next[group.key]=e.target.value:delete next[group.key];setBindings(next);}}><option value="">未关联作品</option>{(results[group.key]||[]).map(work=><option key={work.id} value={work.id}>{work.homeTitle||work.title}{work.year?' · '+work.year:''}</option>)}</select>
    </details>
    {group.items.map(item=><label className="m115-magnet-row" key={item.infohash}><input type="checkbox" disabled={busy||!!item.reason} checked={checked.has(item.infohash)} onChange={()=>toggle([item])}/><span><strong>{item.title}</strong><ReleaseInfo release={item.release}/><small>{item.reason||(item.review_reason?'待确认：'+item.review_reason:(item.release.episodes.length?'第 '+item.release.episodes.join('、')+' 集':'集号未确认'))}</small></span></label>)}
   </section>)}
   {plan.invalid.map(item=><Notice key={item.index} error={'第 '+item.index+' 个链接：'+item.reason}/>)}
   {!plan.connection_ready&&plan.ready_count>0&&<Notice>请先在设置中连接 115；待确认资源可单独保存</Notice>}
   {plan.pending_count>0&&<Notice>未确认作品或季集的资源会先保存到待确认区，不会自动转存或入库。</Notice>}
   <button className="primary-button" disabled={busy||!plan.selected_count||(!plan.connection_ready&&plan.ready_count>0)} onClick={submit}>{busy?'处理中…':(plan.ready_count?(destination==='cloud'?'转存至 115':'下载到 VPS'):'保存待确认')+'（'+plan.selected_count+'）'}</button>
  </>}
  <PendingImportReview revision={pendingRevision} onSubmitted={onCreated}/>
 </div>;
}

function PendingImportReview({revision,onSubmitted}){
 const [items,setItems]=React.useState([]),[count,setCount]=React.useState(0),[hasMore,setHasMore]=React.useState(false),[error,setError]=React.useState('');
 const refresh=React.useCallback(async()=>{try{const data=await api('/transfers/pending');setItems(data.items||[]);setCount(data.count||0);setHasMore(Boolean(data.has_more));setError('');}catch(e){setError(e.message);}},[]);
 React.useEffect(()=>{void refresh();},[revision,refresh]);
 return <details className="m115-magnet-binding"><summary>待确认入库区{count>0?'（'+count+'）':''}</summary>
  <p>先核对作品、季度与集号，再确认提交。候选只供比对，不会自动关联。</p>
  <button type="button" className="secondary-button" onClick={refresh}>刷新待确认列表</button>
  {hasMore&&<p>先显示最早的 {items.length} 项，处理后会继续显示后续资源。</p>}
  {error&&<Notice error={error}/>}{items.length===0&&!error&&<p>暂无待确认资源</p>}
  {items.map(item=><PendingReviewRow key={item.id} item={item} refresh={refresh} onSubmitted={onSubmitted}/>)}
 </details>;
}

function PendingReviewRow({item,refresh,onSubmitted}){
 const [workId,setWorkId]=React.useState(item.confirmation?.work_id||''),[season,setSeason]=React.useState(String(item.confirmation?.season??item.release?.season??''));
 const [episodes,setEpisodes]=React.useState((item.confirmation?.episodes||item.release?.episodes||[]).join(','));
 const [magnet,setMagnet]=React.useState('');
 const [query,setQuery]=React.useState(''),[works,setWorks]=React.useState([]),[plan,setPlan]=React.useState(null),[busy,setBusy]=React.useState(false),[error,setError]=React.useState(''),[message,setMessage]=React.useState('');
 const path='/transfers/pending/'+item.id;
 const state={REVIEW:'待核对',CONFIRMED:'已确认，待提交',SUBMITTED:'已提交'}[item.status]||item.status;
 async function action(kind,body={}){
  setBusy(true);setError('');setMessage('');
  try{const result=await post(path+'/'+kind,body);if(kind==='plan')setPlan(result);else{setPlan(null);await refresh();}
   if(kind==='confirm')setMessage('关联已确认，尚未提交。请核对库存后提交。');
   if(kind==='candidates')setMessage('候选已进入后台查询队列，稍后刷新查看。');
   if(kind==='submit'){setMessage(result.already_submitted?'该资源此前已提交':result.tasks?.length?'已提交 '+result.tasks.length+' 项':'未新增任务：库存或处理状态已变化');onSubmitted?.();}
  }catch(e){setError(e.message);if(kind==='submit')setPlan(null);}finally{setBusy(false);}
 }
 async function search(){setBusy(true);setError('');try{const result=await api('/subscriptions/search?q='+encodeURIComponent(query));setWorks((result.results||[]).filter(work=>work.id&&!work.needs_season));}catch(e){setError(e.message);}finally{setBusy(false);}}
 function confirm(){
  const tokens=episodes.trim().split(/[\s,，、]+/).filter(Boolean);
  if(!/^\d{1,2}$/.test(season)||!tokens.length||tokens.some(value=>!/^\d{1,4}$/.test(value))){setError('请填写季号和明确集号，多个集号用逗号分隔');return;}
  void action('confirm',{version:item.version,work_id:workId,season:Number(season),episodes:tokens.map(Number),...(magnet.trim()?{magnet:magnet.trim()}:{})});
 }
 return <section className="m115-magnet-group">
  <h3 className="break-all">{item.title}</h3><p>{state} · {item.destination==='vps'?'VPS':'115'}</p><ReleaseInfo release={item.release}/>
  <p>{item.reason}</p>
  {item.status!=='SUBMITTED'&&<>
   <details><summary>比对候选</summary>
    <button type="button" className="secondary-button" disabled={busy} onClick={()=>action('candidates')}>后台查询候选</button>
    <p>{item.candidate_state==='local_only'?'当前为本地目录候选':item.candidate_state==='retry'?'来源暂不可用，等待重试':item.candidate_state==='scheduled'?'等待后台查询':'候选已更新'}</p>
    {(item.candidates||[]).map((candidate,index)=><p key={index}>{candidate.work_id?<button type="button" className="secondary-button" onClick={()=>{setWorkId(candidate.work_id);if(candidate.season!==null)setSeason(String(candidate.season));setPlan(null);}}>{candidate.title}{candidate.season!==null?' · S'+candidate.season:''}</button>:<a href={candidate.url} target="_blank" rel="noreferrer">{candidate.title} · {candidate.date} · TMDB</a>}</p>)}
   </details>
   <div className="m115-search"><input aria-label={'查找待确认作品 '+item.title} placeholder="搜索作品" value={query} onChange={e=>setQuery(e.target.value)}/><button type="button" className="secondary-button" disabled={busy||!query.trim()} onClick={search}>搜索</button></div>
   <label>作品<select value={workId} onChange={e=>{setWorkId(e.target.value);setPlan(null);}}><option value="">请选择作品</option>{workId&&!works.some(work=>work.id===workId)&&<option value={workId}>{item.candidates?.find(candidate=>candidate.work_id===workId)?.title||workId}</option>}{works.map(work=><option key={work.id} value={work.id}>{work.homeTitle||work.title}{work.year?' · '+work.year:''}</option>)}</select></label>
   <label>季号<input type="number" min="0" max="99" value={season} onChange={e=>{setSeason(e.target.value);setPlan(null);}}/></label>
   <label>集号<input value={episodes} placeholder="例如 1,2,3" onChange={e=>{setEpisodes(e.target.value);setPlan(null);}}/></label>
   {item.requires_magnet&&<label>磁力链接（此 RSS 项未提供）<input value={magnet} onChange={e=>{setMagnet(e.target.value);setPlan(null);}} placeholder="核对原始来源后粘贴 magnet 链接"/></label>}
   <button type="button" className="secondary-button" disabled={busy||!workId} onClick={confirm}>确认关联与季集</button>
   {item.status==='CONFIRMED'&&<button type="button" className="secondary-button" disabled={busy} onClick={()=>action('plan')}>核对库存</button>}
   {plan&&<><p>可提交 {plan.ready_count} 项{plan.items?.find(row=>row.reason)?.reason?' · '+plan.items.find(row=>row.reason).reason:''}</p><button type="button" className="primary-button" disabled={busy||!plan.ready_count||!plan.connection_ready} onClick={()=>action('submit',{digest:plan.digest})}>{item.destination==='vps'?'确认下载到 VPS':'确认转存至 115'}</button></>}
  </>}
  {error&&<Notice error={error}/>} {message&&<Notice>{message}</Notice>}
 </section>;
}
