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
import { useQueries, useQuery } from '@tanstack/react-query'
import { AnimatePresence } from 'motion/react'
import { useEffect, useState } from 'react'
import { useLocation } from '@tanstack/react-router'
import { api } from './api.js'
import { mapWork } from './browse-data'
import { MediaEntryCard } from './discover/discover-trending'
import { ReconcileSettings } from './business/reconcile-settings.jsx'
import { EmptyState, Notice, Skeleton } from './ui.jsx'
import { Transfers } from './operations.jsx'

type WorkTask = { id: string; work_id?: string; title: string; state: string }
type StrmItem = { id: string; name: string; transfer_id: string; health?: string; status: string; url?: string }
type Member = { id: number; username: string; is_admin: boolean }
type Go = (to: string, options?: { replace?: boolean }) => void

const status: Record<string, string> = {
  OK: '正常', REVOKED: '已撤销', MISSING: '缺失', DISABLED: '未启用',
  CLOUD_MISSING: '文件缺失', CHECKING: '检查中', ERROR: '异常',
}

export function LibraryView({ user, go }: { user: Member; go: Go }) {
  const { searchStr } = useLocation()
  const initialTab = user.is_admin && new URLSearchParams(searchStr).get('tab') === 'reconcile' ? 'reconcile' : 'works'
  const [tab, setTab] = useState(initialTab)
  const [page, setPage] = useState(1)
  useEffect(() => { setTab(initialTab) }, [initialTab])
  const collection = useQuery({
    queryKey: ['library-cloud', user.id, page],
    queryFn: ({ signal }) => api('/transfers?page=' + page + '&ready=1', { signal }) as Promise<{ tasks: WorkTask[]; has_more: boolean }>,
    enabled: tab === 'works',
  })
  const links = useQuery({
    queryKey: ['library-strm', user.id],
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
  const ids = [...works.keys()].filter(key => works.get(key)?.[0]?.work_id).slice(0, 20)
  const catalogued = useQueries({ queries: ids.map(id => ({
    queryKey: ['catalogue', 'work', id],
    queryFn: ({ signal }: { signal: AbortSignal }) => api('/catalog/work/' + encodeURIComponent(id), { signal }),
    enabled: tab === 'works',
    retry: false,
  })) })
  const media = new Map(ids.map((id, index) => [id, catalogued[index].data ? mapWork(catalogued[index].data) : null]))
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
            {collection.isPending ? <Skeleton /> : collection.error ? <Notice error={collection.error.message} /> :
              works.size ? <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6 gap-4" data-media-card-grid>
                {[...works].map(([key, tasks]) => {
                  const work = media.get(key)
                  return work?.poster ? <MediaEntryCard key={key} work={work} /> : <Card key={key} className="space-y-2 p-3 min-w-0">
                  <h2 className="font-semibold break-words">{tasks[0].work_id ?
                    <SeaLink href={'/library/' + encodeURIComponent(tasks[0].work_id)}>{tasks[0].title}</SeaLink> : tasks[0].title}</h2>
                  <Badge>115</Badge>
                  <p className="text-sm text-[--muted]">{tasks.length} 项已完成转存</p>
                </Card>
                })}
              </div> : <EmptyState title="暂无已转存作品" />}
            {(page > 1 || collection.data?.has_more) && <div className="flex gap-2">
              <Button size="sm" intent="gray-outline" disabled={page === 1} onClick={() => setPage(previous => previous - 1)}>上一页</Button>
              <Button size="sm" intent="gray-outline" disabled={!collection.data?.has_more} onClick={() => setPage(previous => previous + 1)}>下一页</Button>
            </div>}
          </TabsContent>
          <TabsContent value="files" key="files">
            <Transfers user={user} go={go} filesOnly embedded />
          </TabsContent>
          <TabsContent value="strm" key="strm" className="space-y-2">
            {links.isPending ? <Skeleton /> : links.error ? <Notice error={links.error.message} /> : links.data?.items.length
              ? links.data.items.map(item => <Card key={item.id} className="flex flex-wrap items-center justify-between gap-2 p-3">
                <span className="break-words min-w-0">{item.name}</span>
                <div className="flex gap-2 items-center">
                  <Badge>{status[item.status === 'REVOKED' ? 'REVOKED' : item.health || ''] || '待检查'}</Badge>
                  {item.url && item.status === 'ACTIVE' && item.health === 'OK' && <a className="secondary-button" href={item.url}>播放</a>}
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
