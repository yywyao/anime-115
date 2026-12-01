// Seanime v3.10.5 torrent-search drawer, container and preview item (GPL-3.0).
// Anime115 adaptation for manual resource selection and acquisition.
import React from 'react'
import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArtworkImage } from '../artwork'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import { Drawer } from '@/components/ui/drawer'
import { Select } from '@/components/ui/select'
import { TextInput } from '@/components/ui/text-input'
import { Badge } from '@/components/ui/badge'
import { LuFilm, LuSearch } from 'react-icons/lu'
import { api, post } from './api.js'
import { localAccountQueryFn } from '../local-account.js'
import { Notice, displayTitle } from './ui.jsx'
import { FollowModal, ReleaseInfo, useFollowing } from './tracking.jsx'
import { releaseId, codecs, matchesRelease, resolutions, subtitleModes, subtitleVersions, keepVisibleSelection,
    resourceEpisodes, resourceInventoryState, selectedEpisodes, toggleGroupSelection } from './release-selection.js'

const providers = { all: '全部来源', mikan: '蜜柑计划', garden: 'Anime Garden' }
const targets = { cloud: '转存至 115', vps: '下载到 VPS', strm: 'STRM 入库' }
const locations = { cloud: '115', vps: 'VPS', strm: 'STRM' }
const states = { owned: '已有', partial: '部分已有', pending: '处理中' }
const options = object => Object.entries(object).map(([value,label])=>({value,label}))
const empty = { group_ids:[], resolutions:[], versions:[], codecs:[], subtitle_modes:[], quality_min_score:0 }
function lookup(path,{signal,...options}={}) {
    const controller=new AbortController()
    const cancel=()=>controller.abort()
    if(signal?.aborted)cancel()
    signal?.addEventListener('abort',cancel,{once:true})
    const timer=window.setTimeout(()=>controller.abort(new DOMException('请求超时','TimeoutError')),12000)
    return api(path,{...options,signal:controller.signal}).finally(()=>{
        window.clearTimeout(timer);signal?.removeEventListener('abort',cancel)
    })
}
const sorters = {
    quality: row=>row.quality_score, seeders:row=>row.seeders, size:row=>row.size_bytes,
    date:row=>Date.parse(row.pubDate), resolution:row=>Number.parseInt(row.release?.resolution,10),
}

function Filter({label, selected, choices, change}) {
    return <details className="space-y-2">
        <summary className="cursor-pointer py-1 text-sm">{label} · {selected.length?selected.map(value=>choices[value]).join('、'):'不限'}</summary>
        <div className="flex flex-wrap gap-x-3 gap-y-2" role="group" aria-label={label}>
            {options(choices).map(({value,label})=><Checkbox key={value} label={label} size="sm" value={selected.includes(value)}
                onValueChange={on=>change(on?[...selected,value]:selected.filter(item=>item!==value))} />)}
            {!!selected.length&&<Button intent="gray-basic" size="xs" onClick={()=>change([])}>重置</Button>}
        </div>
    </details>
}

function Size({item}) {
    if(item.size_bytes>0) return <span>{(item.size_bytes/1048576).toFixed(1)} MiB</span>
    return item.size?<span>{item.size}</span>:null
}

