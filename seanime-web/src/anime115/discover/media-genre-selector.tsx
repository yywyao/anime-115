// Seanime v3.10.5 app/(main)/_features/media/_components/media-genre-selector.tsx.
// GPL-3.0. Adapted to use the Anime115 parent container on 2026-11-30.
import { cn } from "@/components/ui/core/styling"
import { HorizontalDraggableScroll } from "@/components/ui/horizontal-draggable-scroll"
import { StaticTabs, StaticTabsItem } from "@/components/ui/tabs"
import React from "react"

type MediaGenreSelectorProps = {
    items: StaticTabsItem[]
    className?: string
    staticTabsClass?: string,
    staticTabsTriggerClass?: string
}

export function MediaGenreSelector(props: MediaGenreSelectorProps) {

    const {
        items,
        className,
        staticTabsClass,
        staticTabsTriggerClass,
        ...rest
    } = props

    return (
        <>
            <HorizontalDraggableScroll
                data-media-genre-selector
                className={cn(
                    "scroll-pb-1 flex",
                    className,
                )}
            >
                <div data-media-genre-selector-scroll-container className="shrink-0"></div>
                <StaticTabs
                    className={cn(
                        "px-2 overflow-visible gap-2 py-4 w-fit",
                        staticTabsClass,
                    )}
                    triggerClass={cn(
                        "text-base",
                        staticTabsTriggerClass,
                    )}
                    items={items}
                />
                <div data-media-genre-selector-scroll-container-end className="flex flex-1"></div>
            </HorizontalDraggableScroll>
        </>
    )
}
