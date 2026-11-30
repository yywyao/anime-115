// Seanime v3.10.5 app/(main)/discover/_components/discover-page-header.tsx.
// GPL-3.0. Anime115 adaptation 2026-11-30.
import { SeaImage } from "@/components/shared/sea-image"
import { SeaLink } from "@/components/shared/sea-link"
import { Button } from "@/components/ui/button"
import { Carousel, CarouselContent, CarouselItem, type CarouselApi } from "@/components/ui/carousel"
import { cn } from "@/components/ui/core/styling"
import { ScrollArea } from "@/components/ui/scroll-area"
import { Skeleton } from "@/components/ui/skeleton"
import { motion, useReducedMotion } from "motion/react"
import React from "react"
import { RiSignalTowerLine } from "react-icons/ri"
import { LuHeart } from "react-icons/lu"
import { ratingSources, statusLabel, type BrowseWork } from "../browse-data"
import { Modal } from "../ui.jsx"

const MotionImage = motion.create(SeaImage)
const TRANSPARENT_SIDEBAR_BANNER_IMG_STYLE = "lg:w-[calc(100%_+_5rem)] lg:left-[-5rem]"
export const mediaPath = (work: BrowseWork) => "/detail/" + encodeURIComponent(work.id)

export function MediaPoster({ work, priority = false, className }: { work: BrowseWork; priority?: boolean; className?: string }) {
    const [failed, setFailed] = React.useState<string[]>([])
    const src = [work.poster, work.posterFallback].find(url => url && !failed.includes(url))
    return src ? <SeaImage
        src={src}
        alt=""
        fill
        priority={priority}
        className={cn("object-cover object-center", className)}
        onError={() => setFailed(previous => [...previous, src])}
    /> : null
}

function HeaderCarouselDots({ items, currentIndex, setCurrentIndex }: {
    items: BrowseWork[]; currentIndex: number; setCurrentIndex: (index: number) => void
}) {
    if (items.length <= 1) return null
    return (
        <div className="hidden lg:flex items-center gap-2 z-[10] pl-8 max-w-[20rem] flex-wrap top-[4.5rem]"
            data-discover-page-header-carousel-dots>
            {items.map((work, index) => <button
                type="button"
                key={work.id}
                className={cn(
                    "h-1.5 rounded-sm transition-all duration-300 cursor-pointer",
                    index === currentIndex ? "w-6 bg-[--muted]" : "w-3 bg-[--subtle] hover:bg-gray-300",
                )}
                onClick={() => setCurrentIndex(index)}
                aria-current={index === currentIndex}
                aria-label={`转到第 ${index + 1} 部`}
            />)}
        </div>
    )
}

function BannerImage({ media }: { media: BrowseWork }) {
    const reduced = useReducedMotion()
    return (
        <div data-discover-page-header-banner-image className={cn(
            "h-[26rem] lg:h-[35rem] w-full flex-none object-cover object-center absolute top-0 bg-[--background] pointer-events-none",
            TRANSPARENT_SIDEBAR_BANNER_IMG_STYLE,
        )}>
            <div className="w-full z-[2] absolute bottom-[-10rem] h-[10rem] bg-gradient-to-b from-[--background] via-transparent via-100% to-transparent" />
            <div className="w-full absolute z-[2] top-0 h-[10rem] opacity-50 bg-gradient-to-b from-[--background] to-transparent" />
            <div className="w-full h-full absolute z-[1] overflow-hidden">
                    {media.backdrop && <MotionImage key={media.id}
                        src={media.backdrop} alt="" fill priority
                        initial={{ opacity: reduced ? 1 : 0 }} animate={{ opacity: 1 }}
                        transition={{ duration: reduced ? 0 : 0.65 }}
                        className="object-cover object-center z-[1] transition-all duration-1000"
                    />}
            </div>
            <div className="hidden lg:block max-w-[80rem] w-full z-[2] h-full absolute left-0 bg-gradient-to-r from-[--background] from-20% via-[--background] transition-opacity via-opacity-50 via-5% to-transparent opacity-70 duration-500" />
            <div className="hidden lg:block max-w-[10rem] w-full z-[2] h-full absolute left-0 bg-gradient-to-r from-[--background] via-[--background] transition-opacity via-opacity-50 via-5% to-transparent opacity-70 duration-500" />
            <div className="w-full z-[2] absolute bottom-0 h-[20rem] bg-gradient-to-t from-[--background] via-[--background] via-opacity-50 via-10% to-transparent" />
        </div>
    )
}

