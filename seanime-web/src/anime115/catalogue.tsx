// Search layout adapted from Seanime v3.10.5 app/(main)/search/page.tsx
// and _components/advanced-search-options.tsx (GPL-3.0), 2026-11-30.
import { SeaLink } from '@/components/shared/sea-link'
import { SeaImage } from '@/components/shared/sea-image'
import { PageWrapper } from '@/components/shared/page-wrapper'
import { AppLayoutGrid, AppLayoutStack } from '@/components/ui/app-layout'
import { PageHeader } from '@/components/ui/page-header'
import { Button, IconButton } from '@/components/ui/button'
import { Select } from '@/components/ui/select'
import { TextInput } from '@/components/ui/text-input'
import { useQuery } from '@tanstack/react-query'
import { useEffect, useMemo, useState } from 'react'
import type { FormEvent } from 'react'
import { BiGridAlt, BiListUl, BiSearch, BiTrash } from 'react-icons/bi'
import { FaRegStar, FaSortAmountDown } from 'react-icons/fa'
import { LuCompass } from 'react-icons/lu'
import { TbSwords } from 'react-icons/tb'
import { api } from './api.js'
import { browseGenres, ratingSources, sourceScore } from './browse-data'
import type { RatingSource } from './browse-data'
import { displayTitle, EmptyState, Notice, Skeleton } from './ui.jsx'
import { MediaEntryCardContainer, MediaEntryCardOverlay, MediaEntryCardTitleSection } from './media/media-entry-card-components'

type Work = {
  id?: number | string; canonical_id?: string; mikan_id?: number | string
  title?: string; homeTitle?: string; tmdbTitle?: string; year?: number
  homePoster?: string; homePosterFallback?: string; mikan_poster_url?: string; poster_url?: string; image?: string
  genres?: Array<string | { name: string }>; ratings?: Record<string, number>; rating_sources?: Record<string, number>
}
type Go = (path: string, options?: { replace?: boolean }) => void

const identity = (work: Work) => String(work.id || work.canonical_id || work.mikan_id || '')
const unique = (items: Work[]) => [...new Map(items.filter(identity).map(item => [identity(item), item])).values()]
const labels = (work: Work) => browseGenres(work.genres)
const display = (work: Work) => displayTitle(work, 'home')
const artwork = (url?: string) => typeof url === 'string' && /^(https:\/\/|\/(?!\/))/.test(url) ? url : undefined

