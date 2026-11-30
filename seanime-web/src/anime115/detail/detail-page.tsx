// Seanime v3.10.5 MediaPageHeaderEntryDetails and episode-card composition
// (GPL-3.0), adapted 2026-11-30 for Anime115's exact work and inventory data.
import { SeaImage } from '@/components/shared/sea-image'
import { SeaLink } from '@/components/shared/sea-link'
import { Button, IconButton } from '@/components/ui/button'
import { Carousel, CarouselContent, CarouselDotButtons, CarouselItem } from '@/components/ui/carousel'
import { DropdownMenu, DropdownMenuItem } from '@/components/ui/dropdown-menu'
import { StaticTabs } from '@/components/ui/tabs'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { lazy, Suspense, useEffect, useState } from 'react'
import { BiDotsVerticalRounded } from 'react-icons/bi'
import { LuCalendar, LuFilm, LuPodcast } from 'react-icons/lu'
import { browseGenres, mapWork, statusLabel, useSeason } from '../browse-data'
import { TextInput } from '@/components/ui/text-input'
import { api } from '../api.js'
import { displayTitle, EmptyState, Notice, Skeleton } from '../ui.jsx'
import { MediaPageHeader, MediaPageHeaderDetailsContainer } from '../media/media-page-header-components'
import { MediaEntryCardContainer, MediaEntryCardTitleSection } from '../media/media-entry-card-components'

type RatingMap = Record<string, number>
type Work = {
  id?: number | string; canonical_id?: string; mikan_id?: number | string; title?: string; homeTitle?: string; tmdbTitle?: string
  title_original?: string; year?: number; overviewZh?: string; air_date?: string; first_air_date?: string
  homePoster?: string; homePosterFallback?: string; mikan_poster_url?: string; poster_url?: string
  detail_artwork?: { backdrops?: string[]; logos?: string[]; logo_language?: string }
  genres?: Array<string | { name: string }>; ratings?: RatingMap; rating_sources?: RatingMap
  metadata_pending?: boolean
  status?: string; release_season?: string; defaultSeason?: number
  aired_episodes?: number; total_episodes?: number
  seasons?: Array<{ season_number: number; episode_count?: number }>
  episodes?: Array<{ season_number?: number; episode_number?: number; name?: string; title?: string; title_zh?: string; air_date?: string; still_url?: string; still?: string; overviewZh?: string; runtime?: number; duration?: number }>
  credits?: { cast?: Credit[]; crew?: Credit[] }
  characters?: Character[]
  relations?: Related[]
  recommendations?: Related[]
  production_companies?: Array<{ id?: number; name: string; logo_url?: string }>
}
type Credit = { id?: number; name: string; profile_url?: string; character?: string; job?: string; voice_actors?: Array<{ id?: number; name: string; profile_url?: string }> }
type Character = { id?: number; name: string; role?: string; profile_url?: string; voice_actors?: Array<{ id?: number; name: string; profile_url?: string }> }
type Related = { id?: string; provider_id?: string; title: string; relation?: string; poster_url?: string; year?: number }
type Episode = NonNullable<Work['episodes']>[number]
type EpisodePage = { episodes?: Episode[]; page?: number; page_size?: number; total?: number; has_more?: boolean; season?: number | null; source?: string; refreshing?: boolean }
type Destination = 'cloud' | 'vps' | 'strm'
type Props = { id: string; go: (path: string, options?: { replace?: boolean }) => void; user?: { id: number } | null }
type Inventory = { verified?: boolean; expected_episodes?: number[]; aired_episodes?: number[]; owned?: Record<string, number[]>; pending?: Record<string, number[]> }
const Resources = lazy(() => import('../business/resources.jsx').then(module => ({ default: module.ResourceModal })))
const Follow = lazy(() => import('../business/follow-dialog.jsx').then(module => ({ default: module.FollowModal })))

const validImage = (url: unknown): url is string => typeof url === 'string' && /^(https:\/\/|\/(?!\/))/.test(url)
const titleOf = (work: Work) => displayTitle(work, 'home') || work.title || work.title_original || '未命名作品'

