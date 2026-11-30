// Seanime v3.10.5 app/(main)/discover/_containers/discover-trending.tsx
// and media entry card composition (GPL-3.0), adapted 2026-11-30.
import React from "react"
import { SeaLink } from "@/components/shared/sea-link"
import { Button } from "@/components/ui/button"
import { Carousel, CarouselContent, CarouselDotButtons, CarouselItem } from "@/components/ui/carousel"
import { Skeleton } from "@/components/ui/skeleton"
import { RiSignalTowerLine } from "react-icons/ri"
import { type BrowseWork } from "../browse-data"
import { standardGenres } from "../catalogue-genres.js"
import { MediaEntryCardContainer } from "../media/media-entry-card-components"
import { MediaPoster, mediaPath } from "./discover-page-header"
import { MediaGenreSelector } from "./media-genre-selector"

export function MediaEntryCard({ work, priority = false, airingProgress = false }: { work: BrowseWork; priority?: boolean; airingProgress?: boolean }) {
    return <MediaEntryCardContainer>
        <SeaLink href={mediaPath(work)} aria-label={work.title} className="flex flex-col h-full">
            <div data-media-entry-card-body className="media-entry-card__body aspect-[6/8] flex-none rounded-[--radius] object-cover object-center relative overflow-hidden isolate select-none">
                <MediaPoster work={work} priority={priority} className="group-hover/media-entry-card:scale-110 transition-transform motion-reduce:transition-none" />
                <div className="absolute inset-x-0 bottom-0 h-[35%] pointer-events-none bg-gradient-to-t from-black/80 via-black/25 to-transparent" />
                {airingProgress && work.airedEpisodes ? <span className="absolute top-0 right-0 rounded-bl-lg bg-black/80 px-2.5 py-1.5 text-sm font-semibold text-white"
                    aria-label={`已播 ${work.airedEpisodes} 集`}>{work.airedEpisodes}{work.totalEpisodes ? ' / ' + work.totalEpisodes : ' 集'}</span>
                    : work.status === "RELEASING" && <span className="absolute top-2 right-1.5 rounded-full bg-brand-500 text-white px-3 py-1.5 text-sm" aria-label="播出中"><RiSignalTowerLine aria-hidden="true" /></span>}
            </div>
            <div data-media-entry-card-title-section className="pt-2 space-y-1 flex flex-col h-full select-none">
                <p data-media-entry-card-title-section-title className="text-pretty font-medium min-[2000px]:font-semibold text-sm lg:text-[1rem] line-clamp-2">{work.title}</p>
                {work.year && <p data-media-entry-card-title-section-year-season className="text-sm text-[--muted]">
                    {work.year} 年{work.season && ` ${work.season}季`}
                </p>}
            </div>
        </SeaLink>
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
