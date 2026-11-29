import { SeaLink } from '@/components/shared/sea-link'
import { SeaImage } from '@/components/shared/sea-image'
import { PageWrapper } from '@/components/shared/page-wrapper'
import { PageHeader } from '@/components/ui/page-header'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { HorizontalDraggableScroll } from '@/components/ui/horizontal-draggable-scroll'
import { TextInput } from '@/components/ui/text-input'
import { useQuery } from '@tanstack/react-query'
import { lazy, Suspense, useEffect, useMemo, useState } from 'react'
import type { FormEvent } from 'react'
import { BiArrowBack, BiGridAlt, BiListUl, BiSearch } from 'react-icons/bi'
import { api } from './api.js'
import { displayTitle, EmptyState, Modal, Notice, Skeleton } from './ui.jsx'
import { MediaEntryCardContainer, MediaEntryCardOverlay, MediaEntryCardTitleSection } from './media/media-entry-card-components'
import { MediaPageHeader } from './media/media-page-header-components'

type Work = {
  id?: number | string; canonical_id?: string; mikan_id?: number | string; work_id?: string
  title?: string; homeTitle?: string; tmdbTitle?: string; year?: number
  overviewZh?: string; air_date?: string; first_air_date?: string
  homePoster?: string; homePosterFallback?: string; mikan_poster_url?: string; poster_url?: string; image?: string
  genres?: Array<string | { name: string }>; ratings?: Record<string, number>; rating_sources?: Record<string, number>
  metadata_pending?: boolean
  detail_artwork?: { backdrops?: string[]; logos?: string[]; logo_language?: string }
  credits?: { cast?: Credit[]; crew?: Credit[] }
}
type Credit = { id?: number; name: string; profile_url?: string; character?: string; job?: string }
type SeasonData = { refreshing?: boolean; bangumis?: Work[]; days?: Array<{ day: number; items: Work[] }> }
type Member = { id: number; username: string; is_admin: boolean }
type Go = (path: string, options?: { replace?: boolean }) => void

const Resources = lazy(() => import('./business/resources.jsx').then(module => ({ default: module.ResourceModal })))

const seasons = ['冬', '春', '夏', '秋']
const week = ['周日', '周一', '周二', '周三', '周四', '周五', '周六']
const seasonNow = () => { const date = new Date(); return { year: date.getFullYear(), season: seasons[Math.floor(date.getMonth() / 3)] } }
const identity = (work: Work) => String(work.id || work.canonical_id || work.mikan_id || '')
const unique = (items: Work[]) => [...new Map(items.filter(identity).map(item => [identity(item), item])).values()]
const labels = (work: Work) => (work.genres || []).map(genre => typeof genre === 'string' ? genre : genre.name).filter(Boolean)
const display = (work: Work) => displayTitle(work, 'home')
const artwork = (url?: string) => typeof url === 'string' && /^(https:\/\/|\/(?!\/))/.test(url) ? url : undefined

function Scores({ work }: { work: Work }) {
  const values = work.ratings || work.rating_sources || {}
  const scores = [['tmdb', 'TMDB', 'tmdb-official.svg'], ['bangumi', 'Bangumi', 'bangumi-official.png'], ['mal', 'MAL', 'mal-official.svg']].filter(([key]) => Number(values[key]) > 0)
  return <div className="flex flex-wrap items-center gap-x-4 gap-y-1" aria-label="评分">
    {scores.map(([key, name, logo]) => <span className="inline-flex items-center gap-1 leading-none text-sm" key={key} aria-label={name + ' 评分 ' + values[key]}>
      <img src={'/provider-logos/' + logo} alt="" className="h-3.5 w-auto max-w-12 object-contain" /><strong>{Number(values[key]).toFixed(1)}</strong>
    </span>)}
  </div>
}

function Entry({ work, compact = false, scores = false, eager = false }: {
  work: Work; compact?: boolean; scores?: boolean; eager?: boolean
}) {
  const title = display(work)
  const [failed, setFailed] = useState<string[]>([])
  const image = [work.homePoster, work.homePosterFallback, work.mikan_poster_url, work.poster_url, work.image].map(artwork).find(path => path && !failed.includes(path))
  return <MediaEntryCardContainer className={compact ? 'flex-row items-center gap-3' : ''}>
    <SeaLink href={'/detail/' + encodeURIComponent(identity(work))} aria-label={title}
      className={'relative focus-visible:ring-2 ring-[--brand] ' + (compact ? 'w-16 shrink-0' : 'w-full')}>
      <div data-media-entry-card-body className="media-entry-card__body aspect-[6/8] flex-none rounded-[--radius] object-cover object-center relative overflow-hidden isolate select-none bg-[--paper]">
        {image && <SeaImage key={image} src={image} alt="" fill priority={eager} decoding="async"
          className="object-cover object-center group-hover/media-entry-card:scale-110 transition-transform motion-reduce:transition-none"
          onError={() => setFailed(previous => [...previous, image])} />}
      </div>
    </SeaLink>
    <MediaEntryCardTitleSection title={title} year={compact ? work.year : undefined} />
    {scores && <MediaEntryCardOverlay overlay={<div className="px-1.5 py-1 w-fit rounded-md bg-[--background]/90"><Scores work={work} /></div>} />}
  </MediaEntryCardContainer>
}

