// Seanime v3.10.5 MediaPageHeaderEntryDetails and episode-card composition
// (GPL-3.0), adapted 2026-11-30 for Anime115's exact work and inventory data.
import { SeaImage } from '@/components/shared/sea-image'
import { SeaLink } from '@/components/shared/sea-link'
import { Button, IconButton } from '@/components/ui/button'
import { Carousel, CarouselContent, CarouselDotButtons, CarouselItem } from '@/components/ui/carousel'
import { DropdownMenu, DropdownMenuItem } from '@/components/ui/dropdown-menu'
import { StaticTabs } from '@/components/ui/tabs'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { lazy, Suspense, useEffect, useRef, useState, type ComponentProps } from 'react'
import { BiDotsVerticalRounded } from 'react-icons/bi'
import { LuCalendar, LuExternalLink, LuFilm, LuPodcast } from 'react-icons/lu'
import { browseGenres, mapWork, statusLabel, useSeason, type BrowseWork } from '../browse-data'
import { bangumiSubjectId } from '../business/provider-identifiers.mjs'
import { BangumiScore } from '../bangumi-score'
import { TextInput } from '@/components/ui/text-input'
import { api, post } from '../api.js'
import { displayTitle, EmptyState, Notice, Skeleton } from '../ui.jsx'
import { MediaPageHeader, MediaPageHeaderDetailsContainer } from '../media/media-page-header-components'
import { MediaEntryCardContainer, MediaEntryCardTitleSection } from '../media/media-entry-card-components'
import { MediaEntryCard } from '../discover/discover-trending'
import { CollectionEditor, stateName, useCollectionEntry } from '../collection/collections'
import { MetadataEditor } from '../metadata-editor'
import { ArtworkImage, useArtwork } from '../artwork'

type RatingMap = Record<string, number>
type Work = {
  id?: number | string; canonical_id?: string; mikan_id?: number | string; title?: string; homeTitle?: string; tmdbTitle?: string
  bangumiId?: string | number; bangumi_id?: string | number; provider_ids?: Record<string, string | number>
  tmdb_mapping?: { type?: string; id?: number | string; season?: number; status?: string }; tmdb_link_conflict?: boolean
  external_links?: Record<string,string>
  title_original?: string; year?: number; overviewZh?: string; air_date?: string; first_air_date?: string
  homePoster?: string; homePosterFallback?: string; mikan_poster_url?: string; poster_url?: string
  textlessPoster?: string; textlessBackdrop?: string; poster_candidates?: string[]; backdrop_candidates?: string[]; logo_candidates?: string[]
  textlessPosterState?: { verified?: boolean; placeholder?: boolean; reason?: string }
  detail_artwork?: { backdrops?: string[]; logos?: string[]; logo_language?: string }
  genres?: Array<string | { name: string }>; ratings?: RatingMap; rating_sources?: RatingMap
  metadata_pending?: boolean
  status?: string; release_season?: string; defaultSeason?: number
  aired_episodes?: number; total_episodes?: number
  seasons?: Array<{ season_number: number; episode_count?: number }>
  episodes?: Array<{ season_number?: number; episode_number?: number; bangumi_episode_number?: number; bangumi_episode_id?: number | string; name?: string; title?: string; title_zh?: string; air_date?: string; still_candidates?: string[]; still_url?: string; still?: string; still_state?: string; overviewZh?: string; runtime?: number; duration?: number }>
  credits?: { cast?: Credit[]; crew?: Credit[] }
  characters?: Character[]
  relations?: Related[]
  recommendations?: Related[]
  production_companies?: Array<{ id?: number; name: string; logo_url?: string }>
}
type Actor = { id?: number; name: string; profile_url?: string; profile_candidates?: string[] }
type Credit = Actor & { character?: string; job?: string; voice_actors?: Actor[] }
type Character = Actor & { role?: string; voice_actors?: Actor[] }
type Related = { id?: string; provider_id?: string; bangumi_id?: string | null; title: string; relation?: string; poster_url?: string; textlessPoster?: string; homePoster?: string; homePosterFallback?: string; poster_candidates?: string[]; backdrop_candidates?: string[]; ratings?: RatingMap; genres?: string[]; status?: string | null; release_season?: string | null; year?: number; browseWork?: BrowseWork }
type Episode = NonNullable<Work['episodes']>[number]
type EpisodePage = { episodes?: Episode[]; page?: number; page_size?: number; total?: number | null; has_more?: boolean; season?: number | null; source?: string; refreshing?: boolean; incomplete?: boolean }
type Destination = 'cloud' | 'vps' | 'strm'
type Props = { id: string; go: (path: string, options?: { replace?: boolean }) => void; user?: { id: number; is_admin?: boolean } | null }
type Inventory = { verified?: boolean; expected_episodes?: number[]; aired_episodes?: number[]; owned?: Record<string, number[]>; pending?: Record<string, number[]> }
const Resources = lazy(() => import('../business/resources.jsx').then(module => ({ default: module.ResourceModal })))
const Follow = lazy(() => import('../business/follow-dialog.jsx').then(module => ({ default: module.FollowModal })))

