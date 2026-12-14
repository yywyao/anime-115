// Seanime v3.10.5 MediaPageHeaderEntryDetails and episode-card composition
// (GPL-3.0), adapted 2026-11-30 for Anime115's exact work and inventory data.
import { SeaImage } from '@/components/shared/sea-image'
import { Button, IconButton } from '@/components/ui/button'
import { Carousel, CarouselContent, CarouselDotButtons, CarouselItem } from '@/components/ui/carousel'
import { DropdownMenu, DropdownMenuItem } from '@/components/ui/dropdown-menu'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { lazy, Suspense, useEffect, useRef, useState, type ComponentProps } from 'react'
import { BiDotsVerticalRounded } from 'react-icons/bi'
import { LuCalendar, LuFilm, LuPodcast } from 'react-icons/lu'
import { browseGenres, statusLabel } from '../browse-data'
import { BangumiScore } from '../bangumi-score'
import { TextInput } from '@/components/ui/text-input'
import { api, post } from '../api.js'
import { displayTitle, EmptyState, Notice, Skeleton } from '../ui.jsx'
import { MediaPageHeader, MediaPageHeaderDetailsContainer } from '../media/media-page-header-components'
import { CollectionEditor, stateName, useCollectionEntry } from '../collection/collections'
import { MetadataEditor } from '../metadata-editor'
import { ArtworkImage, useArtwork, useArtworkCandidate } from '../artwork'
import { defaultResourceSource, hasMikanSource, resourceIdentity, resourceSearchOptions } from '../business/resource-query.js'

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
  episodes?: Array<{ season_number?: number; episode_number?: number; bangumi_episode_number?: number; bangumi_episode_id?: number | string; name?: string; title?: string; title_zh?: string; air_date?: string; still_candidates?: string[]; still_url?: string; still?: string; still_state?: string; still_is_episode?: boolean; overviewZh?: string; runtime?: number; duration?: number }>
  credits?: { cast?: Credit[]; crew?: Credit[] }
  characters?: Character[]
}
type Actor = { id?: number; name: string; profile_url?: string; profile_candidates?: string[] }
type Credit = Actor & { character?: string; job?: string; voice_actors?: Actor[] }
type Character = Actor & { role?: string; voice_actors?: Actor[] }
type Episode = NonNullable<Work['episodes']>[number]
type EpisodePage = { episodes?: Episode[]; page?: number; page_size?: number; total?: number | null; has_more?: boolean; season?: number | null; source?: string; refreshing?: boolean; incomplete?: boolean }
type Destination = 'cloud' | 'vps' | 'strm'
type Props = { id: string; go: (path: string, options?: { replace?: boolean }) => void; user?: { id: number; is_admin?: boolean } | null }
type Inventory = { verified?: boolean; expected_episodes?: number[]; aired_episodes?: number[]; owned?: Record<string, number[]>; pending?: Record<string, number[]> }
const loadResourceModule = () => import('../business/resources.jsx')
const Resources = lazy(() => loadResourceModule().then(module => ({ default: module.ResourceModal })))
const Follow = lazy(() => import('../business/follow-dialog.jsx').then(module => ({ default: module.FollowModal })))

const titleOf = (work: Work) => displayTitle(work, 'home') || work.title || work.title_original || '未命名作品'

const scoreProviders = [
  { key: 'tmdb', label: 'TMDB', link: /^https:\/\/www\.themoviedb\.org\/(?:movie\/[1-9]\d*|tv\/[1-9]\d*\/season\/\d+(?:\/episode\/[1-9]\d*)?)$/ },
  { key: 'bangumi', label: 'Bangumi', link: /^https:\/\/bgm\.tv\/subject\/([1-9]\d*)$/ },
  { key: 'mal', label: 'MAL', link: /^https:\/\/myanimelist\.net\/anime\/[1-9]\d*$/ },
  { key: 'anilist', label: 'AniList', link: /^https:\/\/anilist\.co\/anime\/[1-9]\d*$/ },
] as const

function ProviderMark({ provider }: { provider: (typeof scoreProviders)[number]['key'] }) {
  if (provider === 'tmdb') return <img src="/provider-logos/tmdb-official.svg" alt="" aria-hidden="true" className="size-5 object-contain" />
  if (provider === 'anilist') return <img src="/provider-logos/anilist.svg" alt="" aria-hidden="true" className="size-5 object-contain" />
  return <span className="text-sm font-bold leading-5">MAL</span>
}

