// Adapted for Anime115 from the Seanime v3.10.5 My Lists and entry editor UI (GPL-3.0).
import { Button, IconButton } from '@/components/ui/button'
import { Drawer } from '@/components/ui/drawer'
import { Modal } from '@/components/ui/modal'
import { Select } from '@/components/ui/select'
import { TextInput } from '@/components/ui/text-input'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import React from 'react'
import { LuPencil, LuPlus, LuCircleUser, LuSlidersHorizontal } from 'react-icons/lu'
import { api, post } from '../api.js'
import { localAccountQueryFn } from '../local-account.js'
import { useCatalogueCards } from '../browse-data'
import { MediaEntryCard } from '../discover/discover-trending'
import { FollowModal as FollowModalRaw, refreshFollows, useFollowing } from '../business/tracking.jsx'

const FollowModal = FollowModalRaw as any

type LocalUser = { id: number }
type Work = { id: string; title: string; backdrop?: string; genres?: string[]; year?: number; season?: string }
type Entry = { work_id: string; collected: boolean; subject_id?: string; state: number; rate: number; progress: number; tags: string[]; private: boolean; pending?: boolean; updated_at?: number }
type Account = { bound: boolean; username?: string; nickname?: string; avatar?: string; last_sync?: number }
const states = [
    { value: '1', label: '想看' }, { value: '3', label: '在看' }, { value: '2', label: '看过' },
    { value: '4', label: '搁置' }, { value: '5', label: '抛弃' },
]
const stateName = (value: number) => states.find(state => Number(state.value) === value)?.label
const listKey = (uid?: number) => ['collections', uid, 'list']

export function useLocalUser() {
    // App authentication owns this query. Disabled observers share its updates.
    return useQuery<{user: LocalUser | null}>({ queryKey: ['local-account'], enabled: false,
        queryFn: localAccountQueryFn }).data?.user
}

export function useCollectionList(uid?: number) {
    return useQuery({ queryKey: listKey(uid), enabled: uid !== undefined,
        queryFn: ({signal}) => api('/collections', {signal}) as Promise<{items: Entry[]}>, staleTime: 15000 })
}

export function useCollectionEntry(uid: number | undefined, workId: string, enabled = true) {
    return useQuery({ queryKey: ['collections',uid,'entry',workId], enabled: Boolean(uid && workId && enabled),
        queryFn: ({signal}) => api('/collections?work_id='+encodeURIComponent(workId),{signal}) as Promise<Entry>, staleTime: 15000 })
}

export function useBangumiAccount(uid?: number) {
    return useQuery({ queryKey: ['bangumi-account',uid], enabled: Boolean(uid),
        queryFn: ({signal}) => api('/bangumi-account',{signal}) as Promise<Account>, staleTime: 60000 })
}

export function BangumiAccountDialog({user, close}: {user: LocalUser; close: () => void}) {
    const state = useBangumiAccount(user.id)
    const client = useQueryClient()
    const [busy, setBusy] = React.useState(false)
    const [error, setError] = React.useState('')
    const [message, setMessage] = React.useState('')
    const [offset, setOffset] = React.useState<number | null>(null)
    const [confirm, setConfirm] = React.useState(false)
    async function run(work: () => Promise<void>) {
        setError(''); setMessage(''); setBusy(true)
        try { await work() } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
    }
    async function bind(event: React.FormEvent<HTMLFormElement>) {
        event.preventDefault()
        const form=event.currentTarget
        const token=new FormData(form).get('token')
        form.reset()
        await run(async () => {
            await post('/bangumi-account',{token}); await state.refetch(); setMessage('已验证 Bangumi 授权')
        })
    }
    async function pull() {
        await run(async () => {
            const value=await post('/collections/pull',{offset:offset || 0})
            setOffset(value.next_offset); setMessage(`同步 ${value.updated} 部${value.conflicts?.length ? ` · ${value.conflicts.length} 部待核对` : ''}`)
            await Promise.all([state.refetch(),client.invalidateQueries({queryKey:['collections',user.id]})])
        })
    }
    return <Modal open onOpenChange={open => !open && close()} title="Bangumi 账号">
        {state.isPending && <p role="status">加载中…</p>}
        {state.error && <p role="alert">{state.error.message}</p>}
        {state.data?.bound && <div className="flex items-center gap-3">
            {state.data.avatar ? <img alt="" src={state.data.avatar} width="36" height="36" className="size-9 rounded-full" /> : <LuCircleUser className="size-9" aria-hidden />}
            <div><p className="font-semibold">{state.data.nickname}</p><p className="text-sm text-[--muted]">@{state.data.username}</p></div>
        </div>}
        <form className="space-y-3" onSubmit={bind}>
            <TextInput label="个人访问令牌" name="token" type="password" autoComplete="off" minLength={12} maxLength={1024} required />
            <div className="flex flex-wrap items-center gap-2">
                <Button type="submit" loading={busy} size="sm">{state.data?.bound ? '更新令牌' : '绑定'}</Button>
                <a href="https://next.bgm.tv/demo/access-token" target="_blank" rel="noreferrer" className="text-sm underline">获取令牌</a>
            </div>
        </form>
        {state.data?.bound && <div className="space-y-2 border-t pt-3">
            <div className="flex flex-wrap gap-2">
                <Button size="sm" intent="gray-outline" disabled={busy} onClick={pull}>{offset === null ? '同步收藏' : '继续同步'}</Button>
                <Button size="sm" intent="gray-basic" disabled={busy} onClick={() => setConfirm(true)}>解除绑定</Button>
            </div>
            {confirm && <div className="flex flex-wrap items-center gap-2" role="group" aria-label="确认解除绑定"><span className="text-sm">解除绑定并保留本地收藏？</span>
                <Button size="sm" disabled={busy} onClick={() => run(async () => { await post('/bangumi-account',{unlink:true}); setConfirm(false); setOffset(null); await state.refetch() })}>确认</Button>
                <Button size="sm" intent="gray-basic" onClick={() => setConfirm(false)}>取消</Button>
            </div>}
        </div>}
        {error && <p className="text-sm text-red-500" role="alert">{error}</p>}{message && <p className="text-sm" role="status">{message}</p>}
    </Modal>
}