const titleOf = (work: Work) => displayTitle(work, 'home') || work.title || work.title_original || '未命名作品'

function Cover({ work }: { work: Work }) {
  return <ArtworkImage data-media-page-header-entry-details-cover-image candidates={[work.poster_candidates, work.textlessPoster, work.homePoster, work.homePosterFallback]} fallback alt="" fill priority className="object-cover object-center" />
}

const deferredArtworkCallbacks = new Map<Element, () => void>()
let deferredArtworkObserver: IntersectionObserver | null = null

function observeDeferredArtwork(target: Element, onVisible: () => void) {
  if (typeof IntersectionObserver === 'undefined') {
    onVisible()
    return () => {}
  }
  if (!deferredArtworkObserver) {
    deferredArtworkObserver = new IntersectionObserver(entries => {
      const observer = deferredArtworkObserver
      for (const entry of entries) {
        if (!entry.isIntersecting) continue
        const callback = deferredArtworkCallbacks.get(entry.target)
        deferredArtworkCallbacks.delete(entry.target)
        observer?.unobserve(entry.target)
        callback?.()
      }
      if (deferredArtworkCallbacks.size === 0 && observer) {
        observer.disconnect()
        if (deferredArtworkObserver === observer) deferredArtworkObserver = null
      }
    }, { rootMargin: '160px 0px' })
  }
  deferredArtworkCallbacks.set(target, onVisible)
  deferredArtworkObserver.observe(target)
  return () => {
    deferredArtworkCallbacks.delete(target)
    deferredArtworkObserver?.unobserve(target)
    if (deferredArtworkCallbacks.size === 0 && deferredArtworkObserver) {
      deferredArtworkObserver.disconnect()
      deferredArtworkObserver = null
    }
  }
}

type DeferredArtworkProps = ComponentProps<typeof ArtworkImage> & {
  frameClassName: string
  kind: 'person' | 'character' | 'voice-actor'
  active: boolean
}

function DeferredArtworkImage({ frameClassName, kind, active, ...imageProps }: DeferredArtworkProps) {
  const frameRef = useRef<HTMLDivElement>(null)
  const [visible, setVisible] = useState(false)
  useEffect(() => {
    if (!active) return
    const target = frameRef.current
    if (!target) return
    return observeDeferredArtwork(target, () => setVisible(true))
  }, [active])
  return <div ref={frameRef} className={frameClassName} data-deferred-artwork={kind}>
    {visible && <ArtworkImage {...imageProps} loading="eager" />}
  </div>
}

function VoiceActors({ actors, artworkReady }: { actors?: Character['voice_actors']; artworkReady: boolean }) {
  if (!actors?.length) return null
  return <div className="mt-1 space-y-1">{actors.map((actor, index) => <div key={String(actor.id || actor.name) + index} className="flex items-center gap-1.5 text-xs text-[--muted]">
    <DeferredArtworkImage active={artworkReady} kind="voice-actor" frameClassName="relative size-7 shrink-0 overflow-hidden rounded-full bg-[--muted]/10" candidates={[actor.profile_candidates, actor.profile_url]} fallback alt="" fill className="object-cover" />
    <span className="min-w-0">配音 {actor.name}</span>
  </div>)}</div>
}