function PlatformScores({ work }: { work: Work }) {
  const ratings = { ...work.rating_sources, ...work.ratings }
  const scores = scoreProviders.flatMap(provider => {
    if (provider.key === 'tmdb' && (work.tmdb_link_conflict || work.tmdb_mapping?.status === 'multiple_works')) return []
    const score = ratings[provider.key]
    const link = work.external_links?.[provider.key] || ''
    const match = provider.link.exec(link)
    return typeof score === 'number' && Number.isFinite(score) && score > 0 && score <= 10 && match
      ? [{ ...provider, score, link, match }] : []
  })
  if (!scores.length) return null
  return <div data-detail-scores className="flex flex-wrap items-center justify-center gap-x-4 gap-y-1 lg:justify-start" aria-label="作品评分">
    {scores.map(item => item.key === 'bangumi'
      ? <BangumiScore key={item.key} score={item.score} bangumiId={item.match[1]} bare className="lg:!text-brand-300" />
      : <a key={item.key} href={item.link} target="_blank" rel="noreferrer"
          aria-label={`打开 ${item.label} 作品页，评分 ${item.score.toFixed(1)}`}
          className="inline-flex min-h-7 items-center gap-1.5 bg-transparent border-0 text-sm font-semibold text-[--foreground] hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-[--ring] lg:text-white">
          <ProviderMark provider={item.key} /><strong className="leading-5">{item.score.toFixed(1)}</strong>
        </a>)}
  </div>
}

