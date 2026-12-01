// Seanime v3.10.5 app/(main)/discover/_containers/discover-trending.tsx
// and media entry card composition (GPL-3.0), adapted 2026-11-30.
import React from "react"
import { SeaLink } from "@/components/shared/sea-link"
import { Button, IconButton } from "@/components/ui/button"
import { Carousel, CarouselContent, CarouselDotButtons, CarouselItem } from "@/components/ui/carousel"
import { Skeleton } from "@/components/ui/skeleton"
import { LuPencil, LuPlus } from "react-icons/lu"
import { RiSignalTowerLine } from "react-icons/ri"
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

const STATUS_LABELS: Record<string, string> = {
    RELEASING: "播出中",
    FINISHED: "已完结",
    NOT_YET_RELEASED: "未播出",
    CANCELLED: "已取消",
}

const COLLECTION_STATE_LABELS: Record<string, string> = {
    wish: "想看",
    watching: "在看",
    completed: "看过",
    on_hold: "搁置",
    dropped: "抛弃",
}

export function MediaEntryCard({ work, priority = false, airingProgress = false, showStatus = true }: {
    work: BrowseWork; priority?: boolean; airingProgress?: boolean; showStatus?: boolean
}) {
    const user = useLocalUser()
    const cardRef = React.useRef<HTMLDivElement | null>(null)
    const openTimerRef = React.useRef<number | null>(null)
    const closeTimerRef = React.useRef<number | null>(null)
    const [popupOpen, setPopupOpen] = React.useState(false)
    const [anchorRect, setAnchorRect] = React.useState<HoverPopupAnchorRect | null>(null)
    const [editorOpen, setEditorOpen] = React.useState(false)
    const entry = useCollectionEntry(user?.id, work.id, Boolean(user) && editorOpen)
    const progress = entry.data?.progress ?? work.collectionProgress
    const collected = entry.data?.collected ?? Boolean(work.collectionState)
    const collectionState = entry.data?.state ?? work.collectionState ?? ""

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
        if (typeof window === "undefined" || window.innerWidth < 1024) return
        clearTimers()
        openTimerRef.current = window.setTimeout(() => {
            const rect = cardRef.current?.getBoundingClientRect()
            if (!rect || rect.width <= 0) return
            setAnchorRect({ top: rect.top, left: rect.left, width: rect.width, height: rect.height })
            setPopupOpen(true)
        }, delayMs)
    }, [clearTimers])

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
        work.status ? STATUS_LABELS[work.status] || "" : "",
        work.totalEpisodes ? `共 ${work.totalEpisodes} 集` : (work.airedEpisodes ? `已播 ${work.airedEpisodes} 集` : ""),
    ].filter(Boolean)

    return <MediaEntryCardContainer
        ref={cardRef}
        onPointerEnter={event => {
            if (event.pointerType === "touch") return
            openWithDelay(80)
        }}
        onPointerLeave={event => {
            if (event.pointerType === "touch") return
            scheduleClose()
        }}
        onBlurCapture={event => {
            if (!event.currentTarget.contains(event.relatedTarget)) scheduleClose()
        }}
    >
        <SeaLink href={mediaPath(work)} aria-label={work.title} className="peer flex flex-col h-full">
            <div data-media-entry-card-body className="media-entry-card__body aspect-[6/8] flex-none rounded-[--radius] object-cover object-center relative overflow-hidden isolate select-none">
                <MediaPoster work={work} priority={priority} className="group-hover/media-entry-card:scale-105 transition-transform motion-reduce:transition-none" />
                <div className="absolute inset-x-0 bottom-0 h-[35%] pointer-events-none bg-gradient-to-t from-black/80 via-black/25 to-transparent" />
                {typeof progress === 'number' && progress > 0 && <span className="absolute top-0 left-0 rounded-br-lg bg-black/80 px-2.5 py-1.5 text-sm font-semibold text-white"
                    aria-label={`观看进度 ${progress} 集`}>{progress} 集</span>}
                {showStatus && (airingProgress && work.airedEpisodes ? <span className="absolute top-0 right-0 rounded-bl-lg bg-black/80 px-2.5 py-1.5 text-sm font-semibold text-white"
                    aria-label={`已播 ${work.airedEpisodes} 集`}>{work.airedEpisodes}{work.totalEpisodes ? ' / ' + work.totalEpisodes : ' 集'}</span>
                    : work.status === "RELEASING" && <span className="absolute top-2 right-1.5 rounded-full bg-brand-500 text-white px-3 py-1.5 text-sm" aria-label="播出中"><RiSignalTowerLine aria-hidden="true" /></span>)}
            </div>
            <div data-media-entry-card-title-section className="pt-2 space-y-1 flex flex-col h-full select-none">
                <p data-media-entry-card-title-section-title className="text-pretty font-medium min-[2000px]:font-semibold text-sm lg:text-[1rem] line-clamp-2">{work.title}</p>
                {work.year && <p data-media-entry-card-title-section-year-season className="text-sm text-[--muted]">
                    {work.year} 年{work.season && ` ${work.season}季`}
                </p>}
            </div>
        </SeaLink>
        {user && <div className="absolute right-2 top-2 z-20 flex gap-1 transition-opacity md:opacity-0 md:group-hover/media-entry-card:opacity-100 md:group-focus-within/media-entry-card:opacity-100">
            <IconButton
                size="xs"
                intent="gray-basic"
                className="bg-black/70 text-white"
                aria-label={collected ? `编辑收藏 ${work.title}` : `收藏 ${work.title}`}
                title={collected ? '编辑收藏' : '收藏'}
                icon={collected ? <LuPencil /> : <LuPlus />}
                onClick={() => setEditorOpen(true)}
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
                status={work.status}
                progress={progress}
                airedEpisodes={work.airedEpisodes}
                totalEpisodes={work.totalEpisodes}
            />
            <MediaEntryCardHoverPopupBody>
                <SeaLink
                    href={mediaPath(work)}
                    className="block text-center text-pretty font-medium text-sm lg:text-base leading-snug line-clamp-2 text-white hover:text-brand-200"
                    onClick={() => setPopupOpen(false)}
                >
                    {work.title}
                </SeaLink>
                {metaParts.length > 0 && (
                    <p className="text-center text-xs text-gray-300 line-clamp-1">
                        {metaParts.join(" · ")}
                    </p>
                )}
                {user ? (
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
                {work.ratings.bangumi ? (
                    <BangumiScore score={work.ratings.bangumi} bangumiId={work.bangumiId} />
                ) : <span />}
                {work.genres.length > 0 && (
                    <span className="truncate text-xs text-gray-400">
                        {work.genres.slice(0, 2).join(" · ")}
                    </span>
                )}
            </MediaEntryCardHoverPopupFooter>
        </MediaEntryCardHoverPopup>
        {editorOpen && user && <CollectionEditor uid={user.id} work={work} close={() => setEditorOpen(false)} />}
    </MediaEntryCardContainer>
}

export function DiscoverTrending({ title, items, filterGenres = false, loading = false, airingProgress = false }: {
    title: string; items: BrowseWork[]; filterGenres?: boolean; loading?: boolean; airingProgress?: boolean
}) {
    const [selectedGenre, setSelectedGenre] = React.useState("")
    const usedGenres = new Set(items.flatMap(work => work.genres))
    const genres = standardGenres.filter(genre => usedGenres.has(genre))
    const active = genres.includes(selectedGenre) ? selectedGenre : ""
    // CarouselDotButtons uses the original 30-page cap. Keep data rows short
    // and allow a genre filter to select from the full source.
    const filtered = items.filter(work => !active || work.genres.includes(active)).slice(0, 24)
    if (!loading && filtered.length === 0) return null

    return <section className="space-y-2 z-[5] relative" data-discover-section>
        <h2>{title}</h2>
        <Carousel className="w-full max-w-full" gap="md" opts={{ align: "start", dragFree: true }}>
            {filterGenres && genres.length > 0 && <MediaGenreSelector items={[
                { name: "全部", isCurrent: !active, onClick: () => setSelectedGenre("") },
                ...genres.map(genre => ({ name: genre, isCurrent: active === genre, onClick: () => setSelectedGenre(genre) })),
            ]} />}
            <CarouselDotButtons flag={active} />
            <CarouselContent>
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
