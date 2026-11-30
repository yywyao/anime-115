// Seanime v3.10.5 MediaPageHeaderEntryDetails and episode-card composition
// (GPL-3.0), adapted 2026-11-30 for Anime115's exact work and inventory data.
import { SeaImage } from '@/components/shared/sea-image'
import { SeaLink } from '@/components/shared/sea-link'
import { Button, IconButton } from '@/components/ui/button'
import { Carousel, CarouselContent, CarouselDotButtons, CarouselItem } from '@/components/ui/carousel'
import { DropdownMenu, DropdownMenuItem } from '@/components/ui/dropdown-menu'
import { StaticTabs } from '@/components/ui/tabs'
import { useQuery } from '@tanstack/react-query'
import { lazy, Suspense, useMemo, useState } from 'react'
import { BiDotsVerticalRounded } from 'react-icons/bi'
import { LuCalendar, LuPodcast } from 'react-icons/lu'
import { genreLabel, statusLabel } from '../browse-data'
import { api } from '../api.js'
import { displayTitle, EmptyState, Notice, Skeleton } from '../ui.jsx'
import { MediaPageHeader, MediaPageHeaderDetailsContainer } from '../media/media-page-header-components'

type RatingMap = Record<string, number>
type Work = {
  id?: number | string; canonical_id?: string; mikan_id?: number | string; title?: string; homeTitle?: string; tmdbTitle?: string
  title_original?: string; year?: number; overviewZh?: string; air_date?: string; first_air_date?: string
  homePoster?: string; homePosterFallback?: string; mikan_poster_url?: string; poster_url?: string
  detail_artwork?: { backdrops?: string[]; logos?: string[]; logo_language?: string }
  genres?: Array<string | { name: string }>; ratings?: RatingMap; rating_sources?: RatingMap
  metadata_pending?: boolean
  status?: string; release_season?: string; defaultSeason?: number
  bangumi_episode_count?: number
  seasons?: Array<{ season_number: number; episode_count?: number }>
  episodes?: Array<{ episode_number?: number; name?: string; title?: string; title_zh?: string; air_date?: string; still_url?: string; still?: string; overviewZh?: string; runtime?: number; duration?: number }>
  credits?: { cast?: Credit[]; crew?: Credit[] }
  characters?: Character[]
  relations?: Related[]
  recommendations?: Related[]
  production_companies?: Array<{ id?: number; name: string; logo_url?: string }>
}
type Credit = { id?: number; name: string; profile_url?: string; character?: string; job?: string; voice_actors?: Array<{ id?: number; name: string; profile_url?: string }> }
type Character = { id?: number; name: string; role?: string; profile_url?: string; voice_actors?: Array<{ id?: number; name: string; profile_url?: string }> }
type Related = { id?: string; provider_id?: string; title: string; relation?: string; poster_url?: string }
type Props = { id: string; go: (path: string, options?: { replace?: boolean }) => void; user?: { id: number } | null }
type Inventory = { verified?: boolean; expected_episodes?: number[]; aired_episodes?: number[]; owned?: Record<string, number[]>; pending?: Record<string, number[]> }
const Resources = lazy(() => import('../business/resources.jsx').then(module => ({ default: module.ResourceModal })))

const validImage = (url: unknown): url is string => typeof url === 'string' && /^(https:\/\/|\/(?!\/))/.test(url)
const titleOf = (work: Work) => displayTitle(work, 'home') || work.title || work.title_original || '未命名作品'
const genresOf = (work: Work) => [...new Set((work.genres || []).map(value => genreLabel(typeof value === 'string' ? value : value.name)).filter(Boolean))]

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

function RelatedSection({ title, items, go }: { title: string; items: Related[]; go: Props['go'] }) {
  return <div className="pt-8 space-y-3"><h3>{title}</h3><div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-6 gap-4">
    {items.map((item, index) => {
      const body = <div className="min-w-0">{validImage(item.poster_url) ? <SeaImage src={item.poster_url} alt="" className="w-full aspect-[2/3] object-cover rounded-[--radius-md]" /> : <div className="w-full aspect-[2/3] rounded-[--radius-md] bg-[--muted]/10" />}<span className="mt-1 block line-clamp-2">{item.title}</span>{item.relation && <small className="block line-clamp-1 text-[--muted]">{item.relation}</small>}</div>
      const relatedId = item.id
      return relatedId ? <SeaLink key={String(relatedId) + index} href={'/detail/' + encodeURIComponent(relatedId)} onClick={() => go('/detail/' + encodeURIComponent(relatedId))}>{body}</SeaLink> : <div key={String(item.provider_id || item.title) + index}>{body}</div>
    })}
  </div></div>
}