export function CollectionEditor({ uid, work, close }: { uid: number; work: Work; close: () => void }) {
    const entry = useCollectionEntry(uid,work.id)
    const account = useBangumiAccount(uid)
    const client = useQueryClient()
    const [draft, setDraft] = React.useState<Entry | null>(null)
    const [busy,setBusy] = React.useState(false)
    const [confirm,setConfirm] = React.useState<''|'remove'|'use_bangumi'>('')
    const [error,setError] = React.useState('')
    const [message,setMessage] = React.useState('')
    const data=draft || entry.data
    const trigger = React.useRef(document.activeElement as HTMLElement | null)
    function change(values: Partial<Entry>) { if (data) setDraft({...data,...values}) }
    async function action(action: string) {
        if (!data || busy) return
        setError('');setMessage('');setBusy(true)
        try {
            await post('/collections',{work_id:work.id, action, ...(action==='save' ? {
                state:data.state,rate:data.rate,progress:data.progress,tags:data.tags,private:data.private,
            } : {})})
            await client.invalidateQueries({queryKey:['collections',uid]})
            await client.invalidateQueries({queryKey:['release-calendar',uid]})
            setDraft(null);setConfirm('')
            if (action==='remove') close()
            else setMessage(action==='save' ? '已保存' : '已同步')
        } catch(e) {setError((e as Error).message)} finally {setBusy(false)}
    }
    return <Modal open onOpenChange={open => !open && close()} title="编辑收藏" description={work.title}
        onCloseAutoFocus={event => {event.preventDefault(); if(trigger.current?.isConnected) trigger.current.focus()}}>
        {entry.isPending && <p role="status">加载中…</p>}
        {entry.error && <p role="alert">{entry.error.message}</p>}
        {data && <form onSubmit={event=>{event.preventDefault();void action('save')}} className="space-y-3">
            <Select label="收藏状态" value={String(data.state)} options={states} onValueChange={value=>change({state:Number(value)})} />
            <div className="grid grid-cols-2 gap-3">
                <TextInput label="个人评分" type="number" min={0} max={10} value={data.rate} onChange={event=>change({rate:Number(event.target.value)})} />
                <TextInput label="观看进度" type="number" min={0} max={9999} value={data.progress} onChange={event=>change({progress:Number(event.target.value)})} />
            </div>
            <TextInput label="自定义标签" defaultValue={data.tags.join(' ')} key={entry.data?.updated_at} onChange={event=>change({tags:event.target.value.split(/\s+/).filter(Boolean)})} />
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={data.private} onChange={event=>change({private:event.target.checked})} />仅自己可见</label>
            <div className="flex flex-wrap gap-2">
                <Button type="submit" size="sm" loading={busy}>保存</Button>
                {entry.data?.collected && <Button type="button" size="sm" intent="gray-outline" disabled={busy} onClick={()=>setConfirm('remove')}>移除收藏</Button>}
                {entry.data?.collected && data.subject_id && account.data?.bound && <>
                    <Button type="button" size="sm" intent="gray-outline" disabled={busy || !!draft} onClick={()=>action('push')}>同步到 Bangumi</Button>
                    <Button type="button" size="sm" intent="gray-basic" disabled={busy} onClick={()=>setConfirm('use_bangumi')}>采用 Bangumi 收藏</Button>
                </>}
            </div>
        </form>}
        {confirm && <div className="flex flex-wrap items-center gap-2 border-t pt-3" role="group" aria-label="确认收藏变更">
            <span className="text-sm">{confirm==='remove' ? '仅从本地移除收藏？' : '以 Bangumi 收藏替换本地资料？'}</span>
            <Button size="sm" disabled={busy} onClick={()=>action(confirm)}>确认</Button><Button size="sm" intent="gray-basic" onClick={()=>setConfirm('')}>取消</Button>
        </div>}
        {error && <p className="text-sm text-red-500" role="alert">{error}</p>}{message && <p className="text-sm" role="status">{message}</p>}
    </Modal>
}

