import { useQuery } from '@tanstack/react-query'
import { api } from './api.js'
import { browseGenres } from './catalogue-genres.js'
import { artworkCandidates, artworkPlaceholder } from './artwork'
import { bangumiSubjectId } from './business/provider-identifiers.mjs'
export { browseGenres, genreLabel } from './catalogue-genres.js'

export type WorkRecord = {
    id?: string | number
    bangumiId?: string | number
    bangumi_id?: string | number
    provider_ids?: Record<string, string | number>
    tmdb_id?: string | number
    title?: string
    title_zh?: string
    homeTitle?: string
    homePoster?: string
    homePosterFallback?: string
    poster_candidates?: string[]
    backdrop_candidates?: string[]
    textlessPoster?: string
    textlessBackdrop?: string
    textlessPosterState?: { verified?: boolean; placeholder?: boolean; reason?: string }
    textlessBackdropState?: { verified?: boolean; placeholder?: boolean; reason?: string }
    poster_url?: string
    mikan_poster_url?: string
    image?: string
    overviewZh?: string
    backdrop_url?: string
    detail_artwork?: { backdrops?: string[] }
    genres?: Array<string | { name: string }>
    ratings?: Record<string, number>
    status?: string
    air_date?: string
    latest_air_date?: string
    air_weekday?: number
    aired_episodes?: number
    total_episodes?: number
    popularity?: { bangumi_collections?: number; tmdb?: number }
    year?: number | string
    release_season?: string
}

export type BrowseWork = {
    id: string
    bangumiId?: string
    tmdbId?: string
    title: string
    chineseTitle?: string
    poster?: string
    posterFallback?: string
    posterCandidates?: string[]
    posterState?: WorkRecord['textlessPosterState']
    backdrop?: string
    backdropCandidates?: string[]
    overview?: string
    genres: string[]
    score?: number
    scoreSource?: RatingSource
    ratings: Partial<Record<RatingSource, number>>
    status?: string
    year?: number
    season?: string
    airDate?: string
    latestAirDate?: string
    weekday?: number
    airedEpisodes?: number
    totalEpisodes?: number
    popularity?: WorkRecord['popularity']
    collectionProgress?: number
    collectionState?: string
}

export type BrowseData = {
    featured: BrowseWork[]
    seasonal: BrowseWork[]
    popular: BrowseWork[]
    popularityLabel?: string
    recent: BrowseWork[]
    recentlyPremiered: BrowseWork[]
    upcoming: BrowseWork[]
    following: BrowseWork[]
    todayUpdates: BrowseWork[]
    managed: BrowseWork[]
    recentLibrary: BrowseWork[]
    collections: BrowseWork[]
    highRated: BrowseWork[]
    previous: BrowseWork[]
    loading: boolean
    error?: string
    retry: () => void
}

type SeasonResponse = { works: WorkRecord[]; refreshing?: boolean }
type Subscription = { enabled: boolean; lifecycle?: string; work_id?: string }
type Transfer = { work_id?: string; state: string }
type Collection = { work_id?: string; state?: string; progress?: number; collected?: number[] }
type FollowEvent = {
    work: { id: string }
    state: string
    verified: boolean
    latest?: { episode: number; published_at?: string | null } | null
    owned?: number[] | null
    missing?: number[] | null
}

export const seasonNames = ['冬', '春', '夏', '秋']
export const ratingSources = { bangumi: 'Bangumi', tmdb: 'TMDB', mal: 'MAL' } as const
export type RatingSource = keyof typeof ratingSources

export function sourceScore(ratings: Record<string, number> | null | undefined, source: RatingSource) {
    const score = ratings?.[source]
    return typeof score === 'number' && Number.isFinite(score) && score > 0 && score <= 10 ? score : undefined
}

const statusNames: Record<string, string> = {
    RELEASING: '播出中',
    FINISHED: '已完结',
    NOT_YET_RELEASED: '未开播',
    CANCELLED: '已取消',
    HIATUS: '休播',
    DELAYED: '延期',
    UNKNOWN: '状态未知',
}

