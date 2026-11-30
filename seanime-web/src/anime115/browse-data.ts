import { useQuery } from '@tanstack/react-query'
import { api } from './api.js'

export type WorkRecord = {
    id?: string | number
    title?: string
    title_zh?: string
    homeTitle?: string
    homePoster?: string
    homePosterFallback?: string
    poster_url?: string
    image?: string
    overviewZh?: string
    backdrop_url?: string
    detail_artwork?: { backdrops?: string[] }
    genres?: Array<string | { name: string }>
    ratings?: Record<string, number>
    status?: string
    air_date?: string
    air_weekday?: number
    year?: number | string
    release_season?: string
}

export type BrowseWork = {
    id: string
    title: string
    chineseTitle?: string
    poster?: string
    posterFallback?: string
    backdrop?: string
    overview?: string
    genres: string[]
    score?: number
    scoreSource?: RatingSource
    ratings: Partial<Record<RatingSource, number>>
    status?: string
    year?: number
    season?: string
    airDate?: string
    weekday?: number
}

export type BrowseData = {
    featured: BrowseWork[]
    seasonal: BrowseWork[]
    recent: BrowseWork[]
    upcoming: BrowseWork[]
    today: BrowseWork[]
    following: BrowseWork[]
    recentUpdates: BrowseWork[]
    collected: BrowseWork[]
    missing: BrowseWork[]
    recentLibrary: BrowseWork[]
    highRated: BrowseWork[]
    previous: BrowseWork[]
    loading: boolean
    error?: string
    retry: () => void
}

type SeasonResponse = { works: WorkRecord[]; refreshing?: boolean }
type Subscription = { enabled: boolean; lifecycle?: string; work_id?: string }
type Transfer = { work_id?: string; state: string }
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

const genreNames: Record<string, string> = {
    Action: '动作', Adventure: '冒险', Comedy: '喜剧', Drama: '剧情', Fantasy: '奇幻',
    Horror: '恐怖', Mecha: '机甲', Music: '音乐', Mystery: '悬疑', Psychological: '心理',
    Romance: '爱情', 'Sci-Fi': '科幻', 'Sci-Fi & Fantasy': '科幻与奇幻', 'Slice of Life': '日常',
    Sports: '运动', Supernatural: '超自然', Thriller: '惊悚',
    'Mahou Shoujo': '魔法少女', School: '校园', Isekai: '异世界', Historical: '历史',
    'Kids': '儿童', '动作与冒险': '动作冒险', '科幻＆奇幻': '科幻与奇幻',
    '爱情片': '爱情', '悬疑片': '悬疑', '音乐片': '音乐',
}
const animeGenres = new Set([
    ...Object.values(genreNames), '治愈', '青春', '魔法', '百合', '战斗', '校园', '职场', '推理',
    '公路', '热血', '机器人', '偶像', '恋爱', '历史', '美食',
])
const statusNames: Record<string, string> = {
    RELEASING: '播出中',
    FINISHED: '已完结',
    NOT_YET_RELEASED: '未开播',
    CANCELLED: '已取消',
    HIATUS: '暂停播出',
}

export const genreLabel = (genre: string) => genreNames[genre] || genre
export const statusLabel = (status?: string) => status ? statusNames[status] : undefined
export function browseGenres(values?: WorkRecord['genres']) {
    return [...new Set((values || []).map(genre => typeof genre === 'string' ? genre : genre?.name || '')
        .map(label => genreLabel(label.trim())).filter(label => animeGenres.has(label)))]
}

function artwork(value?: string) {
    return typeof value === 'string' && /^(https:\/\/|\/(?!\/))/.test(value) ? value : undefined
}

export function mapWork(work: WorkRecord): BrowseWork | null {
    const title = work.homeTitle || work.title
    if (!work.id || !title) return null
    const ratings = Object.fromEntries((Object.keys(ratingSources) as RatingSource[])
        .map(key => [key, sourceScore(work.ratings, key)] as const).filter(([, value]) => value !== undefined))
    const scoreSource = (Object.keys(ratingSources) as RatingSource[]).find(key => ratings[key] !== undefined)
    const images = [...new Set([work.homePoster, work.homePosterFallback, work.poster_url, work.image].map(artwork).filter(Boolean))]
    return {
        id: String(work.id),
        title, chineseTitle: work.title_zh,
        poster: images[0],
        posterFallback: images[1],
        backdrop: artwork(work.detail_artwork?.backdrops?.[0] || work.backdrop_url),
        overview: work.overviewZh,
        genres: browseGenres(work.genres),
        scoreSource,
        score: scoreSource ? ratings[scoreSource] : undefined,
        ratings,
        status: work.status,
        year: Number(work.year) || undefined,
        season: work.release_season,
        airDate: /^\d{4}-\d{2}-\d{2}$/.test(work.air_date || '') ? work.air_date : undefined,
        weekday: /^[0-6]$/.test(String(work.air_weekday ?? '')) ? Number(work.air_weekday) : undefined,
    }
}

