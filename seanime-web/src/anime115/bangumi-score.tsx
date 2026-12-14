import { cn } from "@/components/ui/core/styling"

type BangumiScoreProps = {
    score?: number
    bangumiId?: string
    className?: string
    bare?: boolean
}

export function BangumiScore({ score, bangumiId, className, bare = false }: BangumiScoreProps) {
    if (typeof score !== "number" || !Number.isFinite(score) || score <= 0 || score > 10 || !bangumiId || !/^[1-9]\d*$/.test(bangumiId)) return null
    const value = score.toFixed(1)
    const content = <span
        className={cn("inline-flex min-h-7 items-center gap-1.5 text-base font-semibold leading-5 text-brand-700 dark:text-brand-300", bare ? "bg-transparent border-0" : "rounded-full border border-[--border] px-2 py-0.5", className)}
        aria-label={`Bangumi 评分 ${value}`}
    >
        <img src="/provider-logos/bangumi-user-reference.svg" alt="" aria-hidden="true" className="size-5 object-contain" />
        <strong className="leading-5">{value}</strong>
    </span>
    return <a href={`https://bgm.tv/subject/${bangumiId}`} target="_blank" rel="noreferrer" aria-label={`打开 Bangumi 作品页，评分 ${value}`}>{content}</a>
}