export const statusLabel = (status?: string) => status ? statusNames[status] : undefined
const validDate = (value?: string) => /^\d{4}-\d{2}-\d{2}$/.test(value || '') && Number.isFinite(Date.parse(value!)) ? value : undefined
const positiveNumber = (value?: number) => typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : undefined

export function mapWork(work: WorkRecord): BrowseWork | null {
    const title = work.homeTitle || work.title
    if (!work.id || !title) return null
    const ratings = Object.fromEntries((Object.keys(ratingSources) as RatingSource[])
        .map(key => [key, sourceScore(work.ratings, key)] as const).filter(([, value]) => value !== undefined))
    const scoreSource = (Object.keys(ratingSources) as RatingSource[]).find(key => ratings[key] !== undefined)
    const images = artworkCandidates(work.poster_candidates, work.textlessPoster, work.homePoster, work.homePosterFallback)
    const backdrops = artworkCandidates(work.backdrop_candidates, work.textlessBackdrop, work.detail_artwork?.backdrops)
    return {
        id: String(work.id),
        bangumiId: bangumiSubjectId(work),
        tmdbId: String(work.tmdb_id || work.provider_ids?.tmdb || '') || undefined,
        title, chineseTitle: work.title_zh,
        poster: images[0] || artworkPlaceholder,
        posterFallback: images[1],
        posterCandidates: images,
        posterState: work.textlessPosterState,
        backdrop: backdrops[0],
        backdropCandidates: backdrops,
        overview: work.overviewZh,
        genres: browseGenres(work.genres),
        scoreSource,
        score: scoreSource ? ratings[scoreSource] : undefined,
        ratings,
        status: work.status,
        year: Number(work.year) || undefined,
        season: work.release_season,
        airDate: validDate(work.air_date),
        latestAirDate: validDate(work.latest_air_date),
        weekday: /^[0-6]$/.test(String(work.air_weekday ?? '')) ? Number(work.air_weekday) : undefined,
        airedEpisodes: Number.isInteger(work.aired_episodes) ? positiveNumber(work.aired_episodes) : undefined,
        totalEpisodes: Number.isInteger(work.total_episodes) ? positiveNumber(work.total_episodes) : undefined,
        popularity: work.popularity,
    }
}

export function useSeason(year: number, season: string, enabled = true, retry?: false) {
    return useQuery({
        queryKey: ['catalogue', 'browse', year, season],
        queryFn: ({ signal }) => api('/season?' + new URLSearchParams({
            year: String(year), season, presentation: '1',
        }), { signal }) as Promise<SeasonResponse>,
        enabled,
        retry,
        staleTime: 300_000,
        refetchInterval: query => query.state.data?.refreshing ? 5000 : false,
    })
}

export function useCatalogueCards(ids: string[]) {
    const distinct = [...new Set(ids)].slice(0, 50).sort()
    return useQuery({
        queryKey: ['catalogue-cards', distinct],
        queryFn: async ({ signal }) => {
            const result = await api('/catalog/cards?' + new URLSearchParams({ ids: distinct.join(',') }), { signal }) as { works: WorkRecord[] }
            return result.works.map(mapWork).filter((work): work is BrowseWork => work !== null)
        },
        enabled: distinct.length > 0,
        staleTime: 300_000,
        retry: false,
    })
}

export function browseDates() {
    const today = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Tokyo' }).format(new Date())
    const date = new Date(today + 'T00:00:00Z')
    return { today, year: date.getUTCFullYear(), quarter: Math.floor(date.getUTCMonth() / 3), weekday: date.getUTCDay() }
}

function publicationDay(date: Date, timezone: string) {
    if (!Number.isFinite(date.getTime())) return ''
    const offset = /^UTC([+-])(\d{2}):(\d{2})$/.exec(timezone)
    if (offset) {
        const minutes = (Number(offset[2]) * 60 + Number(offset[3])) * (offset[1] === '-' ? -1 : 1)
        return new Date(date.getTime() + minutes * 60_000).toISOString().slice(0, 10)
    }
    try { return new Intl.DateTimeFormat('sv-SE', { timeZone: timezone }).format(date) }
    catch { return date.toISOString().slice(0, 10) }
}

