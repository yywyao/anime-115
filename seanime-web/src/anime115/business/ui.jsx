import React from "react"
import { Button } from "@/components/ui/button"
import { Modal as SeanimeModal } from "@/components/ui/modal"
import { Drawer } from "@/components/ui/drawer"

/** @param {{error?: string, children?: import('react').ReactNode}} props */
export function Notice({ error = "", children = null }) {
    return <p role={error ? "alert" : "status"} className={error ? "rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-700 dark:text-red-200" : "rounded-lg border border-[--border] p-3 text-sm text-[--muted]"}>{children || error}</p>
}

export function displayTitle(work = {}, scope = "default") {
    return String((scope === "home" && work.homeTitle) || work.tmdbTitle || work.title || work.name || work.series_title || "未命名作品").trim() || "未命名作品"
}

/** @param {{title: React.ReactNode, close: () => void, children: React.ReactNode, footer?: React.ReactNode, drawer?: boolean}} props */
export function Modal({ title, close, children, footer, drawer = false }) {
    const Dialog = drawer ? Drawer : SeanimeModal
    return <Dialog open onOpenChange={open => { if (!open) close?.() }} title={title} footer={footer}
        footerClass="shrink-0 flex flex-wrap gap-2" contentClass="anime115-dialog flex flex-col !overflow-hidden"
        closeButton={<Button size="sm" intent="gray-basic" aria-label="关闭">关闭</Button>}>
        <div className="min-h-0 space-y-3 overflow-y-auto overscroll-contain">{children}</div>
    </Dialog>
}

export { Button }
