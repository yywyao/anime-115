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
import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { useEffect, useMemo, useState } from 'react'
import type { FormEvent } from 'react'
import { BiGridAlt, BiListUl, BiPlus, BiSearch, BiTrash } from 'react-icons/bi'
import { FaRegStar, FaSortAmountDown } from 'react-icons/fa'
import { LuCompass } from 'react-icons/lu'
import { TbSwords } from 'react-icons/tb'
import { api } from './api.js'
import { mapWork } from './browse-data'
import { displayTitle, EmptyState, Notice, Skeleton } from './ui.jsx'
import { MediaEntryCard } from './discover/discover-trending'
import { MediaEntryCardContainer, MediaEntryCardTitleSection } from './media/media-entry-card-components'

type Work = {
  id?: number | string; canonical_id?: string; mikan_id?: number | string
  bangumiId?: string | number; bangumi_id?: string | number; provider_ids?: Record<string, string | number>
  title?: string; homeTitle?: string; tmdbTitle?: string; year?: number; release_season?: string; season?: string
  format?: string; status?: string; tags?: string[]; popularity?: { bangumi_collections?: number; tmdb?: number }; tmdb_id?: number | string
  homePoster?: string; homePosterFallback?: string; mikan_poster_url?: string; poster_url?: string; image?: string
  textlessPoster?: string
  genres?: Array<string | { name: string }>; ratings?: Record<string, number>; rating_sources?: Record<string, number>
}
type Go = (path: string, options?: { replace?: boolean }) => void

const identity = (work: Work) => String(work.id || work.canonical_id || work.mikan_id || '')
const unique = (items: Work[]) => [...new Map(items.filter(identity).map(item => [identity(item), item])).values()]
const display = (work: Work) => displayTitle(work, 'home')
const artwork = (url?: string) => typeof url === 'string' && /^(https:\/\/|\/(?!\/))/.test(url) ? url : undefined

function Entry({ work, compact = false, eager = false }: {
  work: Work; compact?: boolean; eager?: boolean
}) {
  const title = display(work)
  const [failed, setFailed] = useState<string[]>([])
  const strict = Object.prototype.hasOwnProperty.call(work, 'textlessPoster')
  const image = (strict ? [work.textlessPoster, '/artwork-placeholder.svg'] : [work.homePoster, work.homePosterFallback, work.mikan_poster_url, work.poster_url, work.image])
    .map(artwork).find(path => path && !failed.includes(path))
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
  </MediaEntryCardContainer>
}

function MediaGrid({ items, compact = false }: { items: Work[]; compact?: boolean }) {
  return <div className={compact ? 'grid grid-cols-1 md:grid-cols-2 gap-3' : 'grid grid-cols-2 min-[768px]:grid-cols-3 min-[1080px]:grid-cols-4 min-[1320px]:grid-cols-5 min-[1750px]:grid-cols-6 min-[1850px]:grid-cols-7 min-[2000px]:grid-cols-8 gap-4'} data-media-card-grid>
    {items.map((work, index) => {
      const presentation = mapWork(work)
      return !compact && presentation ? <MediaEntryCard work={presentation} key={identity(work)} priority={index < 4} showStatus={false} /> :
        <Entry work={work} key={identity(work)} compact={compact} eager={index < 4} />
    })}
  </div>
}

type SearchResponse = { results?: Work[]; count?: number; next_offset?: number | null }