function useSeason(year: number, season: string, enabled = true, retry?: false) {
    return useQuery({
        queryKey: ['catalogue', 'browse', year, season],
        queryFn: ({ signal }) => api('/season?' + new URLSearchParams({
            year: String(year), season, presentation: '1',
        }), { signal }) as Promise<SeasonResponse>,
        enabled,
        retry,
        staleTime: 90_000,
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

export function useBrowseData(userId?: number, selection?: { year: number; season: string }): BrowseData {
    const { today, year, quarter, weekday } = browseDates()
    const selected = useSeason(selection?.year ?? year, selection?.season ?? seasonNames[quarter])
    const catalogue = (selected.data?.works || []).map(mapWork).filter((work): work is BrowseWork => Boolean(work))
    const seasonal = catalogue.filter(work => work.poster)
    const complete = seasonal.filter(work => work.backdrop && work.overview && work.chineseTitle)
        .sort((a, b) => Number(b.status === 'RELEASING') - Number(a.status === 'RELEASING'))
    const previous = useSeason(quarter === 0 ? year - 1 : year, seasonNames[(quarter + 3) % 4], !selection && selected.isFetched, false)
    const next = useSeason(quarter === 3 ? year + 1 : year, seasonNames[(quarter + 1) % 4], !selection && selected.isSuccess, false)
    const pastWorks = (previous.data?.works || []).map(mapWork).filter((work): work is BrowseWork => Boolean(work?.poster))
    const extra = pastWorks.filter(work => work.backdrop && work.overview && work.chineseTitle)
    const featured = [...new Map([...complete, ...extra].map(work => [work.id, work])).values()].slice(0, 12)
    const recent = seasonal.filter(work => work.airDate && work.airDate <= today &&
        (work.status === 'RELEASING' || work.status === 'FINISHED'))
        .sort((a, b) => (b.airDate || '').localeCompare(a.airDate || '')).slice(0, 24)
    const upcoming = [...new Map([...seasonal, ...(next.data?.works || []).map(mapWork).filter((work): work is BrowseWork => Boolean(work?.poster))]
        .filter(work => work.airDate && work.airDate > today && work.status !== 'FINISHED' && work.status !== 'CANCELLED')
        .map(work => [work.id, work])).values()].sort((a, b) => (a.airDate || '').localeCompare(b.airDate || '')).slice(0, 24)
    const todayWorks = seasonal.filter(work => work.weekday === weekday && work.status === 'RELEASING')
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
    const calendar = useQuery({
        queryKey: ['home-calendar', userId],
        queryFn: ({ signal }) => api('/subscriptions/calendar?page=1', { signal }) as Promise<{ items: FollowEvent[] }>,
        enabled: Boolean(userId),
    })
    const subscriptionIds = [...new Set((subscriptions.data?.subscriptions || [])
        .filter(row => row.enabled && !['archived','completed','review'].includes(row.lifecycle || ''))
        .map(row => row.work_id))].filter((id): id is string => Boolean(id)).slice(0, 12)
    const libraryIds = [...new Set((library.data?.tasks || []).filter(row => row.state === 'FILES_READY').map(row => row.work_id))].filter((id): id is string => Boolean(id)).slice(0, 12)
    const entries = (calendar.data?.items || []).filter(row => row.state !== 'archived')
    const recentUpdates = entries.filter(row => Number.isFinite(Date.parse(row.latest?.published_at || '')))
        .sort((a,b) => Date.parse(b.latest!.published_at!) - Date.parse(a.latest!.published_at!)).map(row => row.work.id)
    const collected = entries.filter(row => row.verified && row.owned?.length && row.missing?.length === 0).map(row => row.work.id)
    const missing = entries.filter(row => row.verified && row.missing?.length).map(row => row.work.id)
    const known = new Map(catalogue.map(work => [work.id, work]))
    const cards = useCatalogueCards(userId ? [...subscriptionIds, ...libraryIds, ...entries.map(row => row.work.id)].filter(id => !known.get(id)?.poster) : [])
    cards.data?.forEach(work => known.set(work.id, work))
    const available = (ids: string[]) => userId ? [...new Set(ids)].map(id => known.get(id)).filter((work): work is BrowseWork => Boolean(work)) : []

    return {
        featured, seasonal, recent, upcoming, today: todayWorks,
        highRated, previous: pastWorks.slice(0, 24),
        following: available(subscriptionIds),
        recentUpdates: available(recentUpdates),
        collected: available(collected),
        missing: available(missing),
        recentLibrary: available(libraryIds),
        loading: selected.isPending,
        error: selected.error?.message,
        retry: () => { void selected.refetch() },
    }
}