const episodeNumber = (episode: Episode) => Number(episode.bangumi_episode_number || episode.episode_number)
const episodeTitle = (episode: Episode) => {
  const value = String(episode.title_zh || episode.name || episode.title || '').trim()
  return value.replace(new RegExp(`^(第\\s*${episodeNumber(episode)}\\s*集|Episode\\s*${episodeNumber(episode)})$`, 'i'), '').trim()
}
function RelatedSection({ title, items }: { title: string; items: Related[]; go?: Props['go'] }) {
  return <div className="pt-8 space-y-3"><h3>{title}</h3><div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-6 gap-4">
    {items.map((item, index) => {
      const localWork = item.browseWork || (item.id ? mapWork({
        id: item.id, title: item.title, homeTitle: item.title,
        bangumi_id: item.bangumi_id || undefined,
        poster_candidates: item.poster_candidates, backdrop_candidates: item.backdrop_candidates,
        textlessPoster: item.textlessPoster, homePoster: item.homePoster, homePosterFallback: item.homePosterFallback,
        poster_url: item.poster_url, ratings: item.ratings, genres: item.genres,
        status: item.status || undefined, release_season: item.release_season || undefined, year: item.year,
      }) : null)
      if (localWork) {
        return <div key={String(localWork.id) + index} className="relative">
          <MediaEntryCard work={localWork} showStatus={false} />
          {item.relation && item.relation !== 'recommendation' && item.relation !== 'relation' && <span className="pointer-events-none absolute right-2 top-2 z-10 rounded-full bg-black/70 px-2 py-1 text-xs text-white">{item.relation}</span>}
        </div>
      }
      return <div key={String(item.provider_id || item.title) + index}><MediaEntryCardContainer className="h-full">
        <div className="relative overflow-hidden rounded-[--radius] aspect-[6/8] bg-[--muted]/10">
          <ArtworkImage candidates={[item.poster_candidates, item.textlessPoster, item.homePoster, item.homePosterFallback, item.poster_url]} fallback alt="" fill loading="lazy" className="object-cover" />
          <div className="absolute inset-x-0 bottom-0 h-2/5 bg-gradient-to-t from-black/80 to-transparent" />
          {item.relation && item.relation !== 'recommendation' && item.relation !== 'relation' && <span className="absolute right-2 top-2 rounded-full bg-black/70 px-2 py-1 text-xs text-white">{item.relation}</span>}
        </div>
        <MediaEntryCardTitleSection title={item.title} year={item.year} />
      </MediaEntryCardContainer></div>
    })}
  </div></div>
}