export function Search({ go, query }: { go: Go; query: string }) {
  const [text, setText] = useState(query)
  const [debounced, setDebounced] = useState(query)
  const [genre, setGenre] = useState('')
  const [year, setYear] = useState('')
  const [season, setSeason] = useState('')
  const [format, setFormat] = useState('')
  const [status, setStatus] = useState('')
  const [tag, setTag] = useState('')
  const [minimum, setMinimum] = useState('')
  const [maximum, setMaximum] = useState('')
  const [sort, setSort] = useState('match')
  const [compact, setCompact] = useState(false)
  useEffect(() => { setText(query); setDebounced(query) }, [query])
  useEffect(() => { const timer = setTimeout(() => setDebounced(text.trim()), 300); return () => clearTimeout(timer) }, [text])
  const hasFilters = Boolean(genre || year || season || format || status || tag.trim() || minimum || maximum || sort !== 'match')
  const filterParams = useMemo(() => {
    const params = new URLSearchParams()
    if (debounced) params.set('q', debounced)
    for (const [key, value] of Object.entries({ genre, year, season, format, status, tag: tag.trim(), min_score: minimum, max_score: maximum, sort })) {
      if (value) params.set(key, value)
    }
    return params.toString()
  }, [debounced, genre, year, season, format, status, tag, minimum, maximum, sort])
  const search = useInfiniteQuery({
    queryKey: ['catalogue', 'search', filterParams], enabled: Boolean(debounced || hasFilters),
    queryFn: ({ signal, pageParam }) => api('/search?' + filterParams + '&limit=25&offset=' + pageParam, { signal }) as Promise<SearchResponse>,
    initialPageParam: 0,
    getNextPageParam: page => page.next_offset ?? undefined,
  })
  const ranking = useInfiniteQuery({
    queryKey: ['catalogue', 'bangumi-japanese-ranking'], enabled: !debounced && !hasFilters,
    queryFn: ({ signal, pageParam }) => api('/search?ranking=bangumi-japanese&limit=25&offset=' + pageParam, { signal }) as Promise<SearchResponse>,
    initialPageParam: 0,
    getNextPageParam: page => page.next_offset ?? undefined,
    staleTime: 300_000,
  })
  const showingRanking = !debounced && !hasFilters
  const listing = showingRanking ? ranking : search
  const results = useMemo(() => unique(listing.data?.pages.flatMap(page => page.results || []) || []), [listing.data])
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const value = text.trim()
    go(value ? '/search?q=' + encodeURIComponent(value) : '/search', { replace: true })
    setDebounced(value)
  }
  function reset() {
    setText('')
    setDebounced('')
    setGenre(''); setYear(''); setSeason(''); setFormat(''); setStatus(''); setTag('')
    setSort('match')
    setMinimum(''); setMaximum('')
    go('/search', { replace: true })
  }
  return <PageWrapper data-search-page-container className="space-y-6 px-4 md:p-8 pt-0 pb-10">
    <div className="flex items-center gap-3">
      <SeaLink href="/discover"><Button leftIcon={<LuCompass className="text-xl" />} rounded intent="gray-outline" size="md">发现动漫</Button></SeaLink>
    </div>
    <div data-search-page-title className="text-center xl:text-left">
      <div data-advanced-search-page-title-container><h2 data-advanced-search-page-title className="line-clamp-2">{debounced || (showingRanking ? 'Bangumi 日本标签排行' : '搜索')}</h2></div>
    </div>
    <AppLayoutGrid cols={6} spacing="lg">
      <AppLayoutStack data-advanced-search-options-container className="px-4 xl:px-0 space-y-3">
        <div data-advanced-search-options-header className="flex flex-col md:flex-row xl:flex-col gap-4 lg:gap-3">
          <form role="search" onSubmit={submit} className="w-full">
            <TextInput type="search" aria-label="搜索动漫" placeholder="搜索动漫" leftAddon={<BiSearch />} value={text} onChange={event => setText(event.target.value)} />
          </form>
          <Select className="w-full" aria-label="排序" value={sort} onValueChange={setSort} leftAddon={<FaSortAmountDown />}
            options={[{ value: 'match', label: '按相关度' }, { value: 'rating', label: '按 Bangumi 评分' }, { value: 'popularity', label: '按热度' }, { value: 'year', label: '按年份' }]} />
        </div>
        <div data-advanced-search-options-content className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-1 gap-4 lg:gap-3 items-end xl:items-start">
          <Select aria-label="形式" value={format} onValueChange={setFormat} className="w-full" placeholder="全部形式"
            options={[{ value: 'TV', label: 'TV' }, { value: 'MOVIE', label: '剧场版' }, { value: 'OVA', label: 'OVA' }, { value: 'ONA', label: 'ONA' }, { value: 'SPECIAL', label: '特别篇' }, { value: 'MUSIC', label: '音乐' }]} />
          <Select aria-label="年份" value={year} onValueChange={setYear} className="w-full" placeholder="全部年份"
            options={Array.from({ length: Math.max(1, new Date().getFullYear() - 2011 + 2) }, (_, index) => String(new Date().getFullYear() + 1 - index)).map(value => ({ value, label: value }))} />
          <Select aria-label="季度" value={season} onValueChange={setSeason} className="w-full" placeholder="全部季度"
            options={[{ value: '春', label: '春季' }, { value: '夏', label: '夏季' }, { value: '秋', label: '秋季' }, { value: '冬', label: '冬季' }]} />
          <Select aria-label="播出状态" value={status} onValueChange={setStatus} className="w-full" placeholder="全部状态"
            options={[{ value: 'NOT_YET_RELEASED', label: '未开播' }, { value: 'RELEASING', label: '播出中' }, { value: 'FINISHED', label: '已完结' }, { value: 'DELAYED', label: '延期' }, { value: 'PAUSED', label: '休播' }, { value: 'UNKNOWN', label: '未知' }]} />
          <Select aria-label="分类" value={genre} onValueChange={setGenre} className="w-full" placeholder="全部分类" leftAddon={<TbSwords />}
            options={[...new Set(['动作', '冒险', '喜剧', '剧情', '奇幻', '科幻', '悬疑', '恐怖', '爱情', '日常', '校园', '运动', '音乐', '机战', '魔法少女', '心理'])].map(label => ({ label, value: label }))} />
          <TextInput aria-label="标签" placeholder="标签" value={tag} onChange={event => setTag(event.target.value)} />
          <Select aria-label="最低评分" value={minimum} onValueChange={setMinimum} className="w-full" leftAddon={<FaRegStar />} placeholder="最低评分"
            options={[9, 8, 7, 6, 5].map(score => ({ value: String(score), label: score + ' 分以上' }))} />
          <Select aria-label="最高评分" value={maximum} onValueChange={setMaximum} className="w-full" placeholder="最高评分"
            options={[10, 9, 8, 7, 6, 5, 4, 3, 2, 1].map(score => ({ value: String(score), label: score === 10 ? '最高评分' : score + ' 分以下' }))} />
        </div>
        <div className="flex gap-2">
          <IconButton intent={compact ? 'gray-basic' : 'gray'} aria-label="海报" aria-pressed={!compact} onClick={() => setCompact(false)} icon={<BiGridAlt />} />
          <IconButton intent={compact ? 'gray' : 'gray-basic'} aria-label="列表" aria-pressed={compact} onClick={() => setCompact(true)} icon={<BiListUl />} />
          <IconButton intent="gray-basic" aria-label="重置筛选" disabled={!text && !hasFilters} onClick={reset} icon={<BiTrash />} />
        </div>
      </AppLayoutStack>
      <div data-search-page-list className="col-span-5 min-w-0">
        {listing.isPending && <Skeleton poster />}
        {listing.error && <Notice error={listing.error.message} />}
        {listing.data && (results.length ? <MediaGrid items={results} compact={compact} /> : <EmptyState title="未找到作品" />)}
        {listing.hasNextPage && <div className="flex justify-center pt-4">
          <Button intent="gray-outline" rounded leftIcon={<BiPlus aria-hidden="true" />} loading={listing.isFetchingNextPage} onClick={() => void listing.fetchNextPage()}>加载更多</Button>
        </div>}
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
