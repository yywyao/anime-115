// Portions of Seanime media-entry-card-components.tsx, licensed GPL-3.0. Adapted 2026-11-30 for Anime115.

import React from "react"
import { createPortal } from "react-dom"
import { cn } from "@/components/ui/core/styling"
import { SeaImage } from "@/components/shared/sea-image"
import { SeaLink } from "@/components/shared/sea-link"
import { RiSignalTowerLine } from "react-icons/ri"
import { ArtworkImage } from "../artwork"

type MediaEntryCardImageProps = React.ComponentProps<typeof SeaImage> & {
    loadedClassName?: string
    faster?: boolean
}

function MediaEntryCardImage(props: MediaEntryCardImageProps) {
    const {
        className,
        loadedClassName = "opacity-100 scale-100",
        src,
        onLoad,
        faster,
        ...rest
    } = props

    const [loaded, setLoaded] = React.useState<"not-loaded" | "loaded" | "end">("not-loaded")
    const [prevSrc, setPrevSrc] = React.useState(src)
    const imageRef = React.useRef<HTMLImageElement | null>(null)

    if (src !== prevSrc) {
        setPrevSrc(src)
        setLoaded("not-loaded")
    }

    React.useEffect(() => {
        if (loaded !== "loaded") return

        const timeout = setTimeout(() => {
            setLoaded("end")
        }, 1000)

        return () => clearTimeout(timeout)
    }, [loaded])

    return (
        <>
            <span
                aria-hidden="true"
                className={cn(
                    "absolute inset-0 z-0 bg-gradient-to-br from-gray-900/80 via-gray-800/70 to-gray-950/80",
                    loaded !== "not-loaded" ? "opacity-0" : "opacity-100",
                )}
            />
            <SeaImage
                ref={imageRef}
                {...rest}
                src={src}
                decoding="async"
                onLoad={(event) => {
                    setLoaded("loaded")
                    onLoad?.(event)
                }}
                className={cn(
                    className,
                    "transition-[opacity,transform] ease-out motion-reduce:transition-none",
                    faster ? "duration-200" : loaded === "end" ? "duration-200" : "duration-400",
                    loaded !== "not-loaded" ? loadedClassName : (
                        faster ? "opacity-10" : "opacity-0 scale-[0.95]"
                    ),
                )}
            />
        </>
    )
}


type MediaEntryCardContainerProps = {
    children?: React.ReactNode
} & React.HTMLAttributes<HTMLDivElement>

export const MediaEntryCardContainer = React.forwardRef<HTMLDivElement, MediaEntryCardContainerProps>(
    function MediaEntryCardContainer(props, ref) {
        const {
            children,
            className,
            ...rest
        } = props

        return (
            <div
                ref={ref}
                data-media-entry-card-container
                className={cn(
                    "h-full col-span-1 group/media-entry-card relative flex flex-col place-content-stretch focus-visible:outline-0 flex-none",
                    className,
                )}
                {...rest}
            >
                {children}
            </div>
        )
    },
)

//////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////

type MediaEntryCardOverlayProps = {
    overlay?: React.ReactNode
}

export function MediaEntryCardOverlay(props: MediaEntryCardOverlayProps) {

    const {
        overlay,
    } = props

    return (
        <div
            data-media-entry-card-overlay
            className={cn(
                "absolute z-[14] top-0 left-0 w-full",
            )}
        >{overlay}</div>
    )
}

//////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////


type MediaEntryCardTitleSectionProps = {
    title: string
    season?: string
    year?: number
    format?: string
}

export function MediaEntryCardTitleSection(props: MediaEntryCardTitleSectionProps) {

    const {
        title,
        season,
        year,
    } = props

    return (
        <div data-media-entry-card-title-section className="pt-2 space-y-1 flex flex-col justify-between h-full select-none">
            <div>
                <p
                    data-media-entry-card-title-section-title
                    className="text-pretty font-medium min-[2000px]:font-semibold text-sm lg:text-[1rem] min-[2000px]:text-lg line-clamp-2"
                >{title}</p>
            </div>
            {(!!season || !!year) && <div>
                <p data-media-entry-card-title-section-year-season className="text-sm text-[--muted] inline-flex gap-1 items-center">
                    {season} {year}
                </p>
            </div>}
        </div>
    )
}

//////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////

export type HoverPopupAnchorRect = {
    top: number
    left: number
    width: number
    height: number
}

