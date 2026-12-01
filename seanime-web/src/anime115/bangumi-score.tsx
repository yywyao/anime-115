import { cn } from "@/components/ui/core/styling"

type BangumiScoreProps = {
    score?: number
    bangumiId?: string
    className?: string
}

/** The only public score shown in browse Hero and detail metadata. */
export function BangumiScore({ score, bangumiId, className }: BangumiScoreProps) {
    if (typeof score !== "number" || !Number.isFinite(score) || score <= 0) return null
    const value = score.toFixed(1)
    const content = <span
        className={cn("inline-flex min-h-7 items-center gap-1.5 rounded-full border border-[--border] px-2 py-0.5 font-semibold text-brand-700 dark:text-brand-300", className)}
        aria-label={`Bangumi 评分 ${value}`}
    >
        <img src="/provider-logos/bangumi-official.png" alt="" aria-hidden="true" className="h-3.5 w-auto max-w-16 object-contain" />
        <strong>{value}</strong>
    </span>
    return bangumiId ? <a href={`https://bgm.tv/subject/${encodeURIComponent(bangumiId)}`} target="_blank" rel="noreferrer" aria-label={`打开 Bangumi 作品页，评分 ${value}`}>{content}</a> : content
}
