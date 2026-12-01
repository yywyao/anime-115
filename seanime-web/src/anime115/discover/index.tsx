// Based on Seanime v3.10.5 app/(main)/discover/page.tsx and
// app/(main)/_features/home/home-screen.tsx (GPL-3.0). Adapted 2026-11-30.
import { PageWrapper } from "@/components/shared/page-wrapper"
import { SeaLink } from "@/components/shared/sea-link"
import { Button } from "@/components/ui/button"
import { StaticTabs } from "@/components/ui/tabs"
import { AnimatePresence, motion } from "motion/react"
import React from "react"
import { TbReportSearch } from "react-icons/tb"
import type { BrowseData } from "../browse-data"
import { ReleaseCalendar } from "./release-calendar"
import { DiscoverPageHeader } from "./discover-page-header"
import { CatalogueError, DiscoverTrending } from "./discover-trending"

export function SeanimeDiscoverPage({ data, user }: { data: BrowseData; user: { id: number } | null }) {
    const [pageType, setPageType] = React.useState<"anime" | "schedule">("anime")

    return (
        <>
            <DiscoverPageHeader items={data.featured} loading={data.loading} />
            <motion.div
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                transition={{ duration: 0.5, delay: 0.6 }}
                className="p-4 sm:p-8 space-y-10 pb-10 relative z-[6]"
                data-discover-page-container
            >
                <div className={`${data.featured.length||data.loading?'lg:absolute lg:-top-10':''} w-full left-0 flex gap-4 p-4 items-center justify-center flex-wrap`}
                    data-discover-page-header-tabs-container>
                    <div className="max-w-fit border rounded-full overflow-hidden" data-discover-page-header-tabs-inner-container>
                        <StaticTabs className="h-full py-0"
                            triggerClass="px-4 py-2 h-full rounded-full border-transparent"
                            pillClass="rounded-full border-transparent"
                            items={[
                                { name: "动漫", isCurrent: pageType === "anime", onClick: () => setPageType("anime") },
                                { name: "日历", isCurrent: pageType === "schedule", onClick: () => setPageType("schedule") },
                            ]}
                        />
                    </div>
                </div>
                <AnimatePresence mode="wait" initial={false}>
                    {pageType === "anime" && <PageWrapper key="anime" className="relative 2xl:order-first pb-10 pt-4 space-y-8"
                        data-discover-page-anime-container
                    >
                        {data.popularityLabel && <DiscoverTrending title={data.popularityLabel} items={data.popular} />}
                        {data.recent.length > 0
                            ? <DiscoverTrending title="最近播出" items={data.recent} airingProgress />
                            : <DiscoverTrending title="最近开播" items={data.recentlyPremiered} />}
                        <DiscoverTrending title="本季新番" items={data.seasonal} filterGenres loading={data.loading} />
                        <DiscoverTrending title="Bangumi 高分" items={data.highRated} />
                        <DiscoverTrending title="即将开播" items={data.upcoming} />
                        <DiscoverTrending title="上一季" items={data.previous} />
                        <CatalogueError error={data.error} retry={data.retry} />
                        {!data.loading && !data.seasonal.length && !data.error && <p role="status" className="text-[--muted]">暂无本季作品</p>}
                    </PageWrapper>}
                    {pageType === "schedule" && <PageWrapper key="schedule" className="relative 2xl:order-first pb-10 pt-4 space-y-8">
                        <ReleaseCalendar user={user} />
                    </PageWrapper>}
                </AnimatePresence>
            </motion.div>
        </>
    )
}

export function SeanimeHomeScreen({ data, user }: { data: BrowseData; user: { is_admin: boolean } | null }) {
    const personal = [
        { title: "我的收藏", items: data.collections },
        { title: "正在追番", items: data.following },
        { title: "今日更新", items: data.todayUpdates },
        { title: "最近入库", items: data.recentLibrary },
        { title: "管理中的作品", items: data.managed },
    ].filter(section => section.items.length)
    const sections = user && personal.length ? personal : [
        { title: "本季推荐", items: data.highRated.length ? data.highRated : data.seasonal, loading: data.loading },
    ]

    return (
        <div data-home-screen className="contents">
            <DiscoverPageHeader items={data.featured} loading={data.loading} />
            {user && <div data-home-toolbar className="p-4 sm:px-8 relative z-[5]">
                <SeaLink href={user.is_admin ? "/library?tab=reconcile" : "/library"}>
                    <Button intent="gray-outline" rounded leftIcon={<TbReportSearch aria-hidden="true" />}>{user.is_admin ? "媒体对账" : "媒体库"}</Button>
                </SeaLink>
            </div>}
            <PageWrapper className="relative z-[6] 2xl:order-first pb-10 pt-4 px-4 sm:px-8">
                {sections.map((section, index) => <React.Fragment key={section.title}>
                    {index > 0 && <div data-home-screen-item-divider={index} className="h-8" />}
                    <DiscoverTrending {...section} />
                </React.Fragment>)}
                <CatalogueError error={data.error} retry={data.retry} />
                {!sections.some(section => section.items.length) && !data.loading && !data.error && <p role="status" className="text-[--muted]">暂无本季作品</p>}
            </PageWrapper>
        </div>
    )
}