function Scores({ ratings }: { ratings?: RatingMap }) {
  const map = ratings || {}
  const entries = [['tmdb', 'TMDB', 'tmdb-official.svg'], ['bangumi', 'Bangumi', 'bangumi-official.png'], ['mal', 'MAL', 'mal-official.svg']] as const
  const visible = entries.filter(([key]) => Number(map[key]) > 0)
  if (!visible.length) return null
  return <div className="flex flex-wrap items-center gap-x-4 gap-y-1" aria-label="评分">
    {visible.map(([key, name, logo]) => <span className="inline-flex items-center gap-1 text-sm leading-none" key={key} aria-label={`${name} ${map[key]}`}>
      <img src={`/provider-logos/${logo}`} alt="" className="h-3.5 w-auto max-w-12 object-contain" /><strong>{Number(map[key]).toFixed(1)}</strong>
    </span>)}
  </div>
}

function Cover({ work }: { work: Work }) {
  const [failed, setFailed] = useState<string[]>([])
  const cover = [work.homePoster, work.homePosterFallback, work.mikan_poster_url, work.poster_url].find(image => validImage(image) && !failed.includes(image))
  return cover ? <SeaImage data-media-page-header-entry-details-cover-image src={cover} alt="" fill priority className="object-cover object-center" onError={() => setFailed(previous => [...previous, cover])} /> : null
}

function VoiceActors({ actors }: { actors?: Character['voice_actors'] }) {
  if (!actors?.length) return null
  const names = actors.map(actor => actor.name).join('、')
  if (actors.length <= 2) return <small className="block text-[--muted]">配音 {names}</small>
  return <details className="text-xs text-[--muted]">
    <summary className="cursor-pointer">配音 · {actors.length} 人</summary>
    <p className="pt-1">{names}</p>
  </details>
}

const episodeNumber = (episode: Episode) => Number(episode.episode_number)
const episodeTitle = (episode: Episode) => {
  const value = String(episode.title_zh || episode.name || episode.title || '').trim()
  return value.replace(new RegExp(`^(第\\s*${episodeNumber(episode)}\\s*集|Episode\\s*${episodeNumber(episode)})$`, 'i'), '').trim()
}
const episodeStill = (episode: Episode) => [episode.still_url, episode.still].find(validImage)

function RelatedSection({ title, items, go }: { title: string; items: Related[]; go: Props['go'] }) {
  return <div className="pt-8 space-y-3"><h3>{title}</h3><div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-6 gap-4">
    {items.map((item, index) => {
      const body = <MediaEntryCardContainer className="h-full">
        <div className="relative overflow-hidden rounded-[--radius] aspect-[6/8] bg-[--muted]/10">
          {validImage(item.poster_url) && <SeaImage src={item.poster_url} alt="" fill loading="lazy" className="object-cover transition-transform group-hover/media-entry-card:scale-105 motion-reduce:transition-none" />}
          <div className="absolute inset-x-0 bottom-0 h-2/5 bg-gradient-to-t from-black/80 to-transparent" />
          {item.relation && item.relation !== 'recommendation' && item.relation !== 'relation' && <span className="absolute right-2 top-2 rounded-full bg-black/70 px-2 py-1 text-xs text-white">{item.relation}</span>}
        </div>
        <MediaEntryCardTitleSection title={item.title} year={item.year} />
      </MediaEntryCardContainer>
      const relatedId = item.id
      return relatedId ? <SeaLink key={String(relatedId) + index} href={'/detail/' + encodeURIComponent(relatedId)} onClick={() => go('/detail/' + encodeURIComponent(relatedId))}>{body}</SeaLink> : <div key={String(item.provider_id || item.title) + index}>{body}</div>
    })}
  </div></div>
}