export function useBrowseData(userId?: number, selection?: { year: number; season: string }, options?: { includeAdjacent?: boolean }): BrowseData {
    const { today, year, quarter } = browseDates()
    const selected = useSeason(selection?.year ?? year, selection?.season ?? seasonNames[quarter])
    const catalogue = (selected.data?.works || []).map(mapWork).filter((work): work is BrowseWork => Boolean(work))
    const seasonal = catalogue.filter(work => work.poster)
    const popularity = (work: BrowseWork, source: keyof NonNullable<WorkRecord['popularity']>) => positiveNumber(work.popularity?.[source]) ?? 0
    const inSeasonBangumi = seasonal.filter(work => popularity(work, 'bangumi_collections') > 0)
    const provider = inSeasonBangumi.length >= 3 ? 'bangumi_collections' : 'tmdb'
    const popular = (provider === 'tmdb' ? seasonal.filter(work => popularity(work, provider) > 0) : inSeasonBangumi)
        .sort((a, b) => popularity(b, provider) - popularity(a, provider)).slice(0, 24)
    const hasCompleteArt = (work: BrowseWork) => Boolean((work.posterState?.verified || (work.poster && work.poster !== artworkPlaceholder)) && work.backdrop && work.overview && work.chineseTitle)
    const favourites = (a: BrowseWork, b: BrowseWork) =>
        popularity(b, provider) - popularity(a, provider) ||
        Number(b.status === 'RELEASING') - Number(a.status === 'RELEASING') ||
        (b.ratings.bangumi ?? 0) - (a.ratings.bangumi ?? 0)
    const complete = seasonal.filter(hasCompleteArt).sort(favourites)
    const includeAdjacent = options?.includeAdjacent ?? !selection
    const previous = useSeason(quarter === 0 ? year - 1 : year, seasonNames[(quarter + 3) % 4], includeAdjacent && !selection && selected.isFetched, false)
    const next = useSeason(quarter === 3 ? year + 1 : year, seasonNames[(quarter + 1) % 4], includeAdjacent && !selection && selected.isSuccess, false)
    const pastWorks = (previous.data?.works || []).map(mapWork).filter((work): work is BrowseWork => Boolean(work?.poster))
    const extra = pastWorks.filter(hasCompleteArt).sort(favourites)
    const withBackdrop = seasonal.filter(work => work.backdrop && work.poster && work.poster !== artworkPlaceholder && work.chineseTitle).sort(favourites)
    const withMetadata = seasonal.filter(work => work.chineseTitle && work.overview).sort(favourites)
    const lead = withBackdrop.length ? withBackdrop : withMetadata.length ? withMetadata : [...seasonal].sort(favourites)
    const featured = [...new Map([...complete, ...extra, ...lead].map(work => [work.id, work])).values()].slice(0, 12)
    const cutoff = new Date(Date.parse(today) - 14 * 86_400_000).toISOString().slice(0, 10)
    const recent = [...seasonal, ...pastWorks].filter(work => work.latestAirDate && work.latestAirDate >= cutoff && work.latestAirDate <= today)
        .sort((a,b) => b.latestAirDate!.localeCompare(a.latestAirDate!)).slice(0, 24)
    const recentlyPremiered = seasonal.filter(work => work.airDate && work.airDate >= cutoff && work.airDate <= today &&
        (work.status === 'RELEASING' || work.status === 'FINISHED'))
        .sort((a, b) => b.airDate!.localeCompare(a.airDate!)).slice(0, 24)
    const upcoming = [...new Map([...seasonal, ...(next.data?.works || []).map(mapWork).filter((work): work is BrowseWork => Boolean(work?.poster))]
        .filter(work => work.airDate && work.airDate > today && work.status !== 'FINISHED' && work.status !== 'CANCELLED')
        .map(work => [work.id, work])).values()].sort((a, b) => (a.airDate || '').localeCompare(b.airDate || '')).slice(0, 24)
    const highRated = seasonal.filter(work => (work.ratings.bangumi ?? 0) >= 7.5)
        .sort((a, b) => b.ratings.bangumi! - a.ratings.bangumi!).slice(0, 24)

    const subscriptions = useQuery({
        queryKey: ['home-subscriptions', userId],
        queryFn: ({ signal }) => api('/subscriptions', { signal }) as Promise<{ subscriptions: Subscription[] }>,
        enabled: Boolean(userId),
    })
    const library = useQuery({
        queryKey: ['home-recent', userId],
        queryFn: ({ signal }) => api('/transfers?page=1&scope=mine&published=1', { signal }) as Promise<{ tasks: Transfer[] }>,
        enabled: Boolean(userId),
    })
    const collections = useQuery({
        queryKey: ['collections', userId],
        queryFn: ({ signal }) => api('/collections', { signal }) as Promise<{ items?: Collection[] }>,
        enabled: Boolean(userId),
        staleTime: 60_000,
    })
    const calendar = useQuery({
        queryKey: ['home-calendar', userId],
        queryFn: ({ signal }) => api('/subscriptions/calendar?page=1&view=home', { signal }) as Promise<{ items: FollowEvent[]; timezone: string }>,
        enabled: Boolean(userId),
    })
    const subscriptionIds = [...new Set((subscriptions.data?.subscriptions || [])
        .filter(row => row.enabled && !['archived','completed','review'].includes(row.lifecycle || ''))
        .map(row => row.work_id))].filter((id): id is string => Boolean(id)).slice(0, 12)
    const libraryIds = [...new Set((library.data?.tasks || []).filter(row => row.state === 'FILES_READY').map(row => row.work_id))].filter((id): id is string => Boolean(id)).slice(0, 12)
    const collectionIds = [...new Set((collections.data?.items || []).filter(row => row.state !== 'removed' && row.state !== 'dropped').map(row => row.work_id))].filter((id): id is string => Boolean(id)).slice(0, 24)
    const entries = (calendar.data?.items || []).filter(row => row.state !== 'archived')
    const timezone = calendar.data?.timezone || 'UTC+08:00'
    const localToday = publicationDay(new Date(), timezone)
    const todayUpdates = entries.filter(row => publicationDay(new Date(row.latest?.published_at || ''), timezone) === localToday)
        .sort((a,b) => Date.parse(b.latest!.published_at!) - Date.parse(a.latest!.published_at!)).map(row => row.work.id)
    const managed = entries.filter(row => row.verified && (row.owned?.length || row.missing?.length)).map(row => row.work.id)
    const known = new Map(catalogue.map(work => [work.id, work]))
    const cards = useCatalogueCards(userId ? [...subscriptionIds, ...libraryIds, ...collectionIds, ...entries.map(row => row.work.id)].filter(id => !known.get(id)?.poster) : [])
    cards.data?.forEach(work => known.set(work.id, work))
    const collectionMap = new Map((collections.data?.items || []).map(row => [String(row.work_id || ''), { progress: Number(row.progress || 0), state: row.state || '' }]))
    const available = (ids: string[]) => userId ? [...new Set(ids)].map(id => {
        const work = known.get(id)
        if (!work) return undefined
        const col = collectionMap.get(id)
        return col === undefined ? work : { ...work, collectionProgress: col.progress, collectionState: col.state }
    }).filter((work): work is BrowseWork => Boolean(work)) : []

    return {
        featured, seasonal, recent, recentlyPremiered, upcoming, popular,
        popularityLabel: provider === 'bangumi_collections' ? 'Bangumi 收藏热度' : 'TMDB 热度',
        highRated, previous: pastWorks.slice(0, 24),
        following: available(subscriptionIds),
        todayUpdates: available(todayUpdates),
        managed: available(managed),
        recentLibrary: available(libraryIds),
        collections: available(collectionIds),
        loading: selected.isPending,
        error: selected.error?.message,
        retry: () => { void selected.refetch() },
    }
}
