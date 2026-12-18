import { airingInfo, seasonLabel } from '../metaFormat'

/** Hero / 详情页共用的元信息行：时间 → 集数 → 放送状态（固定在最右槽位） */
export default function MetaLine({
  date,
  eps,
  weekday,
  center = false,
  className = '',
}: {
  date?: string | null
  eps?: number | null
  weekday?: number | null
  center?: boolean
  className?: string
}) {
  const dl = seasonLabel(date)
  const air = airingInfo(weekday, date, eps)
  return (
    <div
      className={`flex flex-wrap items-center gap-x-3 gap-y-1 text-[12.5px] font-medium text-fg-2 ${
        center ? 'justify-center' : ''
      } ${className}`}
    >
      {dl && <span>{dl}</span>}
      {!!eps && <span>{eps} 集</span>}
      <span className={`inline-flex items-center gap-1.5 ${air.active ? 'text-brand-200' : 'text-fg-3'}`}>
        {air.active && <span className="pulse-dot h-1.5 w-1.5 rounded-full bg-brand-300" />}
        {air.label}
      </span>
    </div>
  )
}