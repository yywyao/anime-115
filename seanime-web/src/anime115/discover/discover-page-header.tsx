// Seanime v3.10.5 app/(main)/discover/_components/discover-page-header.tsx.
// GPL-3.0. Anime115 adaptation 2026-11-30.
import { SeaImage } from "@/components/shared/sea-image"
import { SeaLink } from "@/components/shared/sea-link"
import { IconButton } from "@/components/ui/button"
import { cn } from "@/components/ui/core/styling"
import { ScrollArea } from "@/components/ui/scroll-area"
import { Skeleton } from "@/components/ui/skeleton"
import { motion, useReducedMotion } from "motion/react"
import React from "react"
import { LuChevronLeft, LuChevronRight, LuPause, LuPlay } from "react-icons/lu"
import type { BrowseWork } from "../browse-data"
import { BangumiScore } from "../bangumi-score"
import { ArtworkImage, useArtwork, useArtworkCandidate } from "../artwork"

const MotionImage = motion.create(SeaImage)
const TRANSPARENT_SIDEBAR_BANNER_IMG_STYLE = "lg:w-[calc(100%_+_5rem)] lg:left-[-5rem]"
export const mediaPath = (work: BrowseWork) => work.anilistOnly && work.externalUrl
    ? work.externalUrl
    : "/detail/" + encodeURIComponent(work.id)

export function MediaPoster({ work, priority = false, className }: { work: BrowseWork; priority?: boolean; className?: string }) {
    return <ArtworkImage
        candidates={[work.posterCandidates, work.poster, work.posterFallback]}
        portrait fallback
        alt=""
        fill
        priority={priority}
        draggable={false}
        className={cn("object-cover object-center", className)}
    />
}

function HeaderCarouselDots({ items, currentIndex, setCurrentIndex, className }: {
    items: BrowseWork[]; currentIndex: number; setCurrentIndex: (index: number) => void; className?: string
}) {
    if (items.length <= 1) return null
    return (
        <div className={cn("items-center gap-2 z-[10] flex-wrap", className)}
            data-discover-page-header-carousel-dots>
            {items.map((work, index) => <button
                type="button"
                key={work.id}
                className={cn(
                    "relative h-1.5 rounded-sm transition-all duration-300 motion-reduce:transition-none cursor-pointer after:absolute after:inset-x-0 after:-inset-y-2 after:content-['']",
                    index === currentIndex ? "w-6 bg-[--muted]" : "w-3 bg-[--subtle] hover:bg-gray-300",
                )}
                onClick={() => setCurrentIndex(index)}
                aria-current={index === currentIndex}
                aria-label={`转到第 ${index + 1} 部`}
            />)}
        </div>
    )
}

