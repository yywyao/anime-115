import { useQueries, useQuery } from '@tanstack/react-query'
import { api } from './api.js'

type WorkRecord = {
    id?: string | number
    title?: string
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
    poster?: string
    posterFallback?: string
    backdrop?: string
    overview?: string
    genres: string[]
    score?: number
    scoreSource?: string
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
    recentLibrary: BrowseWork[]
    loading: boolean
    error?: string
    retry: () => void
}

type SeasonResponse = { works: WorkRecord[]; refreshing?: boolean }
type Subscription = { enabled: boolean; archived?: boolean; work_id?: string }
type Transfer = { work_id?: string; state: string }

export const seasonNames = ['冬', '春', '夏', '秋']

const genreNames: Record<string, string> = {
    Action: '动作', Adventure: '冒险', Comedy: '喜剧', Drama: '剧情', Fantasy: '奇幻',
    Horror: '恐怖', Mecha: '机甲', Music: '音乐', Mystery: '悬疑', Psychological: '心理',
    Romance: '爱情', 'Sci-Fi': '科幻', 'Sci-Fi & Fantasy': '科幻与奇幻', 'Slice of Life': '日常',
    Sports: '运动', Supernatural: '超自然', Thriller: '惊悚',
}
const statusNames: Record<string, string> = {
    RELEASING: '播出中',
    FINISHED: '已完结',
    NOT_YET_RELEASED: '未开播',
    CANCELLED: '已取消',
    HIATUS: '暂停播出',
}

export const genreLabel = (genre: string) => genreNames[genre] || genre
export const statusLabel = (status?: string) => status ? statusNames[status] : undefined

function artwork(value?: string) {
    return typeof value === 'string' && /^(https:\/\/|\/(?!\/))/.test(value) ? value : undefined
}

export function mapWork(work: WorkRecord): BrowseWork | null {
    const title = work.homeTitle || work.title
    if (!work.id || !title) return null
    const scores = ['tmdb', 'bangumi', 'mal']
    const scoreSource = scores.find(key => Number(work.ratings?.[key]) > 0 && Number(work.ratings?.[key]) <= 10)
    const images = [...new Set([work.homePoster, work.homePosterFallback, work.poster_url, work.image].map(artwork).filter(Boolean))]
    return {
        id: String(work.id),
        title,
        poster: images[0],
        posterFallback: images[1],
        backdrop: artwork(work.detail_artwork?.backdrops?.[0] || work.backdrop_url),
        overview: work.overviewZh,
        genres: [...new Set((work.genres || []).map(genre => typeof genre === 'string' ? genre : genre.name).map(genreLabel).filter(Boolean))],
        scoreSource,
        score: scoreSource ? Number(work.ratings?.[scoreSource]) : undefined,
        status: work.status,
        year: Number(work.year) || undefined,
        season: work.release_season,
        airDate: /^\d{4}-\d{2}-\d{2}$/.test(work.air_date || '') ? work.air_date : undefined,
        weekday: Number.isInteger(work.air_weekday) ? work.air_weekday : undefined,
    }
}

function useSeason(year: number, season: string, enabled = true) {
    return useQuery({
        queryKey: ['catalogue', 'browse', year, season],
        queryFn: ({ signal }) => api('/season?' + new URLSearchParams({
            year: String(year), season, presentation: '1',
        }), { signal }) as Promise<SeasonResponse>,
        enabled,
        refetchInterval: query => query.state.data?.refreshing ? 5000 : false,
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
    const complete = seasonal.filter(work => work.backdrop && work.overview)
        .sort((a, b) => Number(b.status === 'RELEASING') - Number(a.status === 'RELEASING'))
    const previous = useSeason(quarter === 0 ? year - 1 : year, seasonNames[(quarter + 3) % 4], !selection && selected.isFetched && complete.length < 4)
    const next = useSeason(quarter === 3 ? year + 1 : year, seasonNames[(quarter + 1) % 4], !selection && selected.isSuccess)
    const extra = (previous.data?.works || []).map(mapWork).filter((work): work is BrowseWork => Boolean(work?.backdrop && work.poster && work.overview))
    const featured = [...new Map([...complete, ...extra].map(work => [work.id, work])).values()].slice(0, 12)
    const recent = seasonal.filter(work => work.airDate && work.airDate <= today)
        .sort((a, b) => (b.airDate || '').localeCompare(a.airDate || '')).slice(0, 24)
    const upcoming = [...new Map([...seasonal, ...(next.data?.works || []).map(mapWork).filter((work): work is BrowseWork => Boolean(work?.poster))]
        .filter(work => work.airDate && work.airDate > today && work.status !== 'FINISHED' && work.status !== 'CANCELLED')
        .map(work => [work.id, work])).values()].sort((a, b) => (a.airDate || '').localeCompare(b.airDate || '')).slice(0, 24)
    const todayWorks = seasonal.filter(work => work.weekday === weekday && work.status === 'RELEASING')

    const subscriptions = useQuery({
        queryKey: ['home-subscriptions', userId],
        queryFn: ({ signal }) => api('/subscriptions', { signal }) as Promise<{ subscriptions: Subscription[] }>,
        enabled: Boolean(userId),
    })
    const library = useQuery({
        queryKey: ['home-recent', userId],
        queryFn: ({ signal }) => api('/transfers?page=1&ready=1', { signal }) as Promise<{ tasks: Transfer[] }>,
        enabled: Boolean(userId),
    })
    const subscriptionIds = [...new Set((subscriptions.data?.subscriptions || []).filter(row => row.enabled && !row.archived).map(row => row.work_id))].filter((id): id is string => Boolean(id)).slice(0, 12)
    const libraryIds = [...new Set((library.data?.tasks || []).filter(row => row.state === 'FILES_READY').map(row => row.work_id))].filter((id): id is string => Boolean(id)).slice(0, 12)
    const known = new Map(catalogue.map(work => [work.id, work]))
    const ids = [...new Set([...subscriptionIds, ...libraryIds])].filter(id => !known.get(id)?.poster).slice(0, 12)
    const details = useQueries({ queries: ids.map(id => ({
        queryKey: ['catalogue', 'work', id],
        queryFn: ({ signal }: { signal: AbortSignal }) => api('/catalog/work/' + encodeURIComponent(id), { signal }) as Promise<WorkRecord>,
        retry: false,
    })) })
    details.forEach((detail, index) => {
        const work = detail.data && mapWork(detail.data)
        if (work?.poster) known.set(ids[index], { ...work, id: ids[index] })
    })
    const available = (ids: string[]) => ids.map(id => known.get(id)).filter((work): work is BrowseWork => Boolean(work?.poster))

    return {
        featured, seasonal, recent, upcoming, today: todayWorks,
        following: userId ? available(subscriptionIds) : [],
        recentLibrary: userId ? available(libraryIds) : [],
        loading: selected.isPending,
        error: selected.error?.message,
        retry: () => { void selected.refetch() },
    }
}