function EpisodeArtwork({ episode, className = '' }: { episode: Episode; className?: string }) {
  const [failed, setFailed] = useState<string>()
  const still = episodeStill(episode)
  return <div className={'relative aspect-video overflow-hidden rounded-[--radius-md] bg-[--subtle] ' + className}>
    {still && still !== failed ? <SeaImage src={still} alt="" fill loading="lazy" onError={() => setFailed(still)}
      className="object-cover transition-transform group-hover/card:scale-105 motion-reduce:transition-none" />
      : <LuFilm aria-hidden="true" className="absolute left-1/2 top-1/2 size-6 -translate-x-1/2 -translate-y-1/2 text-[--muted]" />}
  </div>
}

type EpisodeCardProps = {
  episode: Episode; owned?: boolean; verified?: boolean; signedIn: boolean
  onResources: (destination?: Destination) => void
  onFiles?: () => void
}

function EpisodeMenu({ onResources, onFiles, signedIn }: Omit<EpisodeCardProps, 'episode' | 'verified' | 'owned'>) {
  return <DropdownMenu trigger={<IconButton size="sm" intent="gray-basic" aria-label="剧集操作" icon={<BiDotsVerticalRounded />} />}>
    <DropdownMenuItem onSelect={() => onResources()}>查看资源</DropdownMenuItem>
    {onFiles && <DropdownMenuItem onSelect={onFiles}>查看作品文件</DropdownMenuItem>}
    {signedIn && <DropdownMenuItem onSelect={() => onResources('cloud')}>转存至 115</DropdownMenuItem>}
    {signedIn && <DropdownMenuItem onSelect={() => onResources('vps')}>下载到 VPS</DropdownMenuItem>}
    {signedIn && <DropdownMenuItem onSelect={() => onResources('strm')}>STRM 入库</DropdownMenuItem>}
  </DropdownMenu>
}

function EpisodeCard({ episode, owned, verified, onResources, onFiles, signedIn }: EpisodeCardProps) {
  const number = episodeNumber(episode)
  const title = episodeTitle(episode)
  const duration = episode.runtime || episode.duration
  return <article className="group/card relative flex flex-col rounded-[--radius-md] overflow-hidden" data-episode-card-container>
    <div className="relative isolate overflow-hidden rounded-[--radius-md]">
      <EpisodeArtwork episode={episode} />
      <div className="absolute inset-x-0 bottom-0 h-2/5 bg-gradient-to-t from-black/80 to-transparent" />
      <span className="absolute bottom-2 left-2 rounded bg-black/70 px-2 py-1 text-sm text-white">第 {number} 集</span>
    </div>
    <div className="min-w-0 space-y-1 py-2">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">{title && <strong className="block truncate" title={title}>{title}</strong>}</div>
        {verified && <small className={owned ? 'shrink-0 text-green-500' : 'shrink-0 text-[--muted]'}>{owned ? '已入库' : '未入库'}</small>}
        <EpisodeMenu onResources={onResources} onFiles={onFiles} signedIn={signedIn} />
      </div>
      {(episode.air_date || duration) && <div className="flex flex-wrap gap-x-3 text-sm text-[--muted]">{episode.air_date && <span>{episode.air_date}</span>}{duration && <span>{duration} 分钟</span>}</div>}
      {episode.overviewZh && <p className="line-clamp-3 text-sm text-[--muted]">{episode.overviewZh}</p>}
    </div>
  </article>
}

function EpisodeCompactCard({ episode, owned, verified, onResources, onFiles, signedIn }: EpisodeCardProps) {
  const number = episodeNumber(episode)
  const title = episodeTitle(episode)
  const duration = episode.runtime || episode.duration
  return <article className="flex min-w-0 gap-3 rounded-[--radius-md] border border-[--border] p-2" data-episode-card-container data-episode-card-compact>
    <EpisodeArtwork episode={episode} className="w-28 shrink-0 self-start sm:w-36" />
    <div className="min-w-0 flex-1 space-y-1">
      <div className="flex items-start justify-between gap-2"><strong className="truncate">第 {number} 集{title && ` · ${title}`}</strong>{verified && <small className={owned ? 'shrink-0 text-green-500' : 'shrink-0 text-[--muted]'}>{owned ? '已入库' : '未入库'}</small>}</div>
      {(episode.air_date || duration) && <div className="text-xs text-[--muted]">{episode.air_date}{episode.air_date && duration ? ' · ' : ''}{duration ? `${duration} 分钟` : ''}</div>}
      {episode.overviewZh && <p className="line-clamp-2 text-sm text-[--muted]">{episode.overviewZh}</p>}
    </div>
    <EpisodeMenu onResources={onResources} onFiles={onFiles} signedIn={signedIn} />
  </article>
}

