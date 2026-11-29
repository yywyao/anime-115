// Portions of Seanime media-entry-card-components.tsx, licensed GPL-3.0. Adapted 2026-11-30 for Anime115.

import React from "react"
import { cn } from "@/components/ui/core/styling"
import { SeaImage } from "@/components/shared/sea-image"
import { SeaLink } from "@/components/shared/sea-link"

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

export function MediaEntryCardContainer(props: MediaEntryCardContainerProps) {

    const {
        children,
        className,
        ...rest
    } = props

    return (
        <div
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
}

//////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////

type MediaEntryCardOverlayProps = {
    overlay?: React.ReactNode
}

export function MediaEntryCardOverlay(props: MediaEntryCardOverlayProps) {

    const {
        overlay,
        ...rest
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
        format,
        ...rest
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