function Cover({ work }: { work: Work }) {
  return <ArtworkImage portrait data-media-page-header-entry-details-cover-image candidates={[work.poster_candidates, work.textlessPoster, work.homePoster, work.homePosterFallback]} fallback alt="" fill priority className="object-cover object-center" />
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
  kind: 'person' | 'character'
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

function VoiceActors({ actors }: { actors?: Character['voice_actors'] }) {
  if (!actors?.length) return null
  return <div className="mt-1 space-y-1">{actors.map((actor, index) => <div key={String(actor.id || actor.name) + index} className="flex items-center gap-1.5 text-xs text-[--muted]">
    <span className="min-w-0">配音 {actor.name}</span>
  </div>)}</div>
}

const episodeNumber = (episode: Episode) => Number(episode.bangumi_episode_number || episode.episode_number)
const episodeTitle = (episode: Episode) => {
  const value = String(episode.title_zh || episode.name || episode.title || '').trim()
  return value.replace(new RegExp(`^(第\\s*${episodeNumber(episode)}\\s*集|Episode\\s*${episodeNumber(episode)})$`, 'i'), '').trim()
}
function EpisodeArtwork({ episode, backdrops, className = '' }: { episode: Episode; backdrops: unknown[]; className?: string }) {
  const still = useArtwork([episode.still_candidates, episode.still_url])
  const backdrop = useArtwork(backdrops)
  const src = still.src || backdrop.src
  const isBackdrop = Boolean(src && (!still.src || episode.still_is_episode === false || episode.still_state === 'SEASON_PREVIEW'))
  const fail = still.src ? still.fail : backdrop.fail
  const handlers = useArtworkCandidate(src, fail, { landscape: true })
  const placeholder = ({
    MAPPING_AMBIGUOUS: '剧集映射待核对', NO_STILL: '暂无缩略图',
    UNFETCHED: '缩略图待加载', UPSTREAM_ERROR: '缩略图暂不可用',
  } as Record<string, string>)[episode.still_state || ''] || '暂无缩略图'
  return <div className={'relative aspect-video overflow-hidden rounded-[--radius-md] bg-[--subtle] ' + className}
    data-episode-artwork={src ? (isBackdrop ? 'work-backdrop' : 'episode-still') : 'placeholder'}
    title={isBackdrop ? '作品背景图，非本集剧照' : src ? undefined : placeholder}>
    {src ? <><SeaImage key={src} src={src} alt="" fill loading="lazy" {...handlers}
      className="object-cover transition-transform group-hover/card:scale-105 motion-reduce:transition-none" />
      {isBackdrop && <span className="sr-only">作品背景图，非本集剧照</span>}</>
      : <><LuFilm aria-hidden="true" className="absolute left-1/2 top-1/2 size-6 -translate-x-1/2 -translate-y-1/2 text-[--muted]" /><span className="sr-only">{placeholder}</span></>}
  </div>
}

type EpisodeCardProps = {
  episode: Episode; backdrops: unknown[]; owned?: boolean; verified?: boolean; signedIn: boolean
  onResources: (destination?: Destination) => void
}

function EpisodeMenu({ onResources, signedIn }: Omit<EpisodeCardProps, 'episode' | 'backdrops' | 'verified' | 'owned'>) {
  return <DropdownMenu trigger={<IconButton size="sm" intent="gray-basic" aria-label="剧集操作" icon={<BiDotsVerticalRounded />} />}>
    <DropdownMenuItem onSelect={() => onResources()}>查看资源</DropdownMenuItem>
    {signedIn && <DropdownMenuItem onSelect={() => onResources('cloud')}>转存至 115</DropdownMenuItem>}
    {signedIn && <DropdownMenuItem onSelect={() => onResources('vps')}>下载到 VPS</DropdownMenuItem>}
    {signedIn && <DropdownMenuItem onSelect={() => onResources('strm')}>STRM 入库</DropdownMenuItem>}
  </DropdownMenu>
}

function EpisodeCard({ episode, backdrops, owned, verified, onResources, signedIn }: EpisodeCardProps) {
  const number = episodeNumber(episode)
  const title = episodeTitle(episode)
  const duration = episode.runtime || episode.duration
  return <article className="group/card relative flex flex-col rounded-[--radius-md] overflow-hidden" data-episode-card-container>
    <button type="button" onClick={() => onResources()} aria-label={`查看第 ${number} 集资源`} className="min-w-0 rounded-[--radius-md] text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-[--ring]" data-episode-resource-trigger>
      <div className="relative isolate overflow-hidden rounded-[--radius-md]">
        <EpisodeArtwork episode={episode} backdrops={backdrops} />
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
    <div className="absolute bottom-0 right-0 z-[1]" onClick={event => event.stopPropagation()}><EpisodeMenu onResources={onResources} signedIn={signedIn} /></div>
  </article>
}

function EpisodeCompactCard({ episode, backdrops, owned, verified, onResources, signedIn }: EpisodeCardProps) {
  const number = episodeNumber(episode)
  const title = episodeTitle(episode)
  const duration = episode.runtime || episode.duration
  return <article className="flex min-w-0 gap-3 rounded-[--radius-md] border border-[--border] p-2" data-episode-card-container data-episode-card-compact>
    <button type="button" onClick={() => onResources()} aria-label={`查看第 ${number} 集资源`} className="flex min-w-0 flex-1 items-start gap-3 rounded-[--radius-md] text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-[--ring]" data-episode-resource-trigger>
      <EpisodeArtwork episode={episode} backdrops={backdrops} className="w-28 shrink-0 self-start sm:w-36" />
      <div className="min-w-0 flex-1 space-y-1">
        <div className="flex items-start justify-between gap-2"><strong className="truncate">第 {number} 集{title && ` · ${title}`}</strong>{verified && <small className={owned ? 'shrink-0 text-green-500' : 'shrink-0 text-[--muted]'}>{owned ? '已入库' : '未入库'}</small>}</div>
        {(episode.air_date || duration) && <div className="text-xs text-[--muted]">{episode.air_date}{episode.air_date && duration ? ' · ' : ''}{duration ? `${duration} 分钟` : ''}</div>}
        {episode.overviewZh && <p className="line-clamp-2 text-sm text-[--muted]">{episode.overviewZh}</p>}
      </div>
    </button>
    <div className="shrink-0" onClick={event => event.stopPropagation()}><EpisodeMenu onResources={onResources} signedIn={signedIn} /></div>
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
  const [episodePage, setEpisodePage] = useState(0)
  const work = detail.data
  const resourceId = resourceIdentity(work)
  const mikanLinked = hasMikanSource(work)
  const resourceUser = user?.id
  useEffect(() => {
    if (!resourceId || !resourceUser) return
    const params = { userId: resourceUser, ident: resourceId }
    const primary = mikanLinked ? 'mikan' : 'garden'
    const warm = window.setTimeout(() => {
      void loadResourceModule().catch(() => {})
      void queries.prefetchInfiniteQuery(resourceSearchOptions({ ...params, source: primary }))
      if (mikanLinked) void queries.prefetchInfiniteQuery(resourceSearchOptions({ ...params, source: 'garden' }))
    }, 180)
    return () => window.clearTimeout(warm)
  }, [queries, resourceId, resourceUser, mikanLinked])
  const inventory = useQuery({ queryKey: ['work-inventory', id, user?.id], enabled: Boolean(id && user), queryFn: ({ signal }) => api(`/catalog/inventory?work_id=${encodeURIComponent(id)}`, { signal }) as Promise<Inventory>, staleTime: 15000 })
  const episodeQuery = useQuery({
    queryKey: ['catalogue', 'work-episodes', id, episodePage],
    enabled: Boolean(id && work),
    queryFn: ({ signal }) => api(`/catalog/work/${encodeURIComponent(id)}/episodes?page=${episodePage + 1}&page_size=24`, { signal }) as Promise<EpisodePage>,
    staleTime: 60000,
    refetchInterval: query => query.state.data?.refreshing ? 1200 : false,
  })
  const genres = browseGenres(work?.genres)
  const title = work ? titleOf(work) : ''
  const { src: backdrop, fail: failBackdrop } = useArtwork([work?.textlessBackdrop, work?.backdrop_candidates])
  const overview = (work?.overviewZh || '').replace(/<br\s*\/?\s*>/gi, '\n').replace(/<[^>]*>/g, '')
    .replace(/\s*(?:\[简介原文\]|【简介原文】|（简介原文）|\(简介原文\))\s*$/, '').trim()
  if (detail.isPending) return <Skeleton />
  if (!work) return <EmptyState title={detail.error?.message || '作品不存在'} icon="error" />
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
  const artworkReady = !episodeQuery.isPending && !episodeQuery.data?.refreshing
  const characters = work.characters || []
  const directory = inventory.data?.owned?.cloud
  const openResources = (episode?: Episode, target?: Destination) => {
    if (!user) { go('/login?next=' + encodeURIComponent('/detail/' + encodeURIComponent(id))); return }
    const episodeNo = episode ? episodeNumber(episode) : undefined
    const scope = episode && Number.isInteger(episodeNo) && Number(episodeNo) > 0 ? {
      episode: episodeNo,
      ...(Number.isInteger(episode.season_number) ? { season: episode.season_number } : {}),
      ...(episode.bangumi_episode_id ? { episode_id: episode.bangumi_episode_id } : {}),
    } : {}
    void queries.prefetchInfiniteQuery(resourceSearchOptions({ userId: user.id, ident: resourceId, source: defaultResourceSource(work), scope }))
    setResourceOpen({episode, destination:target || 'cloud'})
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
              <h1 title={title} aria-label={title} tabIndex={0} className="text-[--foreground] dark:text-white lg:text-white font-bold line-clamp-2 focus:line-clamp-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[--ring] pb-1 text-center lg:text-left text-pretty text-[clamp(1.5rem,2.8vw,2.6rem)] leading-tight xl:max-w-[50vw]">{title}</h1>
            </div>
            <div className="flex flex-wrap gap-3 lg:gap-4 items-center justify-center lg:justify-start text-[--foreground] dark:text-gray-100 lg:text-gray-100" data-media-page-header-entry-details-more-info>
              {work.aired_episodes !== undefined && <strong>已播 {work.aired_episodes} 集</strong>}
              {!!episodeCount && <span>共 {episodeCount} 集</span>}
              {date && <span className="inline-flex items-center gap-2"><LuCalendar aria-hidden="true" />{date}{work.release_season && ' · ' + work.release_season + '季'}</span>}
              {currentStatus && <span className="inline-flex items-center gap-2 text-brand-700 dark:text-brand-200 lg:text-brand-200 font-semibold"><LuPodcast aria-hidden="true" />{currentStatus}</span>}
            </div>
            <div className="space-y-2" data-detail-scores-and-genres>
              <PlatformScores work={work} />
              {genres.length > 0 && <div data-detail-genres className="flex flex-wrap items-center justify-center gap-x-3 gap-y-1 lg:justify-start">
                {genres.map(label => <span className="text-[--foreground] dark:text-gray-100 lg:text-gray-100 font-medium" key={label}>{label}</span>)}
              </div>}
            </div>
            {overview && <button type="button" className={`max-w-3xl text-left text-[--foreground] dark:text-gray-100 lg:text-gray-100 dark:hover:text-white lg:hover:text-white leading-relaxed ${overviewOpen ? 'whitespace-pre-line' : 'line-clamp-3'}`} onClick={() => setOverviewOpen(value => !value)} aria-expanded={overviewOpen}>{overview}</button>}
            <div className="flex flex-wrap items-center justify-center gap-2 lg:justify-start" aria-label="作品操作">
              {user && <Button size="sm" intent="gray-outline" rounded onClick={()=>setCollectionOpen(true)}>{collection.data?.collected ? `${stateName(collection.data.state) || '已收藏'} · ${collection.data.progress} 集` : '添加收藏'}</Button>}
            </div>
          </div>
        </div>
      </MediaPageHeaderDetailsContainer>
    </MediaPageHeader>
    <section className="relative z-[4] w-full px-6 pb-[calc(2rem+env(safe-area-inset-bottom))] sm:px-8 lg:pb-12" aria-label="作品内容">
      <div className="flex w-full items-center justify-between flex-wrap gap-2">
        <div className="flex items-center gap-2">
          <Button size="lg" intent="primary" onClick={openFollow}>追番</Button>
          {user?.is_admin && <DropdownMenu trigger={<IconButton intent="gray-subtle" aria-label="更多操作" icon={<BiDotsVerticalRounded />} />}>
            <DropdownMenuItem onSelect={()=>setMetadataOpen(true)}>元数据</DropdownMenuItem>
            <DropdownMenuItem disabled={refreshBusy} onSelect={() => void refreshEpisodeImages()}>重新获取剧集图片</DropdownMenuItem>
          </DropdownMenu>}
        </div>
        <Button size="lg" intent="gray-outline" onClick={() => openResources()}>查看资源</Button>
      </div>
      <div className="pt-6 space-y-6">
        {user && inventory.isPending && <p role="status" className="text-sm text-[--muted]">正在读取库存…</p>}
        {user && directory && inventory.data?.verified && <p className="text-sm text-[--muted]">已入库 {new Set(directory).size} 集</p>}
        {(episodeQuery.isPending || episodeQuery.data?.refreshing) && !episodeRows.length && <Skeleton count={2} />}
        {episodeQuery.error && <><Notice error={episodeQuery.error.message} /><Button size="sm" intent="gray-outline" onClick={() => episodeQuery.refetch()}>重试</Button></>}
        {episodeQuery.data?.incomplete && <p role="status" className="text-sm text-[--muted]">
          {episodeQuery.data.refreshing ? '正在补充剧集资料…' : '本页部分剧集资料暂不可用'}
        </p>}
        {refreshMessage && <p role="status" className="text-sm text-[--muted]">{refreshMessage}</p>}
        {refreshError && <Notice error={refreshError} />}
        {episodeRows.length ? <>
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
              const verified = Boolean(directory && inventory.data?.verified)
              return <CarouselItem key={`${episode.season_number || ''}-${number}`} className="basis-[85%] sm:basis-[55%] lg:basis-1/3"><EpisodeCard episode={episode} backdrops={[work.textlessBackdrop, work.backdrop_candidates]} owned={owned} verified={verified} signedIn={!!user} onResources={target => openResources(episode, target)} /></CarouselItem>
            })}</CarouselContent>
          </Carousel>
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3" data-entry-episode-grid>
            {pageEpisodes.map(episode => {
              const number = episodeNumber(episode)
              const owned = directory?.includes(number)
              const verified = Boolean(directory && inventory.data?.verified)
              return <EpisodeCompactCard key={`compact-${episode.season_number || ''}-${number}`} episode={episode} backdrops={[work.textlessBackdrop, work.backdrop_candidates]} owned={owned} verified={verified} signedIn={!!user} onResources={target => openResources(episode, target)} />
            })}
          </div>
        </> : !episodeQuery.isPending && !episodeQuery.data?.refreshing && !episodeQuery.error && <div className="flex flex-wrap items-center gap-3 text-sm text-[--muted]">
          <p>暂无剧集资料</p>
          {episodePage>0 && <Button size="sm" intent="gray-outline" onClick={() => setEpisodePage(page => Math.max(0,page-1))}>上一页</Button>}
        </div>}
      </div>
      {!!characters.length && <div className="pt-8 space-y-3"><h3>角色</h3>
        <div data-character-row role="region" aria-label="角色" tabIndex={0}
          className="flex gap-4 overflow-x-auto overscroll-x-contain snap-x pb-2">
        {characters.map((character, index) => <div key={String(character.id || character.name) + index}
          className="min-w-0 shrink-0 basis-[40%] snap-start sm:basis-[22%] lg:basis-[calc((100%-7rem)/8)]">
          <DeferredArtworkImage active={artworkReady} kind="character" frameClassName="relative w-full aspect-square overflow-hidden rounded-[--radius-md] bg-[--muted]/10" data-character-image candidates={[character.profile_candidates, character.profile_url]} fallback alt="" fill className="object-cover object-top" />
          <span className="block line-clamp-2">{character.name}</span>
          {character.role && <small className="block text-[--muted]">{character.role}</small>}
          <VoiceActors actors={character.voice_actors} />
        </div>)}
      </div></div>}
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