function EpisodeArtwork({ episode, className = '' }: { episode: Episode; className?: string }) {
  const { src, fail } = useArtwork([episode.still_candidates, episode.still_url, episode.still])
  const placeholder = ({
    MAPPING_AMBIGUOUS: '剧集映射待核对', NO_STILL: '暂无缩略图',
    UNFETCHED: '缩略图待加载', UPSTREAM_ERROR: '缩略图暂不可用',
  } as Record<string, string>)[episode.still_state || ''] || '暂无缩略图'
  return <div className={'relative aspect-video overflow-hidden rounded-[--radius-md] bg-[--subtle] ' + className}
    title={src ? undefined : placeholder}>
    {src ? <SeaImage key={src} src={src} alt="" fill loading="lazy" onError={fail}
      className="object-cover transition-transform group-hover/card:scale-105 motion-reduce:transition-none" />
      : <><LuFilm aria-hidden="true" className="absolute left-1/2 top-1/2 size-6 -translate-x-1/2 -translate-y-1/2 text-[--muted]" /><span className="sr-only">{placeholder}</span></>}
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
    <button type="button" onClick={() => onResources()} aria-label={`查看第 ${number} 集资源`} className="min-w-0 rounded-[--radius-md] text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-[--ring]" data-episode-resource-trigger>
      <div className="relative isolate overflow-hidden rounded-[--radius-md]">
        <EpisodeArtwork episode={episode} />
        <div className="absolute inset-x-0 bottom-0 h-2/5 bg-gradient-to-t from-black/80 to-transparent" />
        <span className="absolute bottom-2 left-2 rounded bg-black/70 px-2 py-1 text-sm text-white">第 {number} 集</span>
      </div>
      <div className="min-w-0 space-y-1 py-2 pr-10">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">{title && <strong className="block truncate" title={title}>{title}</strong>}</div>
          {verified && <small className={owned ? 'shrink-0 text-green-500' : 'shrink-0 text-[--muted]'}>{owned ? '已入库' : '未入库'}</small>}
        </div>
        {(episode.air_date || duration) && <div className="flex flex-wrap gap-x-3 text-sm text-[--muted]">{episode.air_date && <span>{episode.air_date}</span>}{duration && <span>{duration} 分钟</span>}</div>}
        {episode.overviewZh && <p className="line-clamp-3 text-sm text-[--muted]">{episode.overviewZh}</p>}
      </div>
    </button>
    <div className="absolute bottom-0 right-0 z-[1]" onClick={event => event.stopPropagation()}><EpisodeMenu onResources={onResources} onFiles={onFiles} signedIn={signedIn} /></div>
  </article>
}

function EpisodeCompactCard({ episode, owned, verified, onResources, onFiles, signedIn }: EpisodeCardProps) {
  const number = episodeNumber(episode)
  const title = episodeTitle(episode)
  const duration = episode.runtime || episode.duration
  return <article className="flex min-w-0 gap-3 rounded-[--radius-md] border border-[--border] p-2" data-episode-card-container data-episode-card-compact>
    <button type="button" onClick={() => onResources()} aria-label={`查看第 ${number} 集资源`} className="flex min-w-0 flex-1 items-start gap-3 rounded-[--radius-md] text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-[--ring]" data-episode-resource-trigger>
      <EpisodeArtwork episode={episode} className="w-28 shrink-0 self-start sm:w-36" />
      <div className="min-w-0 flex-1 space-y-1">
        <div className="flex items-start justify-between gap-2"><strong className="truncate">第 {number} 集{title && ` · ${title}`}</strong>{verified && <small className={owned ? 'shrink-0 text-green-500' : 'shrink-0 text-[--muted]'}>{owned ? '已入库' : '未入库'}</small>}</div>
        {(episode.air_date || duration) && <div className="text-xs text-[--muted]">{episode.air_date}{episode.air_date && duration ? ' · ' : ''}{duration ? `${duration} 分钟` : ''}</div>}
        {episode.overviewZh && <p className="line-clamp-2 text-sm text-[--muted]">{episode.overviewZh}</p>}
      </div>
    </button>
    <div className="shrink-0" onClick={event => event.stopPropagation()}><EpisodeMenu onResources={onResources} onFiles={onFiles} signedIn={signedIn} /></div>
  </article>
}

