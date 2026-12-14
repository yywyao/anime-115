// Seanime v3.10.5 app/(main)/discover/_containers/discover-trending.tsx
// and media entry card composition (GPL-3.0), adapted 2026-11-30.
import React from "react"
import { SeaLink } from "@/components/shared/sea-link"
import { Button, IconButton } from "@/components/ui/button"
import { Carousel, CarouselContent, CarouselDotButtons, CarouselItem, type CarouselApi } from "@/components/ui/carousel"
import { Skeleton } from "@/components/ui/skeleton"
import { useQuery } from "@tanstack/react-query"
import { LuPencil, LuPlus } from "react-icons/lu"
import { api } from "../api.js"
import { type BrowseWork } from "../browse-data"
import { BangumiScore } from "../bangumi-score"
import { CollectionEditor, useCollectionEntry, useLocalUser } from "../collection/collections"
import { standardGenres } from "../catalogue-genres.js"
import {
    type HoverPopupAnchorRect,
    MediaEntryCardContainer,
    MediaEntryCardHoverPopup,
    MediaEntryCardHoverPopupBanner,
    MediaEntryCardHoverPopupBody,
    MediaEntryCardHoverPopupFooter,
} from "../media/media-entry-card-components"
import { MediaPoster, mediaPath } from "./discover-page-header"
import { MediaGenreSelector } from "./media-genre-selector"

const COLLECTION_STATE_LABELS: Record<string, string> = {
    wish: "想看",
    watching: "在看",
    completed: "看过",
    on_hold: "搁置",
    dropped: "抛弃",
}

function ProviderScore({ source, score, link }: { source: "tmdb" | "anilist"; score: number; link: string }) {
    const label = source === "tmdb" ? "TMDB" : "AniList"
    return <a
        href={link}
        target="_blank"
        rel="noreferrer"
        aria-label={`打开 ${label} 作品页，评分 ${score.toFixed(1)}`}
        className="inline-flex min-h-7 items-center gap-1.5 bg-transparent border-0 text-xs font-semibold text-gray-200 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-[--ring]"
    >
        <img
            src={source === "tmdb" ? "/provider-logos/tmdb-official.svg" : "/provider-logos/anilist.svg"}
            alt=""
            aria-hidden="true"
            className="size-5 object-contain"
        />
        <strong className="leading-5">{score.toFixed(1)}</strong>
    </a>
}