function BannerImage({ media, src, fail, direction }: { media: BrowseWork; src?: string; fail: (network?: boolean) => void; direction: number }) {
    const reduced = useReducedMotion()
    const handlers = useArtworkCandidate(src, fail, { landscape: true })
    return (
        <div data-discover-page-header-banner-image className={cn(
            "h-[26rem] sm:h-[28rem] lg:h-[38rem] w-full flex-none object-cover object-center absolute top-0 overflow-hidden pointer-events-none",
            TRANSPARENT_SIDEBAR_BANNER_IMG_STYLE,
        )}>
            <div className="w-full h-full absolute z-[1] overflow-hidden">
                {src && <MotionImage key={media.id + src}
                    src={src} alt="" fill priority {...handlers}
                    initial={{ opacity: reduced ? 1 : 0, x: reduced ? 0 : `${direction * 5}%`, scale: reduced ? 1 : 1.05 }}
                    animate={{ opacity: 1, x: 0, scale: 1 }}
                    transition={{ duration: reduced ? 0 : 0.65 }}
                    className="object-cover object-center z-[1]"
                />}
            </div>
            <div className="absolute inset-0 z-[2] bg-black/25" />
            {/* Top subtle vignette */}
            <div className="w-full absolute z-[2] top-0 h-[6rem] opacity-40 bg-gradient-to-b from-[--background] to-transparent" />
            {/* Left sidebar readability protection */}
            <div
                className="hidden lg:block z-[2] h-full w-[7rem] absolute left-0"
                style={{ background: "linear-gradient(to right, rgba(7,7,7,0.92) 0%, rgba(7,7,7,0.72) 55%, rgba(7,7,7,0) 100%)" }}
            />
            {/* Localized text-area scrim leaving right artwork vibrant */}
            <div
                className="z-[2] h-full w-[82%] lg:w-[78%] xl:w-[72%] absolute left-0"
                style={{
                    background:
                        "linear-gradient(to right, rgba(7,7,7,0.88) 0%, rgba(7,7,7,0.78) 52%, rgba(7,7,7,0.55) 82%, rgba(7,7,7,0) 100%)",
                }}
            />
            {/* Smooth monotonic bottom fade terminating seamlessly at --background */}
            <div
                className="w-full z-[3] absolute bottom-0 h-[15rem] lg:h-[21rem]"
                style={{
                    background:
                        "linear-gradient(to bottom, transparent 0%, color-mix(in srgb, var(--background) 16%, transparent) 28%, color-mix(in srgb, var(--background) 48%, transparent) 58%, color-mix(in srgb, var(--background) 82%, transparent) 82%, var(--background) 100%)",
                }}
            />
        </div>
    )
}

function AiringMetadata({ media }: { media: BrowseWork }) {
    return <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
        <BangumiScore bare score={media.ratings.bangumi} bangumiId={media.bangumiId} className="!border-white/20 !text-brand-300" />
    </div>
}

function HeroTitle({ title }: { title: string }) {
    const reduced = useReducedMotion()
    const characters = React.useMemo(() => Array.from(title), [title])

    return <h2
        title={title}
        aria-label={title}
        data-discover-page-header-title
        className="[text-shadow:_0_2px_12px_rgb(0_0_0_/_80%)] text-white font-bold line-clamp-2 group-focus-visible/title:line-clamp-none pb-1 max-w-lg text-pretty text-base sm:text-2xl lg:text-[1.75rem] xl:text-[2rem] !leading-tight [overflow-wrap:anywhere]"
    >
        <span aria-hidden="true">
            {characters.map((character, index) => <motion.span
                key={`${index}-${character}`}
                className="inline-block whitespace-pre"
                initial={reduced ? false : { opacity: 0, y: 8 }}
                animate={{ opacity: 1, y: 0 }}
                transition={reduced ? { duration: 0 } : {
                    type: "spring",
                    stiffness: 520,
                    damping: 25,
                    mass: 0.55,
                    delay: Math.min(index * 0.022, 0.3),
                }}
            >{character}</motion.span>)}
        </span>
    </h2>
}

