// Library layout adapted from Seanime v3.10.5 library-view.tsx (GPL-3.0).
// The collection is built from Anime115 transfer and STRM records, using confirmed work IDs.
// Library collection layout adapted from Seanime v3.10.5 (GPL-3.0).
import { PageWrapper } from '@/components/shared/page-wrapper'
import { SeaLink } from '@/components/shared/sea-link'
import { PageHeader } from '@/components/ui/page-header'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Card } from '@/components/ui/card'
import { useQuery } from '@tanstack/react-query'
import { AnimatePresence } from 'motion/react'
import { useEffect, useState } from 'react'
import { useLocation } from '@tanstack/react-router'
import { api, post } from './api.js'
import { useCatalogueCards } from './browse-data'
import { MediaEntryCard } from './discover/discover-trending'
import { ReconcileSettings } from './business/reconcile-settings.jsx'
import { EmptyState, Notice, Skeleton } from './ui.jsx'
import { Transfers } from './operations.jsx'

type WorkTask = { id: string; work_id?: string; title: string; state: string }
type StrmItem = { id: string; name: string; transfer_id: string; health?: string; status: string; url?: string }
type Destination = 'cloud' | 'vps' | 'strm'
type InventoryEvidence = {
  work_id: string
  verified: boolean
  aired_episodes: number[]
  owned: Record<Destination, number[]>
  pending: Record<Destination, number[]>
}
type Member = { id: number; username: string; is_admin: boolean }
type Go = (to: string, options?: { replace?: boolean }) => void

const status: Record<string, string> = {
  OK: '正常', REVOKED: '已撤销', MISSING: '缺失', DISABLED: '未启用',
  CLOUD_MISSING: '文件缺失', CHECKING: '检查中', ERROR: '异常',
}

function StrmActions({ item, onUpdate }: { item: StrmItem; onUpdate: () => void }) {
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  async function action(kind: 'check' | 'repair') {
    setBusy(kind); setError('')
    try { await post('/strm/' + encodeURIComponent(item.id) + '/' + kind); onUpdate() }
    catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy('') }
  }
  return <div className="flex flex-wrap items-center gap-2">
    <Button size="sm" intent="gray-outline" loading={busy === 'check'} onClick={() => action('check')}>检查</Button>
    {item.status === 'ACTIVE' && item.health !== 'OK' && <Button size="sm" intent="gray-outline" loading={busy === 'repair'} onClick={() => action('repair')}>修复</Button>}
    {error && <span role="alert" className="text-xs text-red-300">{error}</span>}
  </div>
}