export function computeHoverPopupPosition(anchor: HoverPopupAnchorRect, viewportWidth: number, viewportHeight: number) {
    const popupWidth = Math.min(304, Math.max(248, Math.round(anchor.width * 1.18)))
    const minLeft = viewportWidth >= 1024 ? 88 : 12
    const maxLeft = Math.max(minLeft, viewportWidth - popupWidth - 16)
    const idealLeft = anchor.left + (anchor.width - popupWidth) / 2
    const left = Math.round(Math.max(minLeft, Math.min(idealLeft, maxLeft)))
    const estimatedHeight = 310
    const maxTop = Math.max(12, viewportHeight - estimatedHeight - 16)
    const top = Math.round(Math.max(12, Math.min(anchor.top - 10, maxTop)))
    return { top, left, width: popupWidth }
}

export function MediaEntryCardHoverPopup({
    open,
    anchorRect,
    onMouseEnter,
    onMouseLeave,
    children,
}: {
    open: boolean
    anchorRect: HoverPopupAnchorRect | null
    onMouseEnter?: () => void
    onMouseLeave?: () => void
    children?: React.ReactNode
}) {
    if (!open || !anchorRect || typeof document === "undefined") return null
    const pos = computeHoverPopupPosition(anchorRect, window.innerWidth, window.innerHeight)
    return createPortal(
        <div
            data-media-entry-card-hover-popup
            data-state="open"
            onMouseEnter={onMouseEnter}
            onMouseLeave={onMouseLeave}
            style={{ top: pos.top, left: pos.left, width: pos.width }}
            className={cn(
                "hidden lg:block fixed z-[60]",
                "rounded-[0.7rem] border border-white/10 bg-[#141417]/95 backdrop-blur-md",
                "shadow-2xl shadow-black/80 overflow-hidden select-none",
                "animate-in fade-in-0 zoom-in-95 duration-150",
            )}
        >
            <div data-media-entry-card-hover-popup-content className="p-2 flex flex-col gap-2">
                {children}
            </div>
        </div>,
        document.body,
    )
}

export function MediaEntryCardHoverPopupBanner({
    link,
    backdropCandidates,
    backdrop,
    status,
    progress,
    airedEpisodes,
    totalEpisodes,
}: {
    link: string
    backdropCandidates?: string[]
    backdrop?: string
    status?: string
    progress?: number
    airedEpisodes?: number
    totalEpisodes?: number
}) {
    return (
        <SeaLink href={link} tabIndex={-1} data-media-entry-card-hover-popup-banner-link className="block">
            <div
                data-media-entry-card-hover-popup-banner-container
                className="relative aspect-video w-full overflow-hidden rounded-[--radius] bg-gray-900 isolate"
            >
                <ArtworkImage
                    data-media-entry-card-hover-popup-banner-image
                    candidates={[backdropCandidates, backdrop]}
                    alt=""
                    fill
                    className="object-cover object-center transition-transform duration-300"
                />
                {status === "RELEASING" && (
                    <span
                        data-media-entry-card-hover-popup-banner-releasing-badge
                        aria-label="播出中"
                        className="absolute right-1.5 top-1.5 z-[4] inline-flex items-center justify-center rounded-full bg-brand-500 p-1.5 text-white shadow"
                    >
                        <RiSignalTowerLine aria-hidden="true" className="text-xs" />
                    </span>
                )}
                {(typeof progress === "number" && progress > 0) ? (
                    <span
                        data-media-entry-card-hover-popup-banner-progress
                        className="absolute bottom-0 left-0 z-[4] rounded-tr-md bg-black/80 px-2 py-1 text-xs font-semibold text-white"
                    >
                        已看 {progress}{totalEpisodes ? ` / ${totalEpisodes}` : " 集"}
                    </span>
                ) : airedEpisodes ? (
                    <span
                        data-media-entry-card-hover-popup-banner-progress
                        className="absolute bottom-0 left-0 z-[4] rounded-tr-md bg-black/80 px-2 py-1 text-xs font-semibold text-white"
                    >
                        已播 {airedEpisodes}{totalEpisodes ? ` / ${totalEpisodes} 集` : " 集"}
                    </span>
                ) : null}
                <div
                    data-media-entry-card-hover-popup-banner-gradient
                    className="pointer-events-none absolute inset-x-0 bottom-0 z-[2] h-[65%] bg-gradient-to-t from-[#141417] via-[#141417]/40 to-transparent"
                />
            </div>
        </SeaLink>
    )
}

export function MediaEntryCardHoverPopupBody({ children }: { children?: React.ReactNode }) {
    return (
        <div data-media-entry-card-hover-popup-body className="space-y-1.5 px-1 select-none">
            {children}
        </div>
    )
}

export function MediaEntryCardHoverPopupFooter({ children }: { children?: React.ReactNode }) {
    return (
        <div data-media-entry-card-hover-popup-footer className="flex items-center justify-between gap-2 px-1 pt-0.5">
            {children}
        </div>
    )
}