function Scores({ work }: { work: Work }) {
  const values = work.ratings || work.rating_sources || {}
  const logos: Record<RatingSource, string> = { tmdb: 'tmdb-official.svg', bangumi: 'bangumi-official.png', mal: 'mal-official.svg' }
  const scores = (Object.keys(logos) as RatingSource[]).flatMap(key => {
    const score = sourceScore(values, key)
    return score === undefined ? [] : [{ key, score, name: ratingSources[key], logo: logos[key] }]
  })
  if (!scores.length) return null
  return <div className="flex flex-wrap items-center gap-x-4 gap-y-1" aria-label="评分">
    {scores.map(({ key, score, name, logo }) => <span className="inline-flex items-center gap-1 leading-none text-sm" key={key} aria-label={name + ' 评分 ' + score}>
      <img src={'/provider-logos/' + logo} alt="" className="h-3.5 w-auto max-w-12 object-contain" /><strong>{score.toFixed(1)}</strong>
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
  return <div className={compact ? 'grid grid-cols-1 md:grid-cols-2 gap-3' : 'grid grid-cols-2 min-[768px]:grid-cols-3 min-[1080px]:grid-cols-4 min-[1320px]:grid-cols-5 min-[1750px]:grid-cols-6 min-[1850px]:grid-cols-7 min-[2000px]:grid-cols-8 gap-4'} data-media-card-grid>
    {items.map((work, index) => <Entry work={work} key={identity(work)} compact={compact} scores={scores} eager={index < 4} />)}
  </div>
}

export function Search({ go, query }: { go: Go; query: string }) {
  const [text, setText] = useState(query)
  const [debounced, setDebounced] = useState(query)
  const [genre, setGenre] = useState('')
  const [minimum, setMinimum] = useState(0)
  const [sort, setSort] = useState('match')
  const [source, setSource] = useState<RatingSource>('bangumi')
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
  const filtered = useMemo(() => {
    const score = (work: Work) => sourceScore(work.ratings || work.rating_sources, source) ?? 0
    const rows = unique(results.filter(work => score(work) >= minimum && (!genre || labels(work).includes(genre))))
    if (sort === 'score') return rows.sort((a, b) => score(b) - score(a))
    if (sort === 'year') return rows.sort((a, b) => (b.year || 0) - (a.year || 0))
    return rows
  }, [results, minimum, genre, sort, source])
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const value = text.trim()
    go(value ? '/search?q=' + encodeURIComponent(value) : '/search', { replace: true })
    setDebounced(value)
  }
  function reset() {
    setText('')
    setDebounced('')
    setGenre('')
    setSort('match')
    setSource('bangumi')
    setMinimum(0)
    go('/search', { replace: true })
  }
  return <PageWrapper data-search-page-container className="space-y-6 px-4 md:p-8 pt-0 pb-10">
    <div className="flex items-center gap-3">
      <SeaLink href="/discover"><Button leftIcon={<LuCompass className="text-xl" />} rounded intent="gray-outline" size="md">发现动漫</Button></SeaLink>
    </div>
    <div data-search-page-title className="text-center xl:text-left">
      <div data-advanced-search-page-title-container><h2 data-advanced-search-page-title className="line-clamp-2">{debounced || '搜索'}</h2></div>
    </div>
    <AppLayoutGrid cols={6} spacing="lg">
      <AppLayoutStack data-advanced-search-options-container className="px-4 xl:px-0 space-y-3">
        <div data-advanced-search-options-header className="flex flex-col md:flex-row xl:flex-col gap-4 lg:gap-3">
          <form role="search" onSubmit={submit} className="w-full">
            <TextInput type="search" aria-label="搜索动漫" placeholder="搜索动漫" leftAddon={<BiSearch />} value={text} onChange={event => setText(event.target.value)} />
          </form>
          <Select className="w-full" aria-label="排序" value={sort} onValueChange={setSort} leftAddon={<FaSortAmountDown />}
            options={[{ value: 'match', label: '按相关度' }, { value: 'score', label: '按评分' }, { value: 'year', label: '按年份' }]} />
        </div>
        <div data-advanced-search-options-content className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-1 gap-4 lg:gap-3 items-end xl:items-start">
          <Select aria-label="分类" value={genre} onValueChange={setGenre} className="w-full" placeholder="全部分类" leftAddon={<TbSwords />}
            options={[...new Set(results.flatMap(labels))].sort().map(label => ({ label, value: label }))} />
          <Select aria-label="评分来源" value={source} onValueChange={value => setSource(value as RatingSource)} className="w-full"
            options={Object.entries(ratingSources).map(([value, label]) => ({ value, label }))} />
          <Select aria-label="评分" value={String(minimum)} onValueChange={value => setMinimum(Number(value))} className="w-full" leftAddon={<FaRegStar />}
            options={[{ value: '0', label: '全部评分' }, ...[9, 8, 7, 6, 5].map(score => ({ value: String(score), label: score + ' 分以上' }))]} />
        </div>
        <div className="flex gap-2">
          <IconButton intent={compact ? 'gray-basic' : 'gray'} aria-label="海报" aria-pressed={!compact} onClick={() => setCompact(false)} icon={<BiGridAlt />} />
          <IconButton intent={compact ? 'gray' : 'gray-basic'} aria-label="列表" aria-pressed={compact} onClick={() => setCompact(true)} icon={<BiListUl />} />
          <IconButton intent="gray-basic" aria-label="清空" disabled={!text && !genre && !minimum && sort === 'match' && source === 'bangumi'} onClick={reset} icon={<BiTrash />} />
        </div>
      </AppLayoutStack>
      <div data-search-page-list className="col-span-5 min-w-0">
        {search.error && <Notice error={search.error.message} />}
        {debounced && search.isPending && <Skeleton poster />}
        {debounced && search.data && (filtered.length ? <MediaGrid items={filtered} compact={compact} scores /> : !search.data.refreshing && <EmptyState title="未找到作品" />)}
      </div>
    </AppLayoutGrid>
  </PageWrapper>
}

export function Person({ id, go }: { id: string; go: Go }) {
  const person = useQuery({ queryKey: ['catalogue', 'person', id], enabled: Boolean(id),
    queryFn: ({ signal }) => api('/tmdb/person/' + encodeURIComponent(id), { signal }),
  })
  return <PageWrapper className="p-4 sm:p-8 space-y-3">
    <Button intent="gray-basic" onClick={() => go('/search')}>返回搜索</Button>
    {person.isPending && id ? <Skeleton /> : person.data?.result?.name ?
      <><PageHeader title={person.data.result.name} />{artwork(person.data.result.profile_url) && <SeaImage src={person.data.result.profile_url} alt="" className="w-36 rounded-[--radius]" />}
        <p className="whitespace-pre-line">{person.data.result.biography}</p></> :
      <EmptyState title={person.error?.message || '暂无人物资料'} />}
  </PageWrapper>
}