export function LibraryView({ user, go }: { user: Member; go: Go }) {
  const { searchStr } = useLocation()
  const selection = new URLSearchParams(searchStr)
  const mode = selection.get('tab')
  const workId = selection.get('work_id') || ''
  const initialTab = mode === 'files' || mode === 'strm' ? mode : user.is_admin && mode === 'reconcile' ? 'reconcile' : 'works'
  const [tab, setTab] = useState(initialTab)
  const [page, setPage] = useState(1)
  const [registeredPage, setRegisteredPage] = useState(1)
  const [strmRefresh, setStrmRefresh] = useState(0)
  useEffect(() => { setTab(initialTab) }, [initialTab])
  const collection = useQuery({
    queryKey: ['library-cloud', user.id, page],
    queryFn: ({ signal }) => api('/transfers?page=' + page + '&ready=1', { signal }) as Promise<{ tasks: WorkTask[]; has_more: boolean }>,
    enabled: tab === 'works',
  })
  const registered = useQuery({
    queryKey: ['library-registered', user.id, registeredPage],
    queryFn: ({ signal }) => api('/library/registered?page=' + registeredPage, { signal }) as Promise<{ work_ids: string[]; has_more: boolean }>,
    enabled: tab === 'works' && user.is_admin,
    retry: false,
  })
  const links = useQuery({
    queryKey: ['library-strm', user.id, strmRefresh],
    queryFn: ({ signal }) => api('/strm', { signal }) as Promise<{ items: StrmItem[] }>,
    enabled: tab === 'strm',
  })
  const works = new Map<string, WorkTask[]>()
  for (const task of collection.data?.tasks || []) {
    const key = task.work_id || task.id
    const previous = works.get(key) || []
    previous.push(task)
    works.set(key, previous)
  }
  const ids = [...works.keys()].filter(key => works.get(key)?.[0]?.work_id).slice(0, 50)
  const cards = useCatalogueCards(tab === 'works' ? ids : [])
  const media = new Map((cards.data || []).map(work => [work.id, work] as const))
  const registeredIds = [...new Set((registered.data?.work_ids || []).filter(id => !works.has(id)))].slice(0, 50)
  const registeredCards = useCatalogueCards(tab === 'works' && user.is_admin ? registeredIds : [])
  const registeredMedia = registeredCards.data || []
  const inventory = useQuery({
    queryKey: ['library', 'inventory', user.id, ids],
    queryFn: ({ signal }) => api('/catalog/inventory?' + new URLSearchParams({ ids: ids.join(',') }), { signal }) as Promise<{ items: InventoryEvidence[] }>,
    enabled: tab === 'works' && ids.length > 0,
    retry: false,
    staleTime: 30000,
  })
  const evidence = new Map(inventory.data?.items.map(item => [item.work_id, item]))
  return <PageWrapper className="p-4 sm:p-8 space-y-4" data-library-page-container>
    <PageHeader title="媒体库" />
    <Tabs value={tab} onValueChange={setTab} className="mt-4">
      <TabsList aria-label="媒体库范围" className="flex-wrap">
        <TabsTrigger value="works">作品</TabsTrigger>
        <TabsTrigger value="files">115 / VPS 文件</TabsTrigger>
        <TabsTrigger value="strm">STRM</TabsTrigger>
        {user.is_admin && <TabsTrigger value="reconcile">媒体对账</TabsTrigger>}
      </TabsList>
      <PageWrapper className="px-4 space-y-8 relative z-[4]" data-library-collection-lists-container>
        <AnimatePresence mode="wait" initial={false}>
          <TabsContent value="works" key="works" className="space-y-4">
            {inventory.error && <Notice error={inventory.error.message} />}
            {collection.isPending ? <Skeleton /> : collection.error ? <Notice error={collection.error.message} /> :
              works.size ? <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6 gap-4" data-media-card-grid>
                {[...works].map(([key, tasks]) => {
                  const work = media.get(key)
                  const item = evidence.get(key)
                  const count = (name: Destination) => item?.owned[name].length ?? 0
                  const pending = item ? new Set(Object.values(item.pending).flat()).size : 0
                  const owned = new Set(item ? Object.values(item.owned).flat() : [])
                  const missing = item?.verified ? item.aired_episodes.filter(episode => !owned.has(episode)).length : undefined
                  const evidenceRow = item && <div className="mt-2 flex flex-wrap gap-1.5 text-xs" aria-label="库存状态">
                    <Badge size="sm" intent={count('cloud') ? 'success' : 'gray'}>115 {count('cloud')}</Badge>
                    <Badge size="sm" intent={count('vps') ? 'success' : 'gray'}>VPS {count('vps')}</Badge>
                    <Badge size="sm" intent={count('strm') ? 'success' : 'gray'}>STRM {count('strm')}</Badge>
                    {pending > 0 && <Badge size="sm" intent="warning">处理中 {pending}</Badge>}
                    {missing !== undefined && item.aired_episodes.length > 0 && <Badge size="sm" intent={missing ? 'warning' : 'success'}>{missing ? '缺集 ' + missing : '已追平'}</Badge>}
                    {!item.verified && <span className="text-[--muted]">待核对</span>}
                  </div>
                  return work?.poster ? <div key={key} className="min-w-0"><MediaEntryCard work={work} />{evidenceRow}</div> : <Card key={key} className="space-y-2 p-3 min-w-0">
                    <h2 className="font-semibold break-words">{tasks[0].work_id ?
                      <SeaLink href={'/library/' + encodeURIComponent(tasks[0].work_id)}>{tasks[0].title}</SeaLink> : tasks[0].title}</h2>
                    <Badge>115</Badge>
                    <p className="text-sm text-[--muted]">{tasks.length} 项已完成转存</p>
                    {evidenceRow}
                  </Card>
                })}
              </div> : !registeredMedia.length && <EmptyState title="暂无已转存作品" />}
            {user.is_admin && registeredMedia.length > 0 && <section className="space-y-3" aria-label="已登记作品">
              <div className="flex flex-wrap items-center justify-between gap-2"><h2 className="text-lg font-semibold">已登记</h2><Badge>媒体对账</Badge></div>
              <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6 gap-4" data-registered-media-grid>
                {registeredMedia.map(work => <div key={work.id} className="min-w-0"><MediaEntryCard work={work} /><Badge size="sm" className="mt-2">已登记</Badge></div>)}
              </div>
            </section>}
            {(registeredPage > 1 || registered.data?.has_more) && <div className="flex gap-2" aria-label="已登记作品分页">
              <Button size="sm" intent="gray-outline" disabled={registeredPage === 1} onClick={() => setRegisteredPage(value => value - 1)}>上一页</Button>
              <Button size="sm" intent="gray-outline" disabled={!registered.data?.has_more} onClick={() => setRegisteredPage(value => value + 1)}>下一页</Button>
            </div>}
            {(page > 1 || collection.data?.has_more) && <div className="flex gap-2">
              <Button size="sm" intent="gray-outline" disabled={page === 1} onClick={() => setPage(previous => previous - 1)}>上一页</Button>
              <Button size="sm" intent="gray-outline" disabled={!collection.data?.has_more} onClick={() => setPage(previous => previous + 1)}>下一页</Button>
            </div>}
          </TabsContent>
          <TabsContent value="files" key="files">
            <Transfers key={workId} user={user} go={go} filesOnly embedded workId={workId} />
          </TabsContent>
          <TabsContent value="strm" key="strm" className="space-y-2">
            {links.isPending ? <Skeleton /> : links.error ? <Notice error={links.error.message} /> : links.data?.items.length
              ? links.data.items.map(item => <Card key={item.id} className="flex flex-wrap items-center justify-between gap-2 p-3">
                <span className="break-words min-w-0">{item.name}</span>
                <div className="flex gap-2 items-center">
                  <Badge>{status[item.status === 'REVOKED' ? 'REVOKED' : item.health || ''] || '待检查'}</Badge>
                  {item.url && item.status === 'ACTIVE' && item.health === 'OK' && <a className="secondary-button" href={item.url}>播放</a>}
                  {item.status === 'ACTIVE' && <StrmActions item={item} onUpdate={() => setStrmRefresh(value => value + 1)} />}
                </div>
              </Card>)
              : <EmptyState title="暂无 STRM 文件" />}
          </TabsContent>
          {user.is_admin && <TabsContent value="reconcile" key="reconcile"><ReconcileSettings /></TabsContent>}
        </AnimatePresence>
      </PageWrapper>
    </Tabs>
  </PageWrapper>
}