function MediaMetadata({ media, onHoverChange }: {
    media: BrowseWork; onHoverChange: (hovering: boolean) => void
}) {
    const reduced = useReducedMotion()
    const title = media.chineseTitle || media.title
    return (
        <motion.div
            className="relative flex w-fit max-w-full items-center gap-3 overflow-hidden px-3 py-4 sm:gap-5 lg:gap-6 lg:p-6 lg:pr-3"
            data-discover-page-header-media-metadata
            onMouseEnter={() => onHoverChange(true)}
            onMouseLeave={() => onHoverChange(false)}
            onFocus={() => onHoverChange(true)}
            onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) onHoverChange(false) }}
            initial={reduced ? false : { opacity: 0, x: 20 }}
            animate={{ opacity: 1, x: 0 }}
            exit={reduced ? undefined : { opacity: 0, x: -20 }}
            transition={{ type: "spring", damping: 20, stiffness: 100 }}
        >
            <motion.div className="flex-none" initial={reduced ? false : { opacity: 0, scale: 0.7 }} animate={{ opacity: 1, scale: 1 }} transition={{ duration: 0.5 }}>
                <SeaLink href={mediaPath(media)} aria-label={title}>
                    <div className="relative aspect-[9/14] w-[clamp(6rem,20vw,11.25rem)] overflow-hidden rounded-[--radius-md] bg-[--background] shadow-md">
                        <MediaPoster work={media} priority />
                    </div>
                </SeaLink>
            </motion.div>
            <motion.div className="relative isolate flex-auto space-y-2.5 z-[1] min-w-0" initial={reduced ? false : { opacity: 0, x: 10 }} animate={{ opacity: 1, x: 0 }} transition={{ duration: 0.5 }}>
                <div aria-hidden="true" className="pointer-events-none absolute -inset-3 -z-10 rounded-lg bg-black/75 blur-xl lg:hidden" />
                <SeaLink href={mediaPath(media)} className="group/title block w-fit max-w-full hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-[--ring]">
                    <HeroTitle key={`${media.id}:${title}`} title={title} />
                </SeaLink>
                {media.year && <p className="text-xs text-gray-100 sm:text-sm [text-shadow:_0_1px_8px_rgb(0_0_0_/_75%)]">
                    {media.year} 年{media.season && ` ${media.season}季`}
                </p>}
                <div className="flex flex-wrap gap-2">
                    {media.genres.slice(0, 3).map(genre => <div key={genre} className="text-xs font-semibold sm:text-sm text-gray-100 [text-shadow:_0_1px_8px_rgb(0_0_0_/_75%)]">{genre}</div>)}
                </div>
                <AiringMetadata media={media} />
                {media.overview && <ScrollArea className="max-w-lg text-xs leading-relaxed text-gray-200 sm:text-sm [text-shadow:_0_1px_8px_rgb(0_0_0_/_75%)]" viewportClass="max-h-16 pr-2 lg:max-h-[5.75rem]">{media.overview}</ScrollArea>}
            </motion.div>
        </motion.div>
    )
}