function MediaGrid({ items, compact = false, scores = false }: { items: Work[]; compact?: boolean; scores?: boolean }) {
  return <div className={compact ? 'grid grid-cols-1 md:grid-cols-2 gap-3' : 'grid grid-cols-3 sm:grid-cols-4 xl:grid-cols-6 2xl:grid-cols-8 gap-3 md:gap-4'} data-media-entry-grid>
    {items.map((work, index) => <Entry work={work} key={identity(work)} compact={compact} scores={scores} eager={index < 4} />)}
  </div>
}

function Rail({ title, items, path }: { title: string; items: Work[]; path: string }) {
  if (!items.length) return null
  return <section className="space-y-3" data-home-item>
    <div className="flex items-center justify-between">
      <h2 className="text-xl font-bold">{title}</h2>
      <SeaLink href={path} className="text-sm text-[--muted] hover:text-[--foreground]" aria-label={'查看' + title}>查看全部</SeaLink>
    </div>
    <HorizontalDraggableScroll className="gap-3">
      {items.slice(0, 16).map((work, index) => <div className="w-[7rem] md:w-[10rem] xl:w-[12rem] flex-none" key={identity(work)}>
        <Entry work={work} eager={index < 4} />
      </div>)}
    </HorizontalDraggableScroll>
  </section>
}

function useSeason(selection: { year: number; season: string }) {
  return useQuery({
    queryKey: ['catalogue', 'season', selection.year, selection.season],
    queryFn: ({ signal }) => api('/season?' + new URLSearchParams({ year: String(selection.year), season: selection.season }), { signal }) as Promise<SeasonData>,
    refetchInterval: query => query.state.data?.refreshing ? 1500 : false,
  })
}

export function HomeScreen({ user }: { user: Member | null }) {
  const season = useSeason(seasonNow())
  const subscriptions = useQuery({
    queryKey: ['home-subscriptions', user?.id],
    queryFn: ({ signal }) => api('/subscriptions', { signal }),
    enabled: Boolean(user),
  })
  const recent = useQuery({
    queryKey: ['home-recent', user?.id],
    queryFn: ({ signal }) => api('/transfers?page=1&ready=1', { signal }),
    enabled: Boolean(user),
  })
  const items = unique(season.data?.bangumis || season.data?.days?.flatMap(item => item.items) || [])
  const current = new Map(items.map(work => [identity(work), work]))
  const today = unique(season.data?.days?.find(day => Number(day.day) === new Date().getDay())?.items || [])
  const following = unique((subscriptions.data?.subscriptions || []).filter((row: { enabled?: boolean; work_id?: string }) => row.enabled && row.work_id)
    .map((row: { work_id: string; work?: Work; title?: string }) => current.get(row.work_id) || { ...row.work, id: row.work_id, title: row.work?.title || row.title }))
  const latest = unique((recent.data?.tasks || []).filter((row: { work_id?: string; state?: string }) => row.work_id && row.state === 'FILES_READY')
    .map((row: { work_id: string; title?: string }) => current.get(row.work_id) || { id: row.work_id, title: row.title }))
  return <PageWrapper className="space-y-6" data-home-screen>
    <PageHeader title="首页" />
    {season.error && <div className="space-y-2"><Notice error={season.error.message} /><Button onClick={() => season.refetch()}>重试</Button></div>}
    <Rail title="正在追番" items={following} path="/following" />
    <Rail title="今日更新" items={today} path="/calendar" />
    <Rail title="最近入库" items={latest} path="/library" />
    {season.isPending ? <Skeleton poster /> : <Rail title="本季新番" items={items} path="/discover" />}
    {!season.isPending && !season.error && !items.length && <EmptyState title="暂无本季作品"><SeaLink href="/discover">浏览季度</SeaLink></EmptyState>}
  </PageWrapper>
}