function MediaMetadata({ media, showScore, onHoverChange, onPreview }: {
    media: BrowseWork; showScore: boolean; onHoverChange: (hovering: boolean) => void; onPreview: () => void
}) {
    const reduced = useReducedMotion()
    const status = statusLabel(media.status)
    const provider = media.scoreSource && ratingSources[media.scoreSource]
    return (
        <motion.div
            className="flex items-center relative gap-6 p-6 pr-3 w-fit max-w-full overflow-hidden"
            data-discover-page-header-media-metadata
            onMouseEnter={() => onHoverChange(true)}
            onMouseLeave={() => onHoverChange(false)}
            onFocus={() => onHoverChange(true)}
            onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) onHoverChange(false) }}
            initial={reduced ? false : { opacity: 0, x: -40 }}
            animate={{ opacity: 1, x: 0 }}
            exit={reduced ? undefined : { opacity: 0, x: -20 }}
            transition={{ type: "spring", damping: 20, stiffness: 100 }}
        >
            <motion.div className="flex-none" initial={reduced ? false : { opacity: 0, scale: 0.7 }} animate={{ opacity: 1, scale: 1 }} transition={{ duration: 0.5 }}>
                <SeaLink href={mediaPath(media)} aria-label={media.title}>
                    <div className="w-[180px] h-[280px] relative rounded-[--radius-md] overflow-hidden bg-[--background] shadow-md">
                        <MediaPoster work={media} priority />
                    </div>
                </SeaLink>
            </motion.div>
            <motion.div className="flex-auto space-y-2 z-[1] min-w-0" initial={reduced ? false : { opacity: 0, x: 10 }} animate={{ opacity: 1, x: 0 }} transition={{ duration: 0.5 }}>
                <SeaLink href={mediaPath(media)}>
                    <h2 className="[text-shadow:_0_1px_10px_rgb(0_0_0_/_20%)] text-[--foreground] font-bold leading-8 line-clamp-2 pb-1 max-w-lg text-pretty text-3xl overflow-ellipsis">{media.title}</h2>
                </SeaLink>
                <div className="flex flex-wrap gap-2">
                    {media.genres.slice(0, 3).map(genre => <div key={genre} className="text-sm font-semibold px-1 text-[--foreground]">{genre}</div>)}
                </div>
                <div className="flex items-center max-w-lg gap-4">
                    {showScore && media.score !== undefined && <div className="rounded-full w-fit inline-flex items-center gap-2 border border-[--border] px-3 py-1 font-bold text-brand-700 dark:text-brand-300" aria-label={`${provider || ""} 评分 ${media.score.toFixed(1)}`}>
                        <LuHeart aria-hidden="true" className="size-3" />{media.score.toFixed(1)}
                    </div>}
                    {status && <p className="text-base text-brand-700 dark:text-brand-300 inline-flex items-center gap-1.5">
                        <RiSignalTowerLine aria-hidden="true" /> {status}
                    </p>}
                </div>
                <motion.div className="pt-0 left-0" initial={reduced ? false : { opacity: 0, x: 10 }} animate={{ opacity: 1, x: 0 }} transition={{ duration: 0.5 }}>
                    {media.overview && <ScrollArea className="max-w-lg h-[77px] mb-4 p-0 text-sm leading-5">{media.overview}</ScrollArea>}
                    <Button size="sm" intent="gray-outline" className="rounded-full" onClick={onPreview}>预览</Button>
                </motion.div>
            </motion.div>
        </motion.div>
    )
}

export function DiscoverPageHeader({ items, loading = false, showScore = true }: { items: BrowseWork[]; loading?: boolean; showScore?: boolean }) {
    const reduced = useReducedMotion()
    const [index, setIndex] = React.useState(0)
    const [hovering, setHovering] = React.useState(false)
    const [preview, setPreview] = React.useState<BrowseWork>()
    const [mobileCarousel, setMobileCarousel] = React.useState<CarouselApi>()
    const currentIndex = index < items.length ? index : 0
    const media = items[currentIndex]
    React.useEffect(() => {
        if (hovering || preview || reduced || items.length <= 1) return
        const timer = window.setInterval(() => {
            if (window.matchMedia("(min-width: 1024px)").matches) setIndex(previous => (previous + 1) % items.length)
        }, 12000)
        return () => window.clearInterval(timer)
    }, [currentIndex, hovering, items.length, preview, reduced])
    React.useEffect(() => {
        if (!mobileCarousel) return
        const update = () => {
            if (!window.matchMedia("(min-width: 1024px)").matches) setIndex(mobileCarousel.selectedScrollSnap())
        }
        mobileCarousel.on("select", update).on("reInit", update)
        return () => { mobileCarousel.off("select", update).off("reInit", update) }
    }, [mobileCarousel])
    const next = items[(currentIndex + 1) % items.length]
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
        <motion.div data-discover-page-header className="__header h-[18rem] lg:h-[30rem] overflow-hidden"
            initial={reduced ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ duration: reduced ? 0 : 1.2 }}
        >
            <BannerImage media={media} />
            <div className="absolute left-2 w-fit max-w-[calc(100%-1rem)] h-[20rem] z-[3] hidden lg:block top-[4rem]" data-media-id={media.id}>
                <HeaderCarouselDots items={items} currentIndex={currentIndex} setCurrentIndex={setIndex} />
                <MediaMetadata key={media.id} media={media} showScore={showScore} onHoverChange={setHovering} onPreview={() => setPreview(media)} />
            </div>
            <div className="relative z-[4] lg:hidden px-4 pt-20" data-discover-page-header-mobile-carousel>
                <Carousel setApi={setMobileCarousel} opts={{ align: "start", loop: items.length > 2 }} autoScroll={!preview}>
                    <CarouselContent>
                        {items.map(work => <CarouselItem className="basis-[88%]" key={work.id}>
                            <div className="flex items-center gap-3 p-2 bg-[color:color-mix(in_srgb,var(--background)_82%,transparent)] rounded-[--radius-md]">
                                <SeaLink href={mediaPath(work)} aria-label={work.title} className="relative aspect-[6/8] w-28 flex-none rounded overflow-hidden">
                                    <MediaPoster work={work} />
                                </SeaLink>
                                <div className="min-w-0 space-y-2">
                                    <h2 className="line-clamp-2 text-base font-semibold">{work.title}</h2>
                                    <p className="line-clamp-3 text-sm text-[--muted]">{work.overview}</p>
                                    <Button size="xs" intent="gray-outline" className="rounded-full" onClick={() => setPreview(work)}>预览</Button>
                                </div>
                            </div>
                        </CarouselItem>)}
                    </CarouselContent>
                </Carousel>
            </div>
            {preview && <Modal title={preview.title} close={() => setPreview(undefined)}>
                <p className="whitespace-pre-line">{preview.overview}</p>
                <SeaLink href={mediaPath(preview)} onClick={() => setPreview(undefined)}><Button intent="gray-outline">查看详情</Button></SeaLink>
            </Modal>}
        </motion.div>
    )
}