export function DiscoverPageHeader({ items, loading = false }: { items: BrowseWork[]; loading?: boolean }) {
    const reduced = useReducedMotion()
    const [selectedId, setSelectedId] = React.useState<string>()
    const [hovering, setHovering] = React.useState(false)
    const [focused, setFocused] = React.useState(false)
    const [paused, setPaused] = React.useState(false)
    const [direction, setDirection] = React.useState(1)
    const swipeStart = React.useRef<{ id: number; x: number; y: number } | null>(null)
    const currentIndex = Math.max(0, items.findIndex(work => work.id === selectedId))
    const media = items[currentIndex]
    const next = items[(currentIndex + 1) % items.length]
    const activeArt = useArtwork(media ? [media.backdropCandidates, media.backdrop] : [])

    function selectSlide(index: number, slideDirection = index < currentIndex ? -1 : 1) {
        if (!items[index] || index === currentIndex) return
        setDirection(slideDirection)
        setSelectedId(items[index].id)
    }

    function startSwipe(event: React.TouchEvent<HTMLDivElement>) {
        swipeStart.current = null
        if (items.length <= 1 || event.touches.length !== 1 || window.matchMedia('(min-width: 1024px)').matches) return
        const touch = event.touches[0]
        // Leave room for the browser's own edge navigation gesture.
        if (touch.clientX < 20 || touch.clientX > window.innerWidth - 20) return
        swipeStart.current = { id: touch.identifier, x: touch.clientX, y: touch.clientY }
    }

    function finishSwipe(event: React.TouchEvent<HTMLDivElement>) {
        const start = swipeStart.current
        swipeStart.current = null
        if (!start || event.touches.length) return
        const touch = Array.from(event.changedTouches).find(item => item.identifier === start.id)
        if (!touch) return
        const dx = touch.clientX - start.x
        const dy = touch.clientY - start.y
        if (Math.abs(dx) < 48 || Math.abs(dx) < Math.abs(dy) * 1.4) return
        const index = Math.max(0, Math.min(items.length - 1, currentIndex + (dx < 0 ? 1 : -1)))
        selectSlide(index, dx < 0 ? 1 : -1)
    }

    React.useEffect(() => {
        if (media && selectedId !== media.id) setSelectedId(media.id)
    }, [media?.id, selectedId])
    React.useEffect(() => {
        if (hovering || focused || paused || reduced || items.length <= 1 || !next) return
        const timer = window.setTimeout(() => {
            setDirection(1)
            setSelectedId(next.id)
        }, 12000)
        return () => window.clearTimeout(timer)
    }, [media?.id, next?.id, hovering, focused, paused, items.length, reduced])
    React.useEffect(() => {
        const connection = (navigator as Navigator & { connection?: { saveData?: boolean } }).connection
        if (!next?.backdrop || items.length < 2 || reduced || connection?.saveData) return
        const timer = window.setTimeout(() => {
            const image = new Image()
            image.fetchPriority = "low"
            image.src = next.backdrop!
        }, 350)
        return () => window.clearTimeout(timer)
    }, [next?.backdrop, items.length, reduced])
    if (!media) return loading ? <Skeleton className="h-[20rem] lg:h-[30rem] w-full" /> : null

    return (
        <>
            {/* Ambient low-luminance hero backdrop extending subtly behind lower sections */}
            <div
                data-discover-page-header-ambient
                aria-hidden="true"
                className="pointer-events-none fixed inset-0 z-[1] overflow-hidden select-none bg-[--background]"
            >
                {activeArt.src && (
                    <img
                        src={activeArt.src}
                        alt=""
                        className="h-full w-full object-cover object-center opacity-[0.075] blur-2xl scale-105 transition-opacity duration-700 motion-reduce:transition-none"
                    />
                )}
                <div
                    className="absolute inset-0"
                    style={{
                        background:
                            "linear-gradient(to bottom, color-mix(in srgb, var(--background) 12%, transparent) 0%, color-mix(in srgb, var(--background) 52%, transparent) 48%, color-mix(in srgb, var(--background) 82%, transparent) 100%)",
                    }}
                />
            </div>
            <motion.div data-discover-page-header className="relative z-[5] __header h-[20.5rem] [touch-action:pan-y_pinch-zoom] sm:h-[22rem] lg:h-[30rem] lg:[touch-action:auto]"
                initial={reduced ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ duration: reduced ? 0 : 1.2 }}
                onTouchStart={startSwipe} onTouchEnd={finishSwipe} onTouchCancel={() => { swipeStart.current = null }}
            >
                <BannerImage media={media} src={activeArt.src} fail={activeArt.fail} direction={direction} />
                <div className="relative z-[4] w-fit max-w-full px-1 pt-[3.5rem] sm:px-3 sm:pt-12 lg:pt-[4rem]" data-media-id={media.id}
                onFocusCapture={() => setFocused(true)} onBlurCapture={event => {
                    if (!event.currentTarget.contains(event.relatedTarget)) setFocused(false)
                }}>
                {items.length>1&&<div className="flex items-center gap-2 pl-3 lg:pl-6">
                    <IconButton size="xs" intent="gray-basic" icon={<LuChevronLeft />} aria-label="上一部"
                        onClick={() => selectSlide((currentIndex - 1 + items.length) % items.length, -1)} />
                    <HeaderCarouselDots items={items} currentIndex={currentIndex} setCurrentIndex={newIndex => selectSlide(newIndex)} className="flex max-w-[20rem]" />
                    <IconButton size="xs" intent="gray-basic" icon={<LuChevronRight />} aria-label="下一部"
                        onClick={() => selectSlide((currentIndex + 1) % items.length, 1)} />
                    {!reduced&&<IconButton size="xs" intent="gray-basic" icon={paused?<LuPlay />:<LuPause />}
                        aria-label={paused?'继续轮播':'暂停轮播'} onClick={()=>setPaused(value=>!value)} />}
                </div>}
                    <MediaMetadata key={media.id} media={media} onHoverChange={setHovering} />
                </div>
            </motion.div>
        </>
    )
}
