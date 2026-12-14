import { Card, CardContent } from "@/components/ui/card"
import { cn } from "@/components/ui/core/styling"
import React, { useRef, useState } from "react"

type SettingsCardProps = { title?: string; description?: string; children: React.ReactNode }

/** Seanime's settings-card surface, retained for Anime115 settings sections. */
export function SettingsNavCard({ children }: SettingsCardProps) {
    return <div className="pb-4"><div className="p-0">{children}</div></div>
}

export function SettingsCard({ title, description, children, className }: SettingsCardProps & { className?: string }) {
    const [position, setPosition] = useState({ x: 0, y: 0 })
    const cardRef = useRef<HTMLDivElement>(null)
    const handleMouseMove = (event: React.MouseEvent<HTMLDivElement>) => {
        if (!cardRef.current) return
        const rect = cardRef.current.getBoundingClientRect()
        setPosition({ x: event.clientX - rect.left, y: event.clientY - rect.top })
    }
    void position
    return <div className="space-y-4">
        {(title || description) && <div>{title && <p className="font-semibold">{title}</p>}{description && <p className="text-sm text-[--muted]">{description}</p>}</div>}
        <Card ref={cardRef} onMouseMove={handleMouseMove} className={cn("group/settings-card relative lg:dark:bg-[--paper] rounded-xl divide-y-2 divide-gray-700/40 overflow-clip", className)}>
            {React.Children.map(children, child => child ? <CardContent className="p-3 hover:bg-gray-900 transition-colors">{child}</CardContent> : null)}
        </Card>
    </div>
}

export function SettingsPageHeader({ title, description, icon: Icon }: { title: string; description?: string; icon?: React.ElementType }) {
    return <div className="flex items-center gap-3">
        {Icon && <div className="p-2 rounded-lg bg-gradient-to-br from-brand-500/10 to-brand-500/10 border border-[--border]"><Icon className="text-2xl text-brand-600 dark:text-brand-400" /></div>}
        <div><h3 className="text-xl font-semibold">{title}</h3>{description && <p className="text-base text-[--muted]">{description}</p>}</div>
    </div>
}
