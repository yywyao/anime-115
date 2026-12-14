// Based on Seanime v3.10.5 app/(main)/discover/page.tsx and
// app/(main)/_features/home/home-screen.tsx (GPL-3.0). Adapted 2026-11-30.
import { PageWrapper } from "@/components/shared/page-wrapper"
import { motion } from "motion/react"
import React from "react"
import type { BrowseData } from "../browse-data"
import { DiscoverPageHeader } from "./discover-page-header"
import { DiscoveryRows } from "./anilist-ranking"
import { CatalogueError, DiscoverTrending } from "./discover-trending"

export function SeanimeDiscoverPage({ data }: { data: BrowseData }) {
    return (
        <>
            <DiscoverPageHeader items={data.featured} loading={data.loading} />
            <motion.div
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                transition={{ duration: 0.5, delay: 0.6 }}
                className="p-4 sm:p-8 pb-10 relative z-[6]"
                data-discover-page-container
            >
                <PageWrapper className="relative 2xl:order-first pb-10 pt-4 space-y-8" data-discover-page-anime-container>
                    <DiscoveryRows data={data} />
                    <CatalogueError error={data.error} retry={data.retry} />
                    {!data.loading && !data.seasonal.length && !data.error && <p role="status" className="text-[--muted]">暂无本季作品</p>}
                </PageWrapper>
            </motion.div>
        </>
    )
}

export function SeanimeHomeScreen({ data, user }: { data: BrowseData; user: { is_admin: boolean } | null }) {
    const personal = [
        { title: "我的收藏", items: data.collections },
        { title: "正在追番", items: data.following },
        { title: "今日更新", items: data.todayUpdates },
        { title: "管理中的作品", items: data.managed },
    ].filter(section => section.items.length)
    const recommended = new Map(data.highRated.map(work => [work.id, work]))
    for (const work of data.seasonal) if (!recommended.has(work.id)) recommended.set(work.id, work)
    const sections = [
        ...(user ? personal : []),
        { title: "本季推荐", items: [...recommended.values()], loading: data.loading },
    ]

    return (
        <div data-home-screen className="contents">
            <DiscoverPageHeader items={data.featured} loading={data.loading} />
            <PageWrapper className="relative z-[6] 2xl:order-first pb-10 pt-4 px-4 sm:px-8">
                <DiscoveryRows data={data} compact />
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
