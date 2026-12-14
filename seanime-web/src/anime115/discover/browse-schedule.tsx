import React from "react"
import { useQuery } from "@tanstack/react-query"
import { Select } from "@/components/ui/select"
import { StaticTabs } from "@/components/ui/tabs"
import { api } from "../api.js"
import { browseDates, seasonNames, useBrowseData } from "../browse-data"
import { CatalogueError, DiscoverTrending } from "./discover-trending"

const week = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"]

export function BrowseSchedule() {
    const { year, quarter } = browseDates()
    const [selection, setSelection] = React.useState({ year, season: seasonNames[quarter] })
    const [day, setDay] = React.useState<number | null>(null)
    const config = useQuery({
        queryKey: ["catalogue", "seasons"],
        queryFn: ({ signal }) => api("/seasons", { signal }) as Promise<{ years: number[] }>,
    })
    const data = useBrowseData(undefined, selection)
    const items = day === null ? data.seasonal : data.seasonal.filter(work => work.weekday === day)

    return <div className="space-y-6">
        <div className="flex flex-wrap items-center gap-3">
            <Select aria-label="年份" value={String(selection.year)}
                options={(config.data?.years || [year]).map(value => ({ value: String(value), label: value + " 年" }))}
                onValueChange={value => setSelection(previous => ({ ...previous, year: Number(value) }))} />
            <Select aria-label="季度" value={selection.season}
                options={seasonNames.map(season => ({ value: season, label: season + "季" }))}
                onValueChange={season => setSelection(previous => ({ ...previous, season }))} />
        </div>
        <StaticTabs className="w-fit max-w-full flex-wrap" items={[
            { name: "全部", isCurrent: day === null, onClick: () => setDay(null) },
            ...week.map((name, index) => ({ name, isCurrent: day === index, onClick: () => setDay(index) })),
        ]} />
        <DiscoverTrending title={selection.year + " 年 " + selection.season + "季"} items={items} loading={data.loading} />
        <CatalogueError error={data.error} retry={data.retry} />
        {!data.loading && !items.length && !data.error && <p className="text-[--muted]" role="status">暂无播出资料</p>}
    </div>
}