export function DetailPage({ id, go, user }: Props) {
  const queries = useQueryClient()
  const detail = useQuery({ queryKey: ['catalogue', 'work', id], enabled: Boolean(id), queryFn: ({ signal }) => api(`/catalog/work/${encodeURIComponent(id)}?episodes=0`, { signal }) as Promise<Work>, refetchInterval: query => query.state.data?.metadata_pending ? 1500 : false })
  const [resourceOpen, setResourceOpen] = useState<{ episode?: number; destination?: Destination } | null>(null)
  const [followOpen, setFollowOpen] = useState(false)
  const [overviewOpen, setOverviewOpen] = useState(false)
  const [source, setSource] = useState<'115' | 'vps' | 'strm' | 'resources'>('115')
  const [failedBackdrops, setFailedBackdrops] = useState<string[]>([])
  const [episodePage, setEpisodePage] = useState(0)
  const [showAllCharacters, setShowAllCharacters] = useState(false)
  const work = detail.data
  const inventory = useQuery({ queryKey: ['work-inventory', id, user?.id], enabled: Boolean(id && user), queryFn: ({ signal }) => api(`/catalog/inventory?work_id=${encodeURIComponent(id)}`, { signal }) as Promise<Inventory>, staleTime: 15000 })
  const episodeQuery = useQuery({
    queryKey: ['catalogue', 'work-episodes', id, episodePage],
    enabled: Boolean(id && work && source !== 'resources'),
    queryFn: ({ signal }) => api(`/catalog/work/${encodeURIComponent(id)}/episodes?page=${episodePage + 1}&page_size=24`, { signal }) as Promise<EpisodePage>,
    staleTime: 60000,
    refetchInterval: query => query.state.data?.refreshing ? 1200 : false,
  })
  const [relatedAnchor, setRelatedAnchor] = useState<HTMLDivElement | null>(null)
  const [relatedVisible, setRelatedVisible] = useState(false)
  useEffect(() => {
    if (!relatedAnchor || relatedVisible) return
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) setRelatedVisible(true)
    }, { rootMargin: '200px' })
    observer.observe(relatedAnchor)
    return () => observer.disconnect()
  }, [relatedAnchor, relatedVisible])
  const genres = browseGenres(work?.genres)
  const suggestions = useSeason(work?.year || 0, work?.release_season || '',
    Boolean(relatedVisible && work?.year && work.release_season && !work.recommendations?.length && genres.length >= 2), false)
  const title = work ? titleOf(work) : ''
  const backdrop = work?.detail_artwork?.backdrops?.find(image => validImage(image) && !failedBackdrops.includes(image))
  const overview = (work?.overviewZh || '').replace(/<br\s*\/?\s*>/gi, '\n').replace(/<[^>]*>/g, '').trim()
  if (detail.isPending) return <Skeleton />
  if (!work) return <EmptyState title={detail.error?.message || '作品不存在'} icon="error" />
  const ratings = work.ratings || work.rating_sources
  const date = work.air_date || work.first_air_date || (work.year ? String(work.year) : '')
  const currentStatus = statusLabel(work.status)
  const episodeCount = work.total_episodes
  const episodePageSize = episodeQuery.data?.page_size || 24
  const episodeRows = (episodeQuery.data?.episodes || []).filter(item => Number.isInteger(item.episode_number) && Number(item.episode_number) > 0)
  const episodeTotal = episodeQuery.data?.total || 0
  const episodePages = Math.max(1, Math.ceil(episodeTotal / episodePageSize))
  const currentEpisodePage = Math.min(episodePage, episodePages - 1)
  const pageEpisodes = episodeRows
  const characters = work.characters || []
  const visibleCharacters = showAllCharacters ? characters : characters.slice(0, 12)
  const people = [...(work.credits?.cast || []), ...(work.credits?.crew || [])].slice(0, 16)
  const excluded = new Set([id, String(work.id), String(work.canonical_id), ...(work.relations || []).map(row => row.id)])
  const similar = (suggestions.data?.works || []).map(mapWork).flatMap(item => {
    if (!item?.poster || excluded.has(item.id)) return []
    const common = item.genres.filter(genre => genres.includes(genre)).length
    return common >= 2 ? [{ item, common }] : []
  }).sort((a,b) => b.common - a.common || (b.item.ratings.bangumi ?? 0) - (a.item.ratings.bangumi ?? 0))
    .slice(0,12).map(({ item }) => ({ id: item.id, title: item.chineseTitle || item.title, poster_url: item.poster, year: item.year }))
  const destination = source === '115' ? 'cloud' : source
  const directory = destination !== 'resources' ? inventory.data?.owned?.[destination] : undefined
  const seriesFiles = () => go('/library?tab=files&work_id=' + encodeURIComponent(String(work.canonical_id || work.id || id)))
  const openResources = (episode?: number, target?: Destination) => {
    if (!user) { go('/login?next=' + encodeURIComponent('/detail/' + encodeURIComponent(id))); return }
    setResourceOpen({episode, destination:target || (destination==='resources'?'cloud':destination)})
  }
  const openFollow = () => {
    if (!user) { go('/login?next=' + encodeURIComponent('/detail/' + encodeURIComponent(id))); return }
    setFollowOpen(true)
  }
  return <div className="relative min-h-dvh" data-anime115-detail>
    <MediaPageHeader backgroundImage={backdrop} onError={() => backdrop && setFailedBackdrops(previous => [...previous, backdrop])}>
      <MediaPageHeaderDetailsContainer>
        <div className="flex flex-col lg:flex-row gap-8" data-media-page-header-entry-details>
          <div data-media-page-header-entry-details-cover-image-container className="flex-none aspect-[6/8] max-w-[150px] mx-auto lg:m-0 h-auto sm:max-w-[200px] lg:max-w-[270px] w-full relative rounded-[--radius-md] overflow-hidden bg-[--background] shadow-md block">
            <Cover work={work} />
          </div>
          <div data-media-page-header-entry-details-content className="min-w-0 space-y-2 lg:space-y-3">
            <div className="space-y-2" data-media-page-header-entry-details-title-container>
              <h1 title={title} aria-label={title} className="[text-shadow:_0_1px_10px_rgb(0_0_0_/_20%)] text-[--foreground] font-bold line-clamp-2 pb-1 text-center lg:text-left text-pretty text-[clamp(1.5rem,2.8vw,2.6rem)] leading-tight xl:max-w-[50vw]">{title}</h1>
              {work.title_original && title !== work.title_original && <p className="text-[--muted] line-clamp-1 font-bold text-md 2xl:text-[1.4rem] text-center lg:text-left xl:max-w-[50vw]">{work.title_original}</p>}
            </div>
            <div className="flex flex-wrap gap-3 lg:gap-4 items-center justify-center lg:justify-start" data-media-page-header-entry-details-more-info>
              {work.aired_episodes !== undefined && <strong>已播 {work.aired_episodes} 集</strong>}
              {!!episodeCount && <span>共 {episodeCount} 集</span>}
              {date && <span className="inline-flex items-center gap-2"><LuCalendar aria-hidden="true" />{date}{work.release_season && ' · ' + work.release_season + '季'}</span>}
              {currentStatus && <span className="inline-flex items-center gap-2 text-brand-700 dark:text-brand-300"><LuPodcast aria-hidden="true" />{currentStatus}</span>}
            </div>
            <div className="flex flex-wrap items-center justify-center gap-3 lg:justify-start"><Scores ratings={ratings} />{genres.map(label => <span className="text-[--muted] font-medium" key={label}>{label}</span>)}</div>
            {!!work.production_companies?.length && <p className="text-sm text-[--muted] text-center lg:text-left">{work.production_companies.map(entry => entry.name).join(' · ')}</p>}
            {overview && <button type="button" className={`max-w-3xl text-left text-[--muted] hover:text-[--foreground] ${overviewOpen ? 'whitespace-pre-line' : 'line-clamp-3'}`} onClick={() => setOverviewOpen(value => !value)} aria-expanded={overviewOpen}>{overview}</button>}
          </div>
        </div>
      </MediaPageHeaderDetailsContainer>
    </MediaPageHeader>
    <section className="relative z-[4] w-full px-6 pb-12 sm:px-8" aria-label="作品内容">
      <div className="flex w-full items-center justify-between flex-wrap gap-2">
        <DropdownMenu trigger={<IconButton intent="gray-subtle" aria-label="更多操作" icon={<BiDotsVerticalRounded />} />}>
          <DropdownMenuItem onSelect={() => openResources()}>查看资源</DropdownMenuItem>
          <DropdownMenuItem onSelect={openFollow}>添加追番</DropdownMenuItem>
        </DropdownMenu>
        <StaticTabs className="w-auto flex-wrap justify-end" aria-label="作品资源" items={(['115', 'vps', 'strm', 'resources'] as const).map(key => ({
          name: key === '115' ? '115' : key === 'vps' ? 'VPS' : key === 'strm' ? 'STRM' : '资源',
          isCurrent: source === key,
          onClick: () => setSource(key),
        }))} />
      </div>
      <div className="pt-6 space-y-6">
        {user && inventory.isPending && <p role="status" className="text-sm text-[--muted]">正在读取库存…</p>}
        {user && directory && <p className="text-sm text-[--muted]">{destination === 'cloud' && !inventory.data?.verified ? '115 库存待核对' : `已入库 ${directory.length} 集`}</p>}
        {source !== 'resources' && (episodeQuery.isPending || episodeQuery.data?.refreshing) && !episodeRows.length && <Skeleton count={2} />}
        {episodeQuery.error && <><Notice error={episodeQuery.error.message} /><Button size="sm" intent="gray-outline" onClick={() => episodeQuery.refetch()}>重试</Button></>}
        {source === 'resources' ? <Button onClick={() => openResources()} intent="gray-outline">转存至 115</Button> : episodeRows.length ? <>
          {episodePages > 1 && <div className="flex flex-wrap items-center justify-between gap-3 text-sm text-[--muted]" aria-label="剧集分页">
            <span>第 {episodeNumber(pageEpisodes[0])}–{episodeNumber(pageEpisodes[pageEpisodes.length-1])} 集</span>
            <div className="flex flex-wrap gap-2">
              <Button size="sm" intent="gray-outline" disabled={currentEpisodePage === 0} onClick={() => setEpisodePage(page => Math.max(0, page - 1))}>上一页</Button>
              <Button size="sm" intent="gray-outline" disabled={currentEpisodePage >= episodePages - 1} onClick={() => setEpisodePage(page => Math.min(episodePages - 1, page + 1))}>下一页</Button>
              <form className="flex gap-2" onSubmit={event => {
                event.preventDefault()
                const wanted=Number(new FormData(event.currentTarget).get('page'))
                if (Number.isInteger(wanted) && wanted>=1 && wanted<=episodePages) setEpisodePage(wanted-1)
              }}>
                <TextInput key={currentEpisodePage} type="number" min={1} max={episodePages} name="page" defaultValue={currentEpisodePage+1} aria-label="剧集页码" className="w-16" size="sm" required />
                <Button type="submit" size="sm" intent="gray-outline">跳转</Button>
              </form>
            </div>
          </div>}
          <Carousel opts={{ align: 'start' }} data-entry-episode-carousel>
            <CarouselDotButtons />
            <CarouselContent>{pageEpisodes.map(episode => {
              const number = episodeNumber(episode)
              const owned = directory?.includes(number)
              const verified = Boolean(directory && (destination !== 'cloud' || inventory.data?.verified))
              return <CarouselItem key={`${episode.season_number || ''}-${number}`} className="basis-[85%] sm:basis-[55%] lg:basis-1/3"><EpisodeCard episode={episode} owned={owned} verified={verified} signedIn={!!user} onFiles={owned ? seriesFiles : undefined} onResources={target => openResources(number, target)} /></CarouselItem>
            })}</CarouselContent>
          </Carousel>
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3" data-entry-episode-grid>
            {pageEpisodes.map(episode => {
              const number = episodeNumber(episode)
              const owned = directory?.includes(number)
              const verified = Boolean(directory && (destination !== 'cloud' || inventory.data?.verified))
              return <EpisodeCompactCard key={`compact-${episode.season_number || ''}-${number}`} episode={episode} owned={owned} verified={verified} signedIn={!!user} onFiles={owned ? seriesFiles : undefined} onResources={target => openResources(number, target)} />
            })}
          </div>
        </> : !episodeQuery.isPending && !episodeQuery.data?.refreshing && !episodeQuery.error && <div className="flex flex-wrap items-center gap-3 text-sm text-[--muted]">
          <p>暂无剧集资料</p>
          {episodePage>0 && <Button size="sm" intent="gray-outline" onClick={() => setEpisodePage(page => Math.max(0,page-1))}>上一页</Button>}
        </div>}
      </div>
      {!!people.length && <div className="pt-8 space-y-3"><h3>演职员</h3><div className="grid grid-cols-3 sm:grid-cols-5 lg:grid-cols-8 gap-4">
        {people.map((person, index) => <div key={String(person.id || person.name) + index} className="min-w-0">
          {validImage(person.profile_url) && <SeaImage src={person.profile_url} alt="" className="w-full aspect-[6/8] object-cover rounded-[--radius-md]" />}
          {person.id ? <SeaLink href={'/person/' + person.id} className="line-clamp-2">{person.name}</SeaLink> : <span className="line-clamp-2">{person.name}</span>}
          {person.character && <small className="block line-clamp-2 text-[--muted]">{person.character}</small>}
          {!!person.voice_actors?.length && <small className="block line-clamp-2 text-[--muted]">配音：{person.voice_actors.map(actor => actor.name).join('、')}</small>}
        </div>)}
      </div></div>}
      {!!characters.length && <div className="pt-8 space-y-3"><div className="flex items-center justify-between gap-3"><h3>角色</h3>{characters.length > 12 && <Button size="sm" intent="gray-basic" onClick={() => setShowAllCharacters(value => !value)}>{showAllCharacters ? '收起' : `展开全部（${characters.length}）`}</Button>}</div><div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-8 gap-4">
        {visibleCharacters.map((character, index) => <div key={String(character.id || character.name) + index} className="min-w-0">
          {validImage(character.profile_url) ? <SeaImage src={character.profile_url} alt="" className="w-full aspect-square object-cover rounded-[--radius-md]" /> : <div className="w-full aspect-square rounded-[--radius-md] bg-[--muted]/10" />}
          <span className="block line-clamp-2">{character.name}</span>
          {character.role && <small className="block text-[--muted]">{character.role}</small>}
          <VoiceActors actors={character.voice_actors} />
        </div>)}
      </div></div>}
      {!!work.relations?.length && <RelatedSection title="关联作品" items={work.relations} go={go} />}
      {!!work.recommendations?.length && <RelatedSection title="推荐" items={work.recommendations} go={go} />}
      {!work.recommendations?.length && genres.length>=2 && <div ref={setRelatedAnchor}>
        {relatedVisible && suggestions.isFetching && !similar.length && <Skeleton poster />}
        {similar.length>0 && <RelatedSection title="相关动漫" items={similar} go={go} />}
      </div>}
    </section>
    {resourceOpen && <Suspense fallback={<Skeleton />}><Resources work={work} initialEpisode={resourceOpen.episode} initialDestination={resourceOpen.destination} close={() => setResourceOpen(null)} /></Suspense>}
    {followOpen && <Suspense fallback={<Skeleton />}><Follow work={work} subscription={undefined}
      onSaved={() => { void queries.invalidateQueries({ queryKey:['home-subscriptions'] }) }} close={() => setFollowOpen(false)} /></Suspense>}
    {detail.error && <Notice error={detail.error.message} />}
  </div>
}