export function MyLists({user}: {user: LocalUser}) {
    const [term,setTerm]=React.useState('')
    const [debounced,setDebounced]=React.useState('')
    const [status,setStatus]=React.useState('all')
    const [sort,setSort]=React.useState('recent')
    const [filtersOpen,setFiltersOpen]=React.useState(false)
    const [page,setPage]=React.useState(1)
    const [edit,setEdit]=React.useState<Work|null>(null)
    const [account,setAccount]=React.useState(false)
    const [follow,setFollow]=React.useState<{work: Work; rule?: any; target: string}|null>(null)
    const [editingRule,setEditingRule]=React.useState(false)
    const [error,setError]=React.useState('')
    const [busy,setBusy]=React.useState(false)
    React.useEffect(()=>{const timer=setTimeout(()=>setDebounced(term),220); return ()=>clearTimeout(timer)},[term])
    React.useEffect(() => {
        if (!filtersOpen) return
        const desktop=window.matchMedia('(min-width: 1024px)')
        const closeOnDesktop=() => { if (desktop.matches) setFiltersOpen(false) }
        desktop.addEventListener('change',closeOnDesktop)
        return () => desktop.removeEventListener('change',closeOnDesktop)
    }, [filtersOpen])
    const entries=useQuery({ queryKey:['collections',user.id,'page',page,debounced,status,sort],
        queryFn:({signal})=>api('/collections?'+new URLSearchParams({page:String(page),q:debounced,state:status,order:sort}),{signal}) as Promise<{items:Entry[];more:boolean}> })
    const rules: Array<{work_id: string; lifecycle?: string; rules?: {storage_target?: string}; enabled?: boolean}> = useFollowing(String(user.id)) as any
    const selected=entries.data?.items || []
    const presented=useCatalogueCards(selected.map(item=>item.work_id))
    const matches=new Map((presented.data || []).map(work=>[work.id,work]))
    const rows=selected.flatMap(entry=>{
        const work=matches.get(entry.work_id)
        return work ? [{entry,work}] : []
    })
    function closeAutomation() {setFollow(null);setEditingRule(false);setError('')}
    async function pause() {
        if(!follow?.rule || busy)return
        setBusy(true);setError('')
        try {
            await post('/subscriptions/'+follow.rule.id,{enabled:false})
            refreshFollows((await api('/subscriptions')).subscriptions)
            closeAutomation()
        } catch(e) {setError((e as Error).message)} finally {setBusy(false)}
    }
    const filters = <>
        <Select value={status} label="状态" onValueChange={value=>{setStatus(value);setPage(1)}} options={[{value:'all',label:'全部状态'},...states]} />
        <Select value={sort} label="排序" onValueChange={value=>{setSort(value);setPage(1)}} options={[{value:'recent',label:'最近编辑'},{value:'name',label:'名称'},{value:'progress',label:'观看进度'}]} />
    </>
    return <section className="space-y-4 p-4 sm:p-8" data-collection-page>
        <div className="flex flex-wrap items-center justify-between gap-2"><h1>我的收藏</h1><Button intent="gray-outline" size="sm" onClick={()=>setAccount(true)}>Bangumi 账号</Button></div>
        <div className="grid grid-cols-[minmax(0,1fr)_auto] items-start gap-2 lg:grid-cols-[minmax(0,1fr)_10rem_10rem] lg:items-stretch">
            <TextInput type="search" aria-label="搜索收藏" placeholder="搜索收藏" value={term} onChange={event=>{setTerm(event.target.value);setPage(1)}} />
            <div className="hidden lg:contents">{filters}</div>
            <Drawer open={filtersOpen} onOpenChange={setFiltersOpen} title="筛选收藏" side="bottom" showMobileHandle
                trigger={<Button size="sm" intent={status !== 'all' || sort !== 'recent' ? 'primary' : 'gray-outline'}
                    className="min-h-11 whitespace-nowrap lg:hidden" leftIcon={<LuSlidersHorizontal />}>筛选</Button>}
                contentClass="max-h-[80dvh] rounded-t-2xl !pb-[calc(1.25rem+env(safe-area-inset-bottom))] motion-reduce:animate-none motion-reduce:transition-none"
                overlayClass="motion-reduce:animate-none" closeClass="!size-11 !right-3 !top-2">
                <div className="mt-4 grid gap-4">{filters}<Button onClick={()=>setFiltersOpen(false)} className="min-h-11">完成</Button></div>
            </Drawer>
        </div>
        {(entries.isPending || presented.isFetching) && <p role="status">加载中…</p>}
        {(entries.error || presented.error) && <p role="alert">{(entries.error || presented.error)?.message}</p>}
        {states.map(state=>{
            const group=rows.filter(row=>String(row.entry.state)===state.value)
            return group.length>0 && <section key={state.value} className="space-y-3"><h2>{state.label}</h2>
                <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 xl:grid-cols-5">
                    {group.map(({work,entry})=>{
                        const rule=rules.find((item:any)=>item.work_id===work.id && item.lifecycle!=='archived')
                        return <div key={work.id} className="min-w-0 space-y-2">
                            <MediaEntryCard work={work} />
                            <div className="flex flex-wrap items-center justify-between gap-1 px-1 text-xs text-[--muted]"><span>{entry.progress} 集{entry.rate ? ` · 个人 ${entry.rate} 分`:''}</span>
                                <IconButton aria-label={`编辑 ${work.title}`} icon={<LuPencil />} size="xs" className="min-h-11 min-w-11 lg:min-h-0 lg:min-w-0" intent="gray-basic" onClick={()=>setEdit(work)} />
                            </div>
                            <Button size="xs" className="min-h-11 lg:min-h-0" intent="gray-outline" onClick={()=>setFollow({work,rule,target:rule?.rules?.storage_target || 'cloud'})}>{rule?.enabled ? '管理自动化' : '设置自动化'}</Button>
                        </div>
                    })}
                </div>
            </section>
        })}
        {!rows.length && !entries.isPending && !presented.isFetching && <p className="text-[--muted]">暂无收藏</p>}
        {(page>1 || entries.data?.more) && <div className="flex justify-center gap-3">
            <Button intent="gray-outline" size="sm" disabled={page===1} onClick={()=>setPage(page-1)}>上一页</Button>
            <Button intent="gray-outline" size="sm" disabled={!entries.data?.more} onClick={()=>setPage(page+1)}>下一页</Button>
        </div>}
        {edit && <CollectionEditor uid={user.id} work={edit} close={()=>setEdit(null)} />}
        {account && <BangumiAccountDialog user={user} close={()=>setAccount(false)} />}
        {follow && !editingRule && <Modal open onOpenChange={open=>!open&&closeAutomation()} title="自动化" description={follow.work.title}>
            <Select label="存储目标" value={follow.target} onValueChange={target=>setFollow({...follow,target})} options={[
                {value:'cloud',label:'转存至 115'},{value:'vps',label:'下载到 VPS'},{value:'strm',label:'STRM 入库'},
            ]} />
            <div className="flex gap-2"><Button size="sm" onClick={()=>setEditingRule(true)}>预览追番规则</Button>
                {follow.rule?.enabled && <Button size="sm" intent="gray-outline" disabled={busy} onClick={pause}>暂停自动化</Button>}</div>
            {error && <p role="alert" className="text-sm text-red-500">{error}</p>}
        </Modal>}
        {follow && editingRule && <FollowModal work={follow.work} initialGroups={[]} subscription={follow.rule} initialRules={{}}
            destinationOverride={follow.target} sourceGroupId="0" initialProvider="mikan" rssOnly={false} close={closeAutomation} onSaved={closeAutomation} />}
    </section>
}

export function CollectionShortcut({work}: {work: Work}) {
    const user=useLocalUser()
    const [open,setOpen]=React.useState(false)
    if(!user) return null
    return <><IconButton aria-label={`收藏 ${work.title}`} title="收藏" icon={<LuPlus />} size="xs" intent="gray-outline" onClick={()=>setOpen(true)} />
        {open && <CollectionEditor uid={user.id} work={work} close={()=>setOpen(false)} />}</>
}

export { stateName }