export function Discover() {
  const [selection, setSelection] = useState(seasonNow)
  const [day, setDay] = useState<number | null>(null)
  const config = useQuery({ queryKey: ['catalogue', 'seasons'], queryFn: ({ signal }) => api('/seasons', { signal }) })
  const source = useSeason(selection)
  const years: number[] = config.data?.years || Array.from({ length: 15 }, (_, index) => seasonNow().year - index)
  const items = unique(day === null ? source.data?.bangumis || source.data?.days?.flatMap(group => group.items) || [] :
    source.data?.days?.find(group => Number(group.day) === day)?.items || [])
  return <PageWrapper className="space-y-5">
    <PageHeader title="发现" />
    <div className="flex flex-wrap items-center gap-2">
      <select aria-label="年份" value={selection.year} onChange={event => { setDay(null); setSelection({ ...selection, year: Number(event.target.value) }) }}>
        {years.map(year => <option key={year} value={year}>{year} 年</option>)}
      </select>
      <select aria-label="季度" value={selection.season} onChange={event => { setDay(null); setSelection({ ...selection, season: event.target.value }) }}>
        {seasons.map(season => <option key={season} value={season}>{season}季</option>)}
      </select>
      <div role="group" aria-label="更新日" className="flex flex-wrap gap-1">
        {[null, 1, 2, 3, 4, 5, 6, 0].map(value => <Button type="button" key={value ?? 'all'} size="sm"
          aria-pressed={day === value} intent={day === value ? 'primary' : 'gray-basic'}
          onClick={() => setDay(value)}>{value === null ? '全部' : week[value]}</Button>)}
      </div>
    </div>
    {source.isPending ? <Skeleton poster /> : source.error ?
      <><Notice error={source.error.message} /><Button onClick={() => source.refetch()}>重试</Button></> :
      items.length ? <MediaGrid items={items} /> : <EmptyState title="暂无作品" />}
  </PageWrapper>
}

function average(work: Work) {
  const values = Object.values(work.ratings || {}).filter(value => value > 0)
  return values.length ? values.reduce((sum, score) => sum + score, 0) / values.length : 0
}

export function Search({ go, query }: { go: Go; query: string }) {
  const [text, setText] = useState(query)
  const [debounced, setDebounced] = useState(query)
  const [genre, setGenre] = useState('')
  const [minimum, setMinimum] = useState(0)
  const [sort, setSort] = useState('score')
  const [compact, setCompact] = useState(false)
  useEffect(() => { setText(query); setDebounced(query) }, [query])
  useEffect(() => { const timer = setTimeout(() => setDebounced(text.trim()), 300); return () => clearTimeout(timer) }, [text])
  useEffect(() => setGenre(''), [debounced])
  const search = useQuery({
    queryKey: ['catalogue', 'search', debounced], enabled: Boolean(debounced),
    queryFn: ({ signal }) => api('/search?q=' + encodeURIComponent(debounced), { signal }) as Promise<{ results?: Work[]; refreshing?: boolean }>,
    refetchInterval: result => result.state.data?.refreshing ? 1000 : false,
  })
  const results = search.data?.results || []
  const filtered = useMemo(() => unique(results.filter(work => average(work) >= minimum && (!genre || labels(work).includes(genre))))
    .sort((a, b) => sort === 'year' ? (b.year || 0) - (a.year || 0) : average(b) - average(a)), [results, minimum, genre, sort])
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const value = text.trim()
    go(value ? '/search?q=' + encodeURIComponent(value) : '/search', { replace: true })
    setDebounced(value)
  }
  return <PageWrapper className="space-y-5">
    <PageHeader title="搜索" />
    <form className="flex items-center gap-2 max-w-xl" onSubmit={submit}>
      <TextInput type="search" aria-label="搜索动漫" placeholder="搜索动漫" leftIcon={<BiSearch />} value={text} onChange={event => setText(event.target.value)} />
      <Button type="submit">搜索</Button>
      {text && <Button type="button" intent="gray-basic" onClick={() => { setText(''); setDebounced(''); go('/search', { replace: true }) }}>清空</Button>}
    </form>
    {search.error && <Notice error={search.error.message} />}
    {debounced && search.isPending && <Skeleton poster />}
    {search.data && <>
      <div className="flex items-center flex-wrap gap-2">
        <select aria-label="评分" value={minimum} onChange={event => setMinimum(Number(event.target.value))}><option value={0}>全部评分</option>
          {[9,8,7,6,5].map(score => <option value={score} key={score}>{score} 分以上</option>)}</select>
        <select aria-label="分类" value={genre} onChange={event => setGenre(event.target.value)}><option value="">全部分类</option>
          {[...new Set(results.flatMap(labels))].sort().map(label => <option key={label}>{label}</option>)}</select>
        <select aria-label="排序" value={sort} onChange={event => setSort(event.target.value)}><option value="score">按评分</option><option value="year">按年份</option></select>
        <Button intent={compact ? 'gray-basic' : 'gray'} aria-label="海报" onClick={() => setCompact(false)}><BiGridAlt /></Button>
        <Button intent={compact ? 'gray' : 'gray-basic'} aria-label="列表" onClick={() => setCompact(true)}><BiListUl /></Button>
      </div>
      {filtered.length ? <MediaGrid items={filtered} compact={compact} scores /> : !search.data.refreshing && <EmptyState title="未找到作品" />}
    </>}
  </PageWrapper>
}

