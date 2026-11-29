import {subtitleVersions,resolutions} from './release-selection.js';

const codecs={h264:'H.264',h265:'H.265',av1:'AV1',vp9:'VP9',unknown:'未标注'};
const modes={external:'外挂',soft:'内封',hard:'内嵌',unknown:'未标注'};
const profiles={bluray:'蓝光',web:'WEB',broadcast:'电视录制',unknown:'未标注'};

function OrderedChoice({label,options,value,onChange}){
 const choices=value||[];
 function move(index,step){
  const next=choices.slice();
  [next[index],next[index+step]]=[next[index+step],next[index]];
  onChange(next);
 }
 return <fieldset className="m115-group-picker">
  <legend>{label}</legend>
  <select aria-label={'添加'+label} value="" onChange={e=>onChange([...choices,e.target.value])}>
   <option value="" disabled>添加</option>
   {Object.entries(options).filter(([key])=>!choices.includes(key)).map(([key,text])=><option key={key} value={key}>{text}</option>)}
  </select>
  {!!choices.length&&<ol className="m115-group-order">{choices.map((id,index)=><li key={id}>
   <span>{options[id]||id}</span>
   <button type="button" aria-label={'上移 '+(options[id]||id)} disabled={!index} onClick={()=>move(index,-1)}>↑</button>
   <button type="button" aria-label={'下移 '+(options[id]||id)} disabled={index===choices.length-1} onClick={()=>move(index,1)}>↓</button>
   <button type="button" aria-label={'移除 '+(options[id]||id)} onClick={()=>onChange(choices.filter(item=>item!==id))}>×</button>
  </li>)}</ol>}
 </fieldset>;
}

export function RulesPreferences({value,onChange,groups=[],allGroups=[]}){
 const set=(key,next)=>onChange({...value,[key]:next});
 const target=value.quality_target||{};
 const weights=value.quality_weights||{};
 const setTarget=(key,next)=>{
  const nextTarget={...target};
  if(!next)delete nextTarget[key]; else nextTarget[key]=next;
  set('quality_target',nextTarget);
 };
 const setWeight=(key,next)=>{
  const nextWeights={...weights};
  if(next==='')delete nextWeights[key]; else nextWeights[key]=Math.max(0,Math.min(100,Number(next)||0));
  set('quality_weights',nextWeights);
 };
 const groupNames=Object.fromEntries([...allGroups,...groups].map(x=>[String(x.id),x.name]));
 return <div className="m115-rules">
  {[['codecs','允许的视频编码',codecs],['subtitle_modes','允许的字幕类型',modes]].map(([key,label,options])=>
   <fieldset className="m115-choices" key={key}><legend>{label}</legend>
    <button type="button" aria-pressed={!value[key]?.length} onClick={()=>set(key,[])}>不限</button>
    {Object.entries(options).map(([id,name])=><label key={id}><input type="checkbox" checked={value[key]?.includes(id)||false}
     onChange={e=>set(key,e.target.checked?[...(value[key]||[]),id]:value[key].filter(v=>v!==id))}/>{name}</label>)}
   </fieldset>
  )}
  <details>
   <summary>优先级</summary>
   <div className="m115-rule-grid">
    {[['group_priority','字幕组',groupNames],['version_priority','字幕语言',subtitleVersions],
      ['subtitle_priority','字幕类型',modes],['resolution_priority','分辨率',resolutions],
      ['codec_priority','视频编码',codecs],['source_priority','资源版本',profiles]].map(([key,label,options])=>
     <OrderedChoice key={key} label={label} options={options} value={value[key]} onChange={next=>set(key,next)}/>)}
   </div>
  </details>
  <details>
   <summary>质量</summary>
   <div className="m115-rule-grid m115-quality-target">
    <label>最低分<input type="number" min="0" max="1400" step="1" value={value.quality_min_score||0}
      onChange={e=>set('quality_min_score',Math.max(0,Math.min(1400,Number(e.target.value)||0)))}/></label>
    <label>分辨率<select value={target.resolution||''} onChange={e=>setTarget('resolution',e.target.value)}>
     <option value="">不限</option><option value="2160p">2160p</option><option value="1080p">1080p</option><option value="720p">720p</option><option value="480p">480p</option>
    </select></label>
    <label>编码<select value={target.codec||''} onChange={e=>setTarget('codec',e.target.value)}>
     <option value="">不限</option>{Object.entries(codecs).filter(([id])=>id!=='unknown').map(([id,name])=><option key={id} value={id}>{name}</option>)}
    </select></label>
    <label>资源<select value={target.profile||''} onChange={e=>setTarget('profile',e.target.value)}>
     <option value="">不限</option>{Object.entries(profiles).filter(([id])=>id!=='unknown').map(([id,name])=><option key={id} value={id}>{name}</option>)}
    </select></label>
    <label>分辨率权重<input type="number" min="0" max="100" value={weights.resolution??''} placeholder="100" onChange={e=>setWeight('resolution',e.target.value)}/></label>
    <label>编码权重<input type="number" min="0" max="100" value={weights.codec??''} placeholder="10" onChange={e=>setWeight('codec',e.target.value)}/></label>
    <label>资源权重<input type="number" min="0" max="100" value={weights.profile??''} placeholder="5" onChange={e=>setWeight('profile',e.target.value)}/></label>
    <label>字幕类型权重<input type="number" min="0" max="100" value={weights.subtitle_mode??''} placeholder="1" onChange={e=>setWeight('subtitle_mode',e.target.value)}/></label>
   </div>
  </details>
  <label className="m115-checkbox"><input type="checkbox" checked={!!value.auto_fill} onChange={e=>set('auto_fill',e.target.checked)}/>定期补缺集</label>
  <label className="m115-checkbox"><input type="checkbox" checked={!!value.auto_archive} onChange={e=>set('auto_archive',e.target.checked)}/>追齐完结季度后归档</label>
  <label className="m115-checkbox"><input type="checkbox" checked={!!value.revision_upgrade} onChange={e=>set('revision_upgrade',e.target.checked)}/>自动升级版本</label>
 </div>;
}