export function MediaEntryCard({ work, priority = false }: {
    work: BrowseWork; priority?: boolean; airingProgress?: boolean; showStatus?: boolean
}) {
    const user = useLocalUser()
    const coverRef = React.useRef<HTMLDivElement | null>(null)
    const openTimerRef = React.useRef<number | null>(null)
    const closeTimerRef = React.useRef<number | null>(null)
    const [popupOpen, setPopupOpen] = React.useState(false)
    const [anchorRect, setAnchorRect] = React.useState<HoverPopupAnchorRect | null>(null)
    const [editorOpen, setEditorOpen] = React.useState(false)
    const entry = useCollectionEntry(user?.id, work.id, Boolean(user) && editorOpen && !work.anilistOnly)
    const progress = entry.data?.progress ?? work.collectionProgress
    const collected = entry.data?.collected ?? Boolean(work.collectionState)
    const collectionState = entry.data?.state ?? work.collectionState ?? ""
    // The presentation endpoint reads the existing verification cache only.
    // It does not request a new listing from 115.
    const inventory = useQuery({
        queryKey: ["work-inventory", work.id, user?.id],
        queryFn: ({ signal }) => api(`/catalog/inventory?work_id=${encodeURIComponent(work.id)}`, { signal }) as Promise<{
            verified?: boolean; owned?: { cloud?: number[] }
        }>,
        enabled: Boolean(user && popupOpen && !editorOpen && !work.anilistOnly),
        staleTime: 0,
        refetchInterval: popupOpen ? 30_000 : false,
        refetchOnWindowFocus: false,
        retry: false,
    })
    const verifiedEpisodes = inventory.data?.verified && !inventory.isFetching && Date.now() - inventory.dataUpdatedAt < 30_000 && Array.isArray(inventory.data.owned?.cloud)
        ? new Set(inventory.data.owned.cloud.filter(episode => Number.isInteger(episode) && episode > 0)).size
        : undefined

    const clearTimers = React.useCallback(() => {
        if (openTimerRef.current !== null) {
            window.clearTimeout(openTimerRef.current)
            openTimerRef.current = null
        }
        if (closeTimerRef.current !== null) {
            window.clearTimeout(closeTimerRef.current)
            closeTimerRef.current = null
        }
    }, [])

    const openWithDelay = React.useCallback((delayMs: number) => {
        if (typeof window === "undefined" || window.innerWidth < 1024 || (!work.backdrop && !work.backdropCandidates?.length)) return
        clearTimers()
        openTimerRef.current = window.setTimeout(() => {
            const cover = coverRef.current
            const rect = cover?.getBoundingClientRect()
            if (!rect || rect.width <= 0) return
            setAnchorRect({ top: rect.top, left: rect.left, width: rect.width, height: rect.height })
            setPopupOpen(true)
        }, delayMs)
    }, [clearTimers, work.backdrop, work.backdropCandidates])

    const scheduleClose = React.useCallback(() => {
        clearTimers()
        closeTimerRef.current = window.setTimeout(() => setPopupOpen(false), 90)
    }, [clearTimers])

    React.useEffect(() => {
        if (!popupOpen) return
        const closeOnScroll = () => setPopupOpen(false)
        window.addEventListener("scroll", closeOnScroll, { passive: true, capture: true })
        window.addEventListener("resize", closeOnScroll, { passive: true })
        return () => {
            window.removeEventListener("scroll", closeOnScroll, { capture: true })
            window.removeEventListener("resize", closeOnScroll)
        }
    }, [popupOpen])

    React.useEffect(() => clearTimers, [clearTimers])

    const metaParts = [
        work.year ? `${work.year} 年${work.season ? ` ${work.season}季` : ""}` : "",
        work.totalEpisodes ? `共 ${work.totalEpisodes} 集` : "",
    ].filter(Boolean)
    const title = work.chineseTitle || work.title
    const tmdbScore = work.ratings.tmdb
    const tmdbLink = work.tmdbId && /^[1-9]\d*$/.test(work.tmdbId)
        ? `https://www.themoviedb.org/${work.format === "MOVIE" ? "movie" : "tv"}/${work.tmdbId}`
        : ""
    const anilistScore = work.ratings.anilist
    const anilistLink = work.externalUrl && /^https:\/\/anilist\.co\/anime\/[1-9]\d*\/?$/.test(work.externalUrl)
        ? work.externalUrl
        : ""

    return <MediaEntryCardContainer
        onBlurCapture={event => {
            if (!event.currentTarget.contains(event.relatedTarget)) scheduleClose()
        }}
    >
        <SeaLink href={mediaPath(work)} aria-label={title} draggable={false} onDragStart={event => event.preventDefault()}
            className="peer flex flex-col h-full focus-visible:outline focus-visible:outline-2 focus-visible:outline-[--ring]">
            <div ref={coverRef} data-media-entry-card-body
                onPointerEnter={event => { if (event.pointerType !== "touch" && event.buttons === 0) openWithDelay(80) }}
                onPointerLeave={event => { if (event.pointerType !== "touch") scheduleClose() }}
                onPointerDown={() => { clearTimers(); setPopupOpen(false) }}
                className="media-entry-card__body group/cover aspect-[6/8] flex-none rounded-[--radius] object-cover object-center relative overflow-hidden isolate select-none">
                <MediaPoster work={work} priority={priority} className="group-hover/cover:scale-105 transition-transform motion-reduce:transition-none" />
                <div className="absolute inset-x-0 bottom-0 h-[35%] pointer-events-none bg-gradient-to-t from-black/80 via-black/25 to-transparent" />
                {typeof progress === 'number' && progress > 0 && <span className="absolute top-0 left-0 rounded-br-lg bg-black/80 px-2.5 py-1.5 text-sm font-semibold text-white"
                    aria-label={`观看进度 ${progress} 集`}>{progress} 集</span>}
            </div>
            <div data-media-entry-card-title-section className="flex min-w-0 items-baseline gap-2 pt-2 select-none">
                <p data-media-entry-card-title-section-title title={title} className="min-w-0 flex-1 truncate font-medium text-sm lg:text-[1rem] min-[2000px]:font-semibold group-focus-within/media-entry-card:whitespace-normal group-focus-within/media-entry-card:overflow-visible">{title}</p>
                {(work.year || work.season) && <p data-media-entry-card-title-section-year-season className="shrink-0 whitespace-nowrap text-xs text-[--muted]">
                    {work.year}{work.year && work.season ? ' · ' : ''}{work.season && `${work.season}季`}
                </p>}
            </div>
        </SeaLink>
        {user && !work.anilistOnly && <div className="anime115-card-collection absolute right-2 top-2 z-20 flex gap-1 transition-opacity lg:opacity-0 lg:group-hover/media-entry-card:opacity-100 lg:group-focus-within/media-entry-card:opacity-100">
            <IconButton
                size="xs"
                intent="gray-basic"
                className="bg-black/70 text-white"
                aria-label={collected ? `编辑收藏 ${title}` : `收藏 ${title}`}
                title={collected ? '编辑收藏' : '收藏'}
                icon={collected ? <LuPencil /> : <LuPlus />}
                onClick={() => { setPopupOpen(false); setEditorOpen(true) }}
            />
        </div>}
        <MediaEntryCardHoverPopup
            open={popupOpen && !editorOpen}
            anchorRect={anchorRect}
            onMouseEnter={clearTimers}
            onMouseLeave={scheduleClose}
        >
            <MediaEntryCardHoverPopupBanner
                link={mediaPath(work)}
                backdropCandidates={work.backdropCandidates}
                backdrop={work.backdrop}
                verifiedEpisodes={verifiedEpisodes}
                totalEpisodes={work.totalEpisodes}
            />
            <MediaEntryCardHoverPopupBody>
                <SeaLink
                    href={mediaPath(work)}
                    className="block text-center text-pretty font-medium text-sm lg:text-base leading-snug line-clamp-2 text-white hover:text-brand-200"
                    onClick={() => setPopupOpen(false)}
                >
                    {title}
                </SeaLink>
                {metaParts.length > 0 && (
                    <p className="text-center text-xs text-gray-300 line-clamp-1">
                        {metaParts.join(" · ")}
                    </p>
                )}
                {user && !work.anilistOnly ? (
                    <Button
                        size="sm"
                        intent="gray-subtle"
                        className="w-full mt-1"
                        leftIcon={collected ? <LuPencil /> : <LuPlus />}
                        onClick={() => { setPopupOpen(false); setEditorOpen(true) }}
                    >
                        {collected
                            ? `${COLLECTION_STATE_LABELS[collectionState] || "已收藏"}${typeof progress === "number" ? ` · ${progress} 集` : ""}`
                            : "添加收藏"}
                    </Button>
                ) : (
                    <SeaLink href={mediaPath(work)} className="block w-full mt-1" onClick={() => setPopupOpen(false)}>
                        <Button size="sm" intent="gray-subtle" className="w-full" tabIndex={-1}>
                            查看详情
                        </Button>
                    </SeaLink>
                )}
            </MediaEntryCardHoverPopupBody>
            <MediaEntryCardHoverPopupFooter>
                <div className="flex flex-wrap items-center gap-2">
                    {tmdbScore && tmdbLink && <ProviderScore source="tmdb" score={tmdbScore} link={tmdbLink} />}
                    <BangumiScore score={work.ratings.bangumi} bangumiId={work.bangumiId} bare />
                    {anilistScore && anilistLink && <ProviderScore source="anilist" score={anilistScore} link={anilistLink} />}
                </div>
                {work.genres.length > 0 && (
                    <span className="truncate text-xs text-gray-400">
                        {work.genres.slice(0, 2).join(" · ")}
                    </span>
                )}
            </MediaEntryCardHoverPopupFooter>
        </MediaEntryCardHoverPopup>
        {editorOpen && user && !work.anilistOnly && <CollectionEditor uid={user.id} work={work} close={() => setEditorOpen(false)} />}
    </MediaEntryCardContainer>
}