export function Detail({ id, go }: { id: string; go: Go }) {
  const detail = useQuery({
    queryKey: ['catalogue', 'work', id], enabled: Boolean(id),
    queryFn: ({ signal }) => api('/catalog/work/' + encodeURIComponent(id), { signal }) as Promise<Work>,
    refetchInterval: query => query.state.data?.metadata_pending ? 1500 : false,
  })
  const [failed, setFailed] = useState<string[]>([])
  const [overviewOpen, setOverviewOpen] = useState(false)
  const [resourcesOpen, setResourcesOpen] = useState(false)
  useEffect(() => { setFailed([]); setResourcesOpen(false); setOverviewOpen(false) }, [id])
  if (detail.isPending && id) return <Skeleton />
  const work = detail.data
  if (!work) return <EmptyState title={detail.error?.message || '作品不存在'} icon="error" />
  const title = display(work)
  const backdrop = work.detail_artwork?.backdrops?.map(artwork).find(path => path && !failed.includes(path))
  const logo = work.detail_artwork?.logo_language === 'ja' ? work.detail_artwork.logos?.map(artwork).find(path => path && !failed.includes(path)) : undefined
  const overview = (work.overviewZh || '').replace(/<br\s*\/?\s*>/gi, '\n').replace(/<[^>]*>/g, '').trim()
  const date = work.air_date || work.first_air_date || work.year
  const people = [...(work.credits?.cast || []), ...(work.credits?.crew || [])].filter(person => person.name).slice(0, 24)
  return <div className="space-y-6">
    <MediaPageHeader backgroundImage={backdrop} onError={() => backdrop && setFailed(images => [...images, backdrop])}>
      <Button intent="gray-basic" aria-label="返回" className="self-start mb-auto" onClick={() => go('/home')}><BiArrowBack /></Button>
      <div className="flex flex-col lg:flex-row lg:items-end gap-8" data-media-page-header-entry-details>
        <div className="space-y-3 max-w-3xl">
          <h1><span className="sr-only">{title}</span>
            {logo && <img alt="" src={logo} onError={() => setFailed(images => [...images, logo])} className="object-contain object-left h-auto max-h-36 max-w-[min(26rem,100%)]" />}
          </h1>
          <div className="flex flex-wrap items-center gap-2">{date && <span>{date}</span>}
            {labels(work).map(label => <Badge key={label}>{label}</Badge>)}
          </div>
          {overview && <button type="button" className="line-clamp-3 text-left text-[--foreground] hover:underline" aria-label="查看完整简介" onClick={() => setOverviewOpen(true)}>{overview}</button>}
        </div>
        <div className="space-y-3 shrink-0">
          <Button intent="gray-outline" onClick={() => setResourcesOpen(true)}>转存至 115</Button>
          <Scores work={work} />
        </div>
      </div>
    </MediaPageHeader>
    {people.length > 0 && <section className="space-y-3"><h2 className="text-lg font-semibold">演职员</h2>
      <div className="grid grid-cols-3 sm:grid-cols-5 lg:grid-cols-8 gap-2">{people.map((person, index) =>
        <button type="button" key={String(person.id || person.name) + index} disabled={!person.id}
          onClick={() => go('/person/' + person.id)} className="text-left rounded-[--radius] bg-[--paper] p-2">
          {artwork(person.profile_url) && <SeaImage src={artwork(person.profile_url)} alt="" className="aspect-[6/8] w-full object-cover rounded" />}
          <strong className="line-clamp-1">{person.name}</strong>
        </button>)}</div>
    </section>}
    {overviewOpen && <Modal title={title} close={() => setOverviewOpen(false)}><p className="whitespace-pre-line">{overview}</p></Modal>}
    {resourcesOpen && <Suspense fallback={<Skeleton />}>
      <Resources work={work} close={() => setResourcesOpen(false)} />
    </Suspense>}
  </div>
}

export function Person({ id, go }: { id: string; go: Go }) {
  const person = useQuery({ queryKey: ['catalogue', 'person', id], enabled: Boolean(id),
    queryFn: ({ signal }) => api('/tmdb/person/' + encodeURIComponent(id), { signal }),
  })
  return <PageWrapper className="space-y-3">
    <Button intent="gray-basic" onClick={() => go('/search')}>返回搜索</Button>
    {person.isPending && id ? <Skeleton /> : person.data?.result?.name ?
      <><PageHeader title={person.data.result.name} />{artwork(person.data.result.profile_url) && <SeaImage src={person.data.result.profile_url} alt="" className="w-36 rounded-[--radius]" />}
        <p className="whitespace-pre-line">{person.data.result.biography}</p></> :
      <EmptyState title={person.error?.message || '暂无人物资料'} />}
  </PageWrapper>
}