/** @param {{work:any,close:()=>void,initialDestination?:string,initialEpisode?:number,episodeInfo?:any}} props */
export function ResourceModal({work,close,initialDestination='cloud',initialEpisode,episodeInfo}) {
    const client=useQueryClient()
    const ident=String(work.canonical_id||work.id||work.mikan_id||work.bangumiId||'')
    const hasMikan=/^\d+$/.test(String(work.mikan_id||work.mikanBangumiId||''))
    const [source,setSource]=React.useState(hasMikan?'mikan':'garden')
    const [group,setGroup]=React.useState('')
    const [page,setPage]=React.useState(1)
    const [keyword,setKeyword]=React.useState('')
    const [term,setTerm]=React.useState('')
    const [packageType,setPackageType]=React.useState('all')
    const [episode,setEpisode]=React.useState(initialEpisode||'')
    const [filters,setFilters]=React.useState(empty)
    const [selected,setSelected]=React.useState(()=>new Set())
    const [sort,setSort]=React.useState('quality')
    const [follow,setFollow]=React.useState(null)
    const [busy,setBusy]=React.useState('')
    const [error,setError]=React.useState('')
    const [message,setMessage]=React.useState('')
    const [mobileFilters,setMobileFilters]=React.useState(false)
    const [refreshing,setRefreshing]=React.useState('')
    const locked=Number.isInteger(initialEpisode)&&initialEpisode>0
    const scope=locked?{episode:initialEpisode,
        ...(Number.isInteger(episodeInfo?.season_number)?{season:episodeInfo.season_number}:{}),
        ...(episodeInfo?.bangumi_episode_id?{episode_id:episodeInfo.bangumi_episode_id}:{})}:{}
    const user=useQuery({queryKey:['local-account'],enabled:false,queryFn:localAccountQueryFn}).data?.user
    const subscriptions=useFollowing(user?.id||'anonymous')
    const invoker=React.useRef(document.activeElement)
    React.useEffect(()=>()=>queueMicrotask(()=>{if(invoker.current?.isConnected)invoker.current.focus()}),[])
    const resourceKey=['resource-search',user?.id,ident,source,group,page,term,scope.episode,scope.season,scope.episode_id]
    const resourceParams=new URLSearchParams({work_id:ident,source,group,page:String(page),q:term,...scope})
    const resource=useQuery({queryKey:resourceKey,staleTime:60000,placeholderData:keepPreviousData,retry:false,
        queryFn:({signal})=>lookup('/resource-search?'+resourceParams,{signal})})
    const inventoryKey=['resource-inventory',user?.id,ident,scope.episode,scope.season,scope.episode_id]
    const inventoryParams=new URLSearchParams({work_id:ident,...scope})
    const inventory=useQuery({queryKey:inventoryKey,staleTime:25000,retry:false,enabled:!!user,
        queryFn:({signal})=>lookup('/resource-inventory?'+inventoryParams,{signal})})
    const report=inventory.data
    const login=resource.error?.status===401 || inventory.error?.status===401
    const rows=resource.data?.items||[]
    function visible(values, pack, episodeNumber) {
        return rows.filter(item=>matchesRelease(item,item.release?.group_id||'',values)
            && (pack==='all'||Boolean(item.release?.batch)===(pack==='batch'))
            && (locked || !episodeNumber || item.release?.episodes?.includes(Number(episodeNumber))))
    }
    const items=visible(filters,packageType,episode)
    const compare=sorters[sort] || sorters.quality
    items.sort((a,b)=>(Number.isFinite(compare(b))?compare(b):-1)-(Number.isFinite(compare(a))?compare(a):-1))
    const selectable=item=>!item.episode_review_required&&Boolean(releaseId(item))
    const selectableItems=items.filter(selectable)
    const chosen=selectableItems.filter(item=>selected.has(releaseId(item)))
    const count=selectedEpisodes(chosen)
    const unknown=chosen.filter(item=>!resourceEpisodes(item).length).length
    const groups=new Map()
    for(const item of items){
        const id=String(item.release?.group_id||'')
        if(!groups.has(id))groups.set(id,{id,name:item.release?.group||'未标注字幕组',provider:item.provider,items:[]})
        groups.get(id).items.push(item)
    }
    const groupOptions=Object.fromEntries(rows.filter(item=>item.release?.group_id)
        .map(item=>[String(item.release.group_id),item.release.group||'未标注字幕组']))
    const all=selectableItems.length>0 && chosen.length===selectableItems.length
    const changing=resource.isPlaceholderData||refreshing==='resources'||!!busy
    const title=displayTitle(work,'home')

    function clearSelection() {setSelected(new Set());setError('');setMessage('')}
    const identity=selectableItems.map(releaseId).join(',')
    React.useEffect(()=>{if(!resource.isPlaceholderData)setSelected(previous=>keepVisibleSelection(previous,selectableItems))},
        [identity,resource.isPlaceholderData])

    function applyFilter(values,pack,number) {
        setFilters(values);setPackageType(pack);setEpisode(number);setError('');setMessage('')
        setSelected(previous=>keepVisibleSelection(previous,visible(values,pack,number).filter(selectable)))
    }
    function changeFilter(key,value) {applyFilter({...filters,[key]:value},packageType,episode)}
    function changeQuery(value) {setTerm(value);setPage(1);clearSelection()}
    function changeSource(value) {setSource(value);setGroup('');setPage(1);setFilters(previous=>({...previous,group_ids:[]}));clearSelection()}
    function toggle(items) {setSelected(previous=>toggleGroupSelection(previous,items.filter(selectable)))}
    function actionable(item,target) {
        return !resourceInventoryState(item,report,target)
    }
    async function submit(destination) {
        if(changing||!chosen.some(item=>actionable(item,destination)))return
        const release_ids=chosen.map(releaseId).filter(Boolean)
        setError('');setMessage('');setBusy(destination)
        try {
            const result=await post('/resource-acquisitions',{work_id:ident,provider:source,page,query:term,group,destination,release_ids,...scope})
            setSelected(new Set());setMessage(`已提交 ${result.tasks?.length||0} 项${result.skipped?.length?' · 已跳过 '+result.skipped.length+' 项':''}`)
            void client.invalidateQueries({queryKey:inventoryKey,exact:true})
            void client.invalidateQueries({queryKey:['catalogue','inventory']})
        } catch(e) {setError(e.message)} finally {setBusy('')}
    }
    async function refresh(kind) {
        setRefreshing(kind);setError('')
        try {
            const key=kind==='resources'?resourceKey:inventoryKey
            await client.cancelQueries({queryKey:key,exact:true})
            const result=kind==='resources'?await lookup('/resource-search?'+resourceParams+'&refresh=1'):
                await lookup('/resource-inventory',{method:'POST',body:JSON.stringify({work_id:ident,...scope})})
            client.setQueryData(key,result)
        } catch(e) {setError(e.message)} finally {setRefreshing('')}
    }
    function followTarget(resultGroup) {
        const provider=resultGroup?.provider || (source==='garden'||source==='all'&&!hasMikan?'garden':'mikan')
        const groupId=String(resultGroup?.id||group||'0')
        const existing=subscriptions.find(sub=>(String(sub.work_id)===ident||!!report?.scope_key&&sub.scope_key===report.scope_key) &&
            (sub.providers||[]).includes(provider) &&
            String(sub.subgroup_id||'0')===(groupId.startsWith('garden:')?'0':groupId))
        return {provider,groupId,existing}
    }
    if(follow)return <FollowModal work={work} subscription={follow.existing} initialGroups={follow.groupId==='0'?[]:[follow.groupId]}
        sourceGroupId={follow.groupId.startsWith('garden:')?'0':follow.groupId} initialProvider={follow.provider}
        initialRules={{...filters,storage_target:initialDestination,download_to_vps:initialDestination==='vps'}} close={()=>setFollow(null)} onSaved={()=>setFollow(null)} />
    const mainFollow=followTarget()
    const footer=<div className="flex w-full flex-wrap items-center justify-between gap-2 pb-[env(safe-area-inset-bottom)]">
        <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm" role="status" aria-atomic="true" data-selected-count>已选 {count} 集{unknown>0&&` · ${unknown} 项集数待确认`}</span>
            <Button size="sm" intent="gray-basic" disabled={login} onClick={()=>setFollow(mainFollow)}>{mainFollow.existing?'管理追番':'追番'}</Button>
            <Button size="sm" intent="gray-basic" onClick={()=>{close();location.assign('/requests')}}>任务</Button>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
            {options(targets).map(({value,label})=><Button key={value} size="sm" intent={value===initialDestination?'primary':'gray-outline'}
                disabled={changing||login||!chosen.some(item=>actionable(item,value))||(value==='strm'&&report?.strm_enabled===false)}
                loading={busy===value} onClick={()=>submit(value)}>{label}</Button>)}
        </div>
    </div>
    return <Drawer open side="bottom" size="full" title={episode?`${title} · 第 ${episode} 集`:title}
        onOpenChange={open=>!open&&close()} onCloseAutoFocus={event=>{event.preventDefault();invoker.current?.focus()}}
        contentClass="mx-auto !top-auto !bottom-0 flex !h-[95dvh] max-w-[1550px] flex-col !overflow-hidden rounded-t-2xl p-4 md:p-6"
        footer={footer} footerClass="shrink-0" data-torrent-search-drawer>
        {login?<Notice error="请先登录"><Button onClick={()=>location.assign('/login?next='+encodeURIComponent(location.pathname))}>登录</Button></Notice>:
        <div className="grid min-h-0 flex-1 gap-4 overflow-y-auto overscroll-contain md:grid-cols-[minmax(215px,290px)_minmax(0,1fr)] md:overflow-hidden" data-torrent-search-drawer-content data-vaul-no-drag>
            <aside className="min-w-0 space-y-3 rounded-xl border p-3 md:overflow-y-auto" aria-label="搜索条件">
                {!!episodeInfo&&<div className="relative aspect-video overflow-hidden rounded-lg bg-[--subtle]/30">
                    <LuFilm className="absolute left-1/2 top-1/2 size-6 -translate-x-1/2 -translate-y-1/2 text-[--muted]" aria-hidden />
                    <ArtworkImage candidates={[episodeInfo?.still_candidates, episodeInfo?.still_url, episodeInfo?.still]} alt="" fill className="object-cover" />
                </div>}
                {episodeInfo?.title_zh && <strong className="block text-sm">{episodeInfo.title_zh}</strong>}
                {episodeInfo?.runtime&&<p className="text-xs text-[--muted]">{episodeInfo.runtime} 分钟</p>}
                <div className="flex items-end gap-2">
                    <Select label="资源来源" value={source} options={options(providers)} onValueChange={changeSource} />
                    <Button size="sm" className="md:hidden" intent="gray-outline" onClick={()=>setMobileFilters(!mobileFilters)} aria-expanded={mobileFilters}>筛选</Button>
                </div>
                <div className={(mobileFilters?'':'hidden md:block ')+'space-y-3'}>
                    <Filter label="分辨率" selected={filters.resolutions} choices={resolutions} change={value=>changeFilter('resolutions',value)} />
                    <Filter label="字幕版本" selected={filters.versions} choices={subtitleVersions} change={value=>changeFilter('versions',value)} />
                    {Object.keys(groupOptions).length>0&&<Filter label="字幕组" selected={filters.group_ids} choices={groupOptions} change={value=>changeFilter('group_ids',value)} />}
                    <details className="space-y-2"><summary className="cursor-pointer text-sm">更多筛选</summary>
                        <TextInput label="集数" type="number" min={1} max={9999} value={episode} disabled={locked} onChange={event=>applyFilter(filters,packageType,event.target.value)} />
                        <Select label="合集" value={packageType} options={options({all:'不限',batch:'仅合集',single:'仅单集'})} onValueChange={value=>applyFilter(filters,value,episode)} />
                        <Filter label="编码" selected={filters.codecs} choices={codecs} change={value=>changeFilter('codecs',value)} />
                        <Filter label="字幕类型" selected={filters.subtitle_modes} choices={subtitleModes} change={value=>changeFilter('subtitle_modes',value)} />
                        <TextInput label="最低质量分" type="number" min={0} max={1400} value={filters.quality_min_score} onChange={event=>changeFilter('quality_min_score',Number(event.target.value))} />
                    </details>
                    <details className="space-y-2"><summary className="cursor-pointer text-sm">资源搜索</summary>
                        <form onSubmit={event=>{event.preventDefault();changeQuery(keyword.trim())}} className="flex items-end gap-1.5">
                            <TextInput label="关键词" value={keyword} maxLength={120} onChange={event=>setKeyword(event.target.value)} />
                            <Button type="submit" size="sm" aria-label="搜索资源"><LuSearch aria-hidden /></Button>
                        </form>
                        {term&&<Button size="xs" intent="gray-basic" onClick={()=>{setKeyword('');changeQuery('')}}>清空关键词</Button>}
                        {source!=='garden'&&resource.data?.groups?.some(entry=>entry.more)&&<Select label="字幕组历史" value={group||'latest'}
                            options={[{value:'latest',label:'最新资源'},...resource.data.groups.filter(entry=>entry.more).map(entry=>({value:String(entry.id),label:entry.name}))]}
                            onValueChange={value=>{setGroup(value==='latest'?'':value);setPage(1);setFilters(previous=>({...previous,group_ids:[]}));clearSelection()}} />}
                    </details>
                </div>
            </aside>
            <section className="min-w-0 space-y-3 md:overflow-y-auto md:overscroll-contain" aria-label="搜索结果">
                <div className="flex flex-wrap items-center gap-2">
                    <strong>{items.length} 项 · 第 {page} 页</strong>
                    <Button size="sm" intent="gray-outline" aria-pressed={all} disabled={!selectableItems.length||changing} onClick={()=>toggle(items)}>{all?'取消全选':'全选本页'}</Button>
                    <Select aria-label="排序" value={sort} options={options({quality:'质量',...(items.some(item=>item.seeders!==undefined)?{seeders:'做种人数'}:{}),size:'大小',date:'日期',resolution:'分辨率'})} onValueChange={setSort} />
                    <Button size="sm" intent="gray-basic" loading={refreshing==='resources'} disabled={!!refreshing||!!busy} onClick={()=>refresh('resources')}>刷新资源</Button>
                </div>
                <div className="flex flex-wrap items-center gap-2 text-xs text-[--muted]" data-resource-inventory>
                    {report&&Object.entries(locations).map(([target,label])=>report.owned?.[target]?.length>0&&
                        <span key={target}>{label} 已有 {report.owned[target].length} 集</span>)}
                    {(inventory.isFetching||refreshing==='inventory')&&<span role="status">正在更新库存…</span>}
                    {(inventory.error||report?.error)&&<span role="status">{inventory.error?.message||report.error}</span>}
                    {report?.cache==='stale'&&<span>库存缓存</span>}
                    <Button size="xs" intent="gray-basic" disabled={!!refreshing||!!busy} onClick={()=>refresh('inventory')}>
                        {inventory.error||report?.error?'重试库存':'刷新库存'}</Button>
                </div>
                {error&&<Notice error={error} />}{message&&<Notice>{message}</Notice>}
                {resource.isFetching&&<p role="status" className="text-sm text-[--muted]">{resource.isPending?'正在加载资源…':'正在刷新资源…'}</p>}
                {resource.error&&<Notice error={resource.error.message} />}
                {Object.entries(resource.data?.status||{}).map(([provider,status])=><p key={provider} className="text-xs text-[--muted]">{providers[provider]} · {status}</p>)}
                <div className="space-y-4" data-resource-results>
                    {[...groups.values()].map(resultGroup=>{
                        const groupSelectable=resultGroup.items.filter(selectable)
                        const allGroup=groupSelectable.length>0&&groupSelectable.every(item=>selected.has(releaseId(item)))
                        const rule=followTarget(resultGroup)
                        return <section key={resultGroup.id} className="space-y-2" aria-label={resultGroup.name} data-resource-group={resultGroup.id}>
                            <div className="flex flex-wrap items-center gap-2">
                                <h3 className="mr-auto break-words text-sm font-semibold">{resultGroup.name}</h3>
                                <Button size="xs" intent="gray-outline" aria-pressed={allGroup} disabled={changing||!groupSelectable.length}
                                    onClick={()=>toggle(resultGroup.items)}>{allGroup?'取消此组':'全选此组'}</Button>
                                {resultGroup.id&&<Button size="xs" intent="gray-basic" onClick={()=>setFollow(rule)}>{rule.existing?'管理追番':'追番此组'}</Button>}
                            </div>
                            {resultGroup.items.map(item=>{
                                const id=releaseId(item)
                                return <Card className="p-0" key={id}>
                                    <label className="flex min-w-0 cursor-pointer items-start gap-3 p-3">
                                        <input type="checkbox" className="mt-1 size-4 shrink-0" aria-label={'选择 '+item.title} checked={selectable(item)&&selected.has(id)}
                                            disabled={changing||!selectable(item)} onChange={()=>toggle([item])} />
                                        <span className="min-w-0 flex-1 space-y-1"><strong className="block break-words text-sm">{item.title}</strong><ReleaseInfo release={item.release} />
                                            <span className="flex flex-wrap gap-2 text-xs text-[--muted]">
                                                {(item.sources||[]).map(name=><Badge key={name} size="sm" intent="gray">{providers[name]}</Badge>)}
                                                {item.episode_review_required&&<Badge size="sm" intent="gray">集号待核对</Badge>}
                                                {item===items[0]&&sort==='quality'&&items.length>1&&item.quality_score>0&&<Badge size="sm" intent="gray">最高质量</Badge>}
                                                {Number.isFinite(item.quality_score)&&<span>{item.quality_score} 分</span>}
                                                {item.seeders!==undefined&&<span>{item.seeders} 做种</span>}<Size item={item} />
                                                {item.pubDate&&<time>{item.pubDate.slice(0,10)}</time>}
                                                {Object.entries(locations).map(([target,label])=>{
                                                    const state=resourceInventoryState(item,report,target)
                                                    return state&&<Badge key={target} size="sm" intent={state==='owned'?'success':'gray'}>{label} {states[state]}</Badge>
                                                })}
                                            </span>
                                        </span>
                                    </label>
                                </Card>
                            })}
                        </section>
                    })}
                    {!items.length&&!resource.isPending&&!resource.error&&<p className="p-4 text-sm text-[--muted]">暂无匹配资源</p>}
                </div>
                {(page>1||resource.data?.more)&&<div className="flex justify-center gap-2"><Button size="sm" intent="gray-outline" disabled={page===1} onClick={()=>{setPage(page-1);clearSelection()}}>上一页</Button>
                    <Button size="sm" intent="gray-outline" disabled={!resource.data?.more} onClick={()=>{setPage(page+1);clearSelection()}}>下一页</Button></div>}
            </section>
        </div>}
    </Drawer>
}