export function DetailPage({ id, go, user }: Props) {
  const detail = useQuery({ queryKey: ['catalogue', 'work', id], enabled: Boolean(id), queryFn: ({ signal }) => api(`/catalog/work/${encodeURIComponent(id)}`, { signal }) as Promise<Work>, refetchInterval: query => query.state.data?.metadata_pending ? 1500 : false })
  const [resourceOpen, setResourceOpen] = useState(false)
  const [overviewOpen, setOverviewOpen] = useState(false)
  const [source, setSource] = useState<'115' | 'vps' | 'strm' | 'resources'>('115')
  const [failedBackdrops, setFailedBackdrops] = useState<string[]>([])
  const work = detail.data
  const inventory = useQuery({ queryKey: ['work-inventory', id, user?.id], enabled: Boolean(id && user), queryFn: ({ signal }) => api(`/catalog/inventory?work_id=${encodeURIComponent(id)}`, { signal }) as Promise<Inventory>, staleTime: 15000 })
  const title = work ? titleOf(work) : ''
  const backdrop = work?.detail_artwork?.backdrops?.find(image => validImage(image) && !failedBackdrops.includes(image))
  const overview = (work?.overviewZh || '').replace(/<br\s*\/?\s*>/gi, '\n').replace(/<[^>]*>/g, '').trim()
  const episodes = useMemo(() => [...(work?.episodes || [])].filter(item => Number.isInteger(item.episode_number) && Number(item.episode_number) > 0).sort((a, b) => Number(a.episode_number) - Number(b.episode_number)), [work?.episodes])
  if (detail.isPending) return <Skeleton />
  if (!work) return <EmptyState title={detail.error?.message || '作品不存在'} icon="error" />
  const ratings = work.ratings || work.rating_sources
  const date = work.air_date || work.first_air_date || (work.year ? String(work.year) : '')
  const currentStatus = statusLabel(work.status)
  const episodeCount = work.seasons?.find(season => season.season_number === work.defaultSeason)?.episode_count || work.bangumi_episode_count
  const people = [...(work.credits?.cast || []), ...(work.credits?.crew || [])].slice(0, 16)
  const destination = source === '115' ? 'cloud' : source
  const directory = destination !== 'resources' ? inventory.data?.owned?.[destination] : undefined
  const openResources = () => {
    if (!user) { go('/login?next=' + encodeURIComponent('/detail/' + encodeURIComponent(id))); return }
    setResourceOpen(true)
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
              <h1 className="[text-shadow:_0_1px_10px_rgb(0_0_0_/_20%)] text-[--foreground] font-bold line-clamp-2 pb-1 text-center lg:text-left text-pretty text-[1.5rem] lg:text-[2rem] 2xl:text-[2.6rem] 2xl:leading-[3rem] xl:max-w-[50vw]">{title}</h1>
              {work.title_original && title !== work.title_original && <p className="text-[--muted] line-clamp-1 font-bold text-md 2xl:text-[1.4rem] text-center lg:text-left xl:max-w-[50vw]">{work.title_original}</p>}
            </div>
            <div className="flex flex-wrap gap-3 lg:gap-4 items-center justify-center lg:justify-start" data-media-page-header-entry-details-more-info>
              {!!episodeCount && <strong>{episodeCount} 集</strong>}
              {date && <span className="inline-flex items-center gap-2"><LuCalendar aria-hidden="true" />{date}{work.release_season && ' · ' + work.release_season + '季'}</span>}
              {currentStatus && <span className="inline-flex items-center gap-2 text-brand-700 dark:text-brand-300"><LuPodcast aria-hidden="true" />{currentStatus}</span>}
            </div>
            <div className="flex flex-wrap items-center justify-center gap-3 lg:justify-start"><Scores ratings={ratings} />{genresOf(work).map(label => <span className="text-[--muted] font-semibold" key={label}>{label}</span>)}</div>
            {overview && <button type="button" className={`max-w-3xl text-left text-[--muted] hover:text-[--foreground] ${overviewOpen ? 'whitespace-pre-line' : 'line-clamp-3'}`} onClick={() => setOverviewOpen(value => !value)} aria-expanded={overviewOpen}>{overview}</button>}
          </div>
        </div>
      </MediaPageHeaderDetailsContainer>
    </MediaPageHeader>
    <section className="relative z-[4] w-full px-6 pb-12 sm:px-8" aria-label="作品内容">
      <div className="flex w-full items-center justify-between flex-wrap gap-2">
        <DropdownMenu trigger={<IconButton intent="gray-subtle" aria-label="更多操作" icon={<BiDotsVerticalRounded />} />}><DropdownMenuItem onSelect={openResources}>转存与追番</DropdownMenuItem></DropdownMenu>
        <StaticTabs className="w-auto flex-wrap justify-end" aria-label="作品资源" items={(['115', 'vps', 'strm', 'resources'] as const).map(key => ({
          name: key === '115' ? '115' : key === 'vps' ? 'VPS' : key === 'strm' ? 'STRM' : '资源',
          isCurrent: source === key,
          onClick: () => setSource(key),
        }))} />
      </div>
      <div className="pt-6 space-y-6">
        {user && inventory.isPending && <p role="status" className="text-sm text-[--muted]">正在读取库存…</p>}
        {user && directory && <p className="text-sm text-[--muted]">{destination === 'cloud' && !inventory.data?.verified ? '115 库存待核对' : `已入库 ${directory.length} 集`}</p>}
        {source === 'resources' ? <Button onClick={openResources} intent="gray-outline">转存至 115</Button> : episodes.length ? <Carousel opts={{ align: 'start' }} data-entry-episode-carousel>
          <CarouselDotButtons />
          <CarouselContent>{episodes.map(episode => {
          const episodeNo = Number(episode.episode_number)
          const still = validImage(episode.still_url) ? episode.still_url : validImage(episode.still) ? episode.still : undefined
          const owned = directory?.includes(episodeNo)
          const verified = directory && (destination !== 'cloud' || inventory.data?.verified)
          return <CarouselItem key={episodeNo} className="basis-[85%] sm:basis-[55%] lg:basis-1/3">
            <article className="group/card relative flex flex-col rounded-[--radius-md] overflow-hidden" data-episode-card-container>
              {still && <div className="relative aspect-video isolate overflow-hidden rounded-[--radius-md]"><SeaImage src={still} alt="" fill className="object-cover" /><div className="absolute inset-0 bg-gradient-to-t from-black/70 to-transparent" /></div>}
              <div className="flex items-center justify-between gap-2 py-2"><div className="min-w-0"><strong>第 {episodeNo} 集</strong>{(episode.title_zh || episode.name || episode.title) && <span className="ml-2 text-[--muted]">{episode.title_zh || episode.name || episode.title}</span>}</div>
                {verified && <small className={owned ? 'text-green-500' : 'text-[--muted]'}>{owned ? '已入库' : '未入库'}</small>}
              </div>
              {(episode.air_date || episode.runtime || episode.duration || episode.overviewZh) && <div className="space-y-1 text-sm text-[--muted]">
                {(episode.air_date || episode.runtime || episode.duration) && <div className="flex flex-wrap gap-x-3">{episode.air_date && <span>{episode.air_date}</span>}{(episode.runtime || episode.duration) && <span>{episode.runtime || episode.duration} 分钟</span>}</div>}
                {episode.overviewZh && <p className="line-clamp-3">{episode.overviewZh}</p>}
              </div>}
            </article>
          </CarouselItem>
        })}</CarouselContent></Carousel> : <p className="text-[--muted]">暂无剧集信息</p>}
      </div>
      {!!work.production_companies?.length && <div className="pt-8 space-y-3"><h3>制作</h3><div className="flex flex-wrap gap-3">{work.production_companies.map(company => <span key={String(company.id || company.name)} className="inline-flex items-center gap-2 rounded-[--radius-md] border border-[--border] px-3 py-2 text-sm">{validImage(company.logo_url) && <SeaImage src={company.logo_url} alt="" className="h-5 w-10 object-contain" />}{company.name}</span>)}</div></div>}
      {!!people.length && <div className="pt-8 space-y-3"><h3>演职员</h3><div className="grid grid-cols-3 sm:grid-cols-5 lg:grid-cols-8 gap-4">
        {people.map((person, index) => <div key={String(person.id || person.name) + index} className="min-w-0">
          {validImage(person.profile_url) && <SeaImage src={person.profile_url} alt="" className="w-full aspect-[6/8] object-cover rounded-[--radius-md]" />}
          {person.id ? <SeaLink href={'/person/' + person.id} className="line-clamp-2">{person.name}</SeaLink> : <span className="line-clamp-2">{person.name}</span>}
          {person.character && <small className="block line-clamp-2 text-[--muted]">{person.character}</small>}
          {!!person.voice_actors?.length && <small className="block line-clamp-2 text-[--muted]">配音：{person.voice_actors.map(actor => actor.name).join('、')}</small>}
        </div>)}
      </div></div>}
      {!!work.characters?.length && <div className="pt-8 space-y-3"><h3>角色</h3><div className="grid grid-cols-3 sm:grid-cols-5 lg:grid-cols-8 gap-4">
        {work.characters.map((character, index) => <div key={String(character.id || character.name) + index} className="min-w-0">
          {validImage(character.profile_url) ? <SeaImage src={character.profile_url} alt="" className="w-full aspect-[6/8] object-cover rounded-[--radius-md]" /> : <div className="w-full aspect-[6/8] rounded-[--radius-md] bg-[--muted]/10" />}
          <span className="block line-clamp-2">{character.name}</span>
          {character.role && <small className="block text-[--muted]">{character.role}</small>}
          <VoiceActors actors={character.voice_actors} />
        </div>)}
      </div></div>}
      {!!work.relations?.length && <RelatedSection title="关联作品" items={work.relations} go={go} />}
      {!!work.recommendations?.length && <RelatedSection title="推荐" items={work.recommendations} go={go} />}
    </section>
    {resourceOpen && <Suspense fallback={<Skeleton />}><Resources work={work} close={() => setResourceOpen(false)} /></Suspense>}
    {detail.error && <Notice error={detail.error.message} />}
  </div>
}
