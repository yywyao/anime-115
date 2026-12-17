import { seasonOf, yearOf } from './components/BgmCard'

export const WEEKDAYS = ['', '周一', '周二', '周三', '周四', '周五', '周六', '周日']

/** 统一的时间格式（Hero 与详情页共用）：2026 秋番 */
export function seasonLabel(date?: string | null) {
  const y = yearOf(date)
  const s = seasonOf(date)
  if (!y) return ''
  return s ? `${y} ${s}番` : y
}

/** 统一的放送状态文案与固定位置：放送中带星期；无放送日视为已完结 */
export function airingInfo(weekday?: number | null) {
  if (weekday) {
    const wd = WEEKDAYS[weekday] || ''
    return { active: true, label: wd ? `${wd} 放送中` : '放送中' }
  }
  return { active: false, label: '已完结' }
}

/** 类型标签：最多 3 个，去掉「动画」与过长文本，去重 */
export function pickGenres(genres?: string[] | null, max = 3) {
  const out: string[] = []
  for (const raw of genres || []) {
    const g = String(raw || '').trim()
    if (!g || g.length > 6) continue
    const low = g.toLowerCase()
    if (low === '动画' || low === '动漫' || low === 'animation' || low === 'anime' || low === 'アニメ') continue
    if (!out.includes(g)) out.push(g)
    if (out.length >= max) break
  }
  return out
}