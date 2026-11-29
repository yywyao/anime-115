import React from "react"
import { BiArchive, BiErrorCircle } from "react-icons/bi"
import { Skeleton as SeanimeSkeleton } from "@/components/ui/skeleton"
export { Notice, Modal, displayTitle } from "./business/ui.jsx"

export function Skeleton({ count = 4, className = "h-12", poster = false }) {
    return <div role="status" aria-label="加载中" className={poster ? "grid grid-cols-3 gap-3 md:grid-cols-6" : "space-y-2"} aria-busy="true">
        {Array.from({ length: count }, (_, index) => <SeanimeSkeleton key={index} className={poster ? "aspect-[6/8] rounded-[--radius]" : className} />)}
    </div>
}

/** @param {{title: string, icon?: string, children?: React.ReactNode}} props */
export function EmptyState({ title, icon = "empty", children }) {
    const Icon = icon === "error" ? BiErrorCircle : BiArchive
    return <div role="status" className="grid justify-items-center gap-2 rounded-[--radius] border border-dashed border-[--border] p-8 text-center text-sm text-[--muted]">
        <Icon className="text-3xl" aria-hidden="true" /><p>{title}</p>{children}
    </div>
}