export function DetailPage({ id, go, user }: Props) {
  const queries = useQueryClient()
  const detail = useQuery({ queryKey: ['catalogue', 'work', id], enabled: Boolean(id), queryFn: ({ signal }) => api(`/catalog/work/${encodeURIComponent(id)}?episodes=0`, { signal }) as Promise<Work>, refetchInterval: query => query.state.data?.metadata_pending ? 1500 : false })
  const [resourceOpen, setResourceOpen] = useState<{ episode?: Episode; destination?: Destination } | null>(null)
  const [followOpen, setFollowOpen] = useState(false)
  const [collectionOpen, setCollectionOpen] = useState(false)
  const [metadataOpen, setMetadataOpen] = useState(false)
  const [refreshMessage, setRefreshMessage] = useState('')
  const [refreshError, setRefreshError] = useState('')
  const [refreshBusy, setRefreshBusy] = useState(false)
  const collection = useCollectionEntry(user?.id,id)
  const [overviewOpen, setOverviewOpen] = useState(false)
  const [source, setSource] = useState<'115' | 'vps' | 'strm' | 'resources'>(()=>new URLSearchParams(location.search).get('source')==='resources'?'resources':'115')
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
  const { src: backdrop, fail: failBackdrop } = useArtwork([work?.backdrop_candidates, work?.textlessBackdrop, work?.detail_artwork?.backdrops])
  const overview = (work?.overviewZh || '').replace(/<br\s*\/?\s*>/gi, '\n').replace(/<[^>]*>/g, '').trim()
  if (detail.isPending) return <Skeleton />
  if (!work) return <EmptyState title={detail.error?.message || '作品不存在'} icon="error" />
  const ratings = work.ratings || work.rating_sources
  const providerLinks = Object.entries(work.external_links || {}).filter(([,link])=>link.startsWith('https://'))
  const platformNames: Record<string,string> = {bangumi:'Bangumi',tmdb:'TMDB',mal:'MyAnimeList',anilist:'AniList',anidb:'AniDB'}
  async function refreshEpisodeImages() {
    if(refreshBusy)return
    setRefreshMessage('');setRefreshError('');setRefreshBusy(true)
    try {
      const result=await post(`/catalog/work/${encodeURIComponent(id)}/episodes/refresh`)
      await queries.invalidateQueries({queryKey:['catalogue','work-episodes',id]})
      setRefreshMessage(result.stills ? `已核对 ${result.stills} 张缩略图` : '上游暂无缩略图')
    } catch (error) {setRefreshError((error as Error).message)} finally {setRefreshBusy(false)}
  }
  const date = work.air_date || work.first_air_date || (work.year ? String(work.year) : '')
  const currentStatus = statusLabel(work.status)
  const episodeCount = work.total_episodes
  const episodePageSize = episodeQuery.data?.page_size || 24
  const episodeRows = (episodeQuery.data?.episodes || []).filter(item => Number.isInteger(episodeNumber(item)) && episodeNumber(item) > 0)
  const episodeTotal = episodeQuery.data?.total
  const currentEpisodePage = episodePage
  const hasNextEpisodes = Boolean(episodeQuery.data?.has_more)
  const episodePages = typeof episodeTotal === 'number' ? Math.max(1, Math.ceil(episodeTotal / episodePageSize)) :
    currentEpisodePage+1+Number(hasNextEpisodes)
  const pageEpisodes = episodeRows
  const artworkReady = source === 'resources' || (!episodeQuery.isPending && !episodeQuery.data?.refreshing)
  const characters = work.characters || []
  const visibleCharacters = showAllCharacters ? characters : characters.slice(0, 12)
  const people = [...(work.credits?.cast || []), ...(work.credits?.crew || [])].slice(0, 16)
  const excluded = new Set([id, String(work.id), String(work.canonical_id), ...(work.relations || []).map(row => row.id)])
  const similar = (suggestions.data?.works || []).map(mapWork).flatMap(item => {
    if (!item?.poster || excluded.has(item.id)) return []
    const common = item.genres.filter(genre => genres.includes(genre)).length
    return common >= 2 ? [{ item, common }] : []
  }).sort((a,b) => b.common - a.common || (b.item.ratings.bangumi ?? 0) - (a.item.ratings.bangumi ?? 0))
    .slice(0,12).map(({ item }) => ({ id: item.id, title: item.chineseTitle || item.title, poster_candidates: item.posterCandidates, backdrop_candidates: item.backdropCandidates, poster_url: item.poster, year: item.year, browseWork: item }))
  const destination = source === '115' ? 'cloud' : source
  const directory = destination !== 'resources' ? inventory.data?.owned?.[destination] : undefined
  const seriesFiles = () => go('/library?tab=files&work_id=' + encodeURIComponent(String(work.canonical_id || work.id || id)))
  const openResources = (episode?: Episode, target?: Destination) => {
    if (!user) { go('/login?next=' + encodeURIComponent('/detail/' + encodeURIComponent(id))); return }
    setResourceOpen({episode, destination:target || (destination==='resources'?'cloud':destination)})
  }
  const openFollow = () => {
    if (!user) { go('/login?next=' + encodeURIComponent('/detail/' + encodeURIComponent(id))); return }
    setFollowOpen(true)
  }
  return <div className="relative min-h-dvh" data-anime115-detail>
    <MediaPageHeader backgroundImage={backdrop} onError={failBackdrop}>
      <MediaPageHeaderDetailsContainer>
        <div className="flex flex-col lg:flex-row gap-8" data-media-page-header-entry-details>
          <div data-media-page-header-entry-details-cover-image-container className="flex-none aspect-[6/8] max-w-[150px] mx-auto lg:m-0 h-auto sm:max-w-[200px] lg:max-w-[270px] w-full relative rounded-[--radius-md] overflow-hidden bg-[--background] shadow-md block">
            <Cover work={work} />
          </div>
          <div data-media-page-header-entry-details-content className="min-w-0 space-y-2 lg:space-y-3 dark:[text-shadow:_0_1px_10px_rgb(0_0_0_/_80%)] lg:[text-shadow:_0_1px_10px_rgb(0_0_0_/_80%)]">
            <div className="space-y-2" data-media-page-header-entry-details-title-container>
              <h1 title={title} aria-label={title} className="text-[--foreground] dark:text-white lg:text-white font-bold line-clamp-2 pb-1 text-center lg:text-left text-pretty text-[clamp(1.5rem,2.8vw,2.6rem)] leading-tight xl:max-w-[50vw]">{title}</h1>
              <ArtworkImage data-title-logo candidates={[work.logo_candidates, work.detail_artwork?.logo_language === 'ja' ? work.detail_artwork.logos : []]} alt="" className="mx-auto max-h-20 max-w-[min(16rem,75vw)] object-contain drop-shadow-[0_2px_10px_rgba(0,0,0,0.8)] lg:mx-0" />
            </div>
            <div className="flex flex-wrap gap-3 lg:gap-4 items-center justify-center lg:justify-start text-[--foreground] dark:text-gray-100 lg:text-gray-100" data-media-page-header-entry-details-more-info>
              {work.aired_episodes !== undefined && <strong>已播 {work.aired_episodes} 集</strong>}
              {!!episodeCount && <span>共 {episodeCount} 集</span>}
              {date && <span className="inline-flex items-center gap-2"><LuCalendar aria-hidden="true" />{date}{work.release_season && ' · ' + work.release_season + '季'}</span>}
              {currentStatus && <span className="inline-flex items-center gap-2 text-brand-700 dark:text-brand-200 lg:text-brand-200 font-semibold"><LuPodcast aria-hidden="true" />{currentStatus}</span>}
            </div>
            <div className="flex flex-wrap items-center justify-center gap-3 lg:justify-start"><BangumiScore score={ratings?.bangumi} bangumiId={bangumiSubjectId(work)} className="lg:!border-white/20 lg:!text-brand-300" />{genres.map(label => <span className="text-[--foreground] dark:text-gray-100 lg:text-gray-100 font-medium" key={label}>{label}</span>)}</div>
            {!!work.production_companies?.length && <p className="text-sm text-[--foreground] dark:text-gray-100/90 lg:text-gray-100/90 text-center lg:text-left">{work.production_companies.map(entry => entry.name).join(' · ')}</p>}
            {overview && <button type="button" className={`max-w-3xl text-left text-[--foreground] dark:text-gray-100 lg:text-gray-100 dark:hover:text-white lg:hover:text-white leading-relaxed ${overviewOpen ? 'whitespace-pre-line' : 'line-clamp-3'}`} onClick={() => setOverviewOpen(value => !value)} aria-expanded={overviewOpen}>{overview}</button>}
            <div className="flex flex-wrap items-center justify-center gap-2 lg:justify-start" aria-label="作品操作">
              {user && <Button size="sm" intent="gray-outline" rounded onClick={()=>setCollectionOpen(true)}>{collection.data?.collected ? `${stateName(collection.data.state) || '已收藏'} · ${collection.data.progress} 集` : '添加收藏'}</Button>}
              {providerLinks.map(([provider,link])=> <a key={provider} className="inline-flex items-center gap-1 rounded-full border border-white/15 bg-black/45 px-2.5 py-1 text-xs font-medium text-gray-100 hover:bg-black/70 hover:text-white" href={link} target="_blank" rel="noreferrer">{platformNames[provider]} <LuExternalLink aria-hidden /></a>)}
            </div>
          </div>
        </div>
      </MediaPageHeaderDetailsContainer>
    </MediaPageHeader>
    <section className="relative z-[4] w-full px-6 pb-12 sm:px-8" aria-label="作品内容">
      <div className="flex w-full items-center justify-between flex-wrap gap-2">
        <DropdownMenu trigger={<IconButton intent="gray-subtle" aria-label="更多操作" icon={<BiDotsVerticalRounded />} />}>
          <DropdownMenuItem onSelect={() => openResources()}>查看资源</DropdownMenuItem>
          <DropdownMenuItem onSelect={openFollow}>添加追番</DropdownMenuItem>
          {user?.is_admin && <DropdownMenuItem onSelect={()=>setMetadataOpen(true)}>元数据</DropdownMenuItem>}
          {user?.is_admin && <DropdownMenuItem disabled={refreshBusy} onSelect={() => void refreshEpisodeImages()}>重新获取剧集图片</DropdownMenuItem>}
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
        {source!=='resources' && episodeQuery.data?.incomplete && <p role="status" className="text-sm text-[--muted]">
          {episodeQuery.data.refreshing ? '正在补充剧集资料…' : '本页部分剧集资料暂不可用'}
        </p>}
        {refreshMessage && <p role="status" className="text-sm text-[--muted]">{refreshMessage}</p>}
        {refreshError && <Notice error={refreshError} />}
        {source === 'resources' ? <Button onClick={() => openResources()} intent="gray-outline">选择资源</Button> : episodeRows.length ? <>
          {episodePages > 1 && <div className="flex flex-wrap items-center justify-between gap-3 text-sm text-[--muted]" aria-label="剧集分页">
            <span>第 {episodeNumber(pageEpisodes[0])}–{episodeNumber(pageEpisodes[pageEpisodes.length-1])} 集</span>
            <div className="flex flex-wrap gap-2">
              <Button size="sm" intent="gray-outline" disabled={currentEpisodePage === 0} onClick={() => setEpisodePage(page => Math.max(0, page - 1))}>上一页</Button>
              <Button size="sm" intent="gray-outline" disabled={!hasNextEpisodes} onClick={() => setEpisodePage(page => page + 1)}>下一页</Button>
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
          <Carousel opts={{ align: 'start' }} className="md:pt-8" data-entry-episode-carousel>
            <CarouselDotButtons className="!top-0" />
            <CarouselContent>{pageEpisodes.map(episode => {
              const number = episodeNumber(episode)
              const owned = directory?.includes(number)
              const verified = Boolean(directory && (destination !== 'cloud' || inventory.data?.verified))
              return <CarouselItem key={`${episode.season_number || ''}-${number}`} className="basis-[85%] sm:basis-[55%] lg:basis-1/3"><EpisodeCard episode={episode} owned={owned} verified={verified} signedIn={!!user} onFiles={owned ? seriesFiles : undefined} onResources={target => openResources(episode, target)} /></CarouselItem>
            })}</CarouselContent>
          </Carousel>
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3" data-entry-episode-grid>
            {pageEpisodes.map(episode => {
              const number = episodeNumber(episode)
              const owned = directory?.includes(number)
              const verified = Boolean(directory && (destination !== 'cloud' || inventory.data?.verified))
              return <EpisodeCompactCard key={`compact-${episode.season_number || ''}-${number}`} episode={episode} owned={owned} verified={verified} signedIn={!!user} onFiles={owned ? seriesFiles : undefined} onResources={target => openResources(episode, target)} />
            })}
          </div>
        </> : !episodeQuery.isPending && !episodeQuery.data?.refreshing && !episodeQuery.error && <div className="flex flex-wrap items-center gap-3 text-sm text-[--muted]">
          <p>暂无剧集资料</p>
          {episodePage>0 && <Button size="sm" intent="gray-outline" onClick={() => setEpisodePage(page => Math.max(0,page-1))}>上一页</Button>}
        </div>}
      </div>
      {!!people.length && <div className="pt-8 space-y-3"><h3>演职员</h3><div className="grid grid-cols-3 sm:grid-cols-5 lg:grid-cols-8 gap-4">
        {people.map((person, index) => <div key={String(person.id || person.name) + index} className="min-w-0">
          <DeferredArtworkImage active={artworkReady} kind="person" frameClassName="relative w-full aspect-[6/8] overflow-hidden rounded-[--radius-md] bg-[--muted]/10" candidates={[person.profile_candidates, person.profile_url]} fallback alt="" fill className="object-cover" />
          {person.id ? <SeaLink href={'/person/' + person.id} className="line-clamp-2">{person.name}</SeaLink> : <span className="line-clamp-2">{person.name}</span>}
          {person.character && <small className="block line-clamp-2 text-[--muted]">{person.character}</small>}
          {person.job && <small className="block text-[--muted]">{person.job}</small>}
          <VoiceActors artworkReady={artworkReady} actors={person.voice_actors} />
        </div>)}
      </div></div>}
      {!!characters.length && <div className="pt-8 space-y-3"><div className="flex items-center justify-between gap-3"><h3>角色</h3>{characters.length > 12 && <Button size="sm" intent="gray-basic" onClick={() => setShowAllCharacters(value => !value)}>{showAllCharacters ? '收起' : `展开全部（${characters.length}）`}</Button>}</div><div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-8 gap-4">
        {visibleCharacters.map((character, index) => <div key={String(character.id || character.name) + index} className="min-w-0">
          <DeferredArtworkImage active={artworkReady} kind="character" frameClassName="relative w-full aspect-square overflow-hidden rounded-[--radius-md] bg-[--muted]/10" data-character-image candidates={[character.profile_candidates, character.profile_url]} fallback alt="" fill className="object-cover object-top" />
          <span className="block line-clamp-2">{character.name}</span>
          {character.role && <small className="block text-[--muted]">{character.role}</small>}
          <VoiceActors artworkReady={artworkReady} actors={character.voice_actors} />
        </div>)}
      </div></div>}
      {!!work.relations?.length && <RelatedSection title="关联作品" items={work.relations} go={go} />}
      {!!work.recommendations?.length && <RelatedSection title="推荐" items={work.recommendations} go={go} />}
      {!work.recommendations?.length && genres.length>=2 && <div ref={setRelatedAnchor}>
        {relatedVisible && suggestions.isFetching && !similar.length && <Skeleton poster />}
        {similar.length>0 && <RelatedSection title="相关动漫" items={similar} go={go} />}
      </div>}
    </section>
    {resourceOpen && <Suspense fallback={<Skeleton />}><Resources work={work} episodeInfo={resourceOpen.episode} initialEpisode={resourceOpen.episode ? episodeNumber(resourceOpen.episode) : undefined} initialDestination={resourceOpen.destination} close={() => setResourceOpen(null)} /></Suspense>}
    {collectionOpen && user && <CollectionEditor uid={user.id} work={{id,title}} close={()=>setCollectionOpen(false)} />}
    {metadataOpen && user?.is_admin && <MetadataEditor workId={id} open={metadataOpen} onClose={()=>setMetadataOpen(false)}
      onSaved={()=>{void detail.refetch();void episodeQuery.refetch()}} />}
    {followOpen && <Suspense fallback={<Skeleton />}><Follow work={work} subscription={undefined}
      onSaved={() => { void queries.invalidateQueries({ queryKey:['home-subscriptions'] }) }} close={() => setFollowOpen(false)} /></Suspense>}
    {detail.error && <Notice error={detail.error.message} />}
  </div>
}