export function DiscoverTrending({ title, items, filterGenres = false, loading = false, airingProgress = false, showAll = false }: {
    title: string; items: BrowseWork[]; filterGenres?: boolean; loading?: boolean; airingProgress?: boolean; showAll?: boolean
}) {
    const [selectedGenre, setSelectedGenre] = React.useState("")
    const usedGenres = new Set(items.flatMap(work => work.genres))
    const genres = standardGenres.filter(genre => usedGenres.has(genre))
    const active = genres.includes(selectedGenre) ? selectedGenre : ""
    const matches = items.filter(work => !active || work.genres.includes(active))
    const [api,setApi] = React.useState<CarouselApi>()
    const [limit,setLimit] = React.useState(24)
    const listKey = JSON.stringify(matches.map(work=>work.id))
    React.useEffect(() => {
        setLimit(24)
        api?.scrollTo(0,true)
    }, [api,listKey])
    React.useEffect(() => {
        if (!api || limit >= matches.length) return
        const append = () => {
            if (api.slidesInView().some(i=>i >= limit - 4)) {
                setLimit(n=>n===limit ? n+24 : n)
            }
        }
        api.on('slidesInView',append)
        return () => { api.off('slidesInView',append) }
    }, [api,limit,matches.length])
    const filtered = matches.slice(0,limit)
    if (!loading && filtered.length === 0) return null

    return <section className="space-y-2 z-[5] relative" data-discover-section data-available-count={matches.length}>
        {title && <h2>{title}</h2>}
        <Carousel setApi={setApi} className="w-full max-w-full" gap="md" opts={{ align: "start", dragFree: true }}>
            {filterGenres && genres.length > 0 && <MediaGenreSelector items={[
                { name: "全部", isCurrent: !active, onClick: () => setSelectedGenre("") },
                ...genres.map(genre => ({ name: genre, isCurrent: active === genre, onClick: () => setSelectedGenre(genre) })),
            ]} />}
            <CarouselDotButtons flag={active} />
            <CarouselContent contentClass="[touch-action:pan-y_pinch-zoom]">
                {filtered.map(media => <CarouselItem key={media.id}
                    className="basis-[216px] md:basis-[266px] mt-8 mb-0">
                    <MediaEntryCard work={media} airingProgress={airingProgress} />
                </CarouselItem>)}
                {loading && !filtered.length && Array.from({ length: 8 }, (_, index) =>
                    <CarouselItem key={index} className="basis-[216px] md:basis-[266px] mt-8">
                        <Skeleton className="aspect-[6/8] w-full" />
                    </CarouselItem>)}
            </CarouselContent>
        </Carousel>
    </section>
}

export function CatalogueError({ error, retry }: { error?: string; retry: () => void }) {
    return error ? <div className="flex items-center gap-3" role="alert">
        <p>{error}</p><Button size="sm" intent="gray-outline" onClick={retry}>重试</Button>
    </div> : null
}
