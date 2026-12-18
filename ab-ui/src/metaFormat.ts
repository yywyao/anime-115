import { seasonOf, yearOf } from './components/BgmCard'

export const WEEKDAYS = ['', '周一', '周二', '周三', '周四', '周五', '周六', '周日']

/** 统一的时间格式（Hero 与详情页共用）：2026 秋番 */
export function seasonLabel(date?: string | null) {
  const y = yearOf(date)
  const s = seasonOf(date)
  if (!y) return ''
  return s ? `${y} ${s}番` : y
}

function localDateString() {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

const PREMIERE_KEYS = new Set(['放送开始', '放送日期', '首播', '上映日', '上映日期'])

function normalizePremiereDate(raw: string) {
  const m = raw.match(/(\d{4})\s*(?:年|[./-])\s*(\d{1,2})(?:\s*(?:月|[./-])\s*(\d{1,2}))?/)
  if (!m) return ''
  const year = m[1]
  const month = Number(m[2])
  const day = Number(m[3] || 1)
  if (month < 1 || month > 12 || day < 1 || day > 31) return ''
  return `${year}-${String(month).padStart(2, '0')}-${String(day).padStart(2, '0')}`
}

/** 元数据缺少 subject.date 时，从 Bangumi infobox 的放送开始推导（如「2027年10月」→ 2027-10-01） */
export function subjectPremiereDate(subject?: any): string {
  const direct = typeof subject?.date === 'string' ? subject.date.trim() : ''
  if (direct) return direct
  const infobox = Array.isArray(subject?.infobox) ? subject.infobox : []
  for (const item of infobox) {
    if (!item || typeof item !== 'object') continue
    const key = String(item.key || '').trim()
    if (!PREMIERE_KEYS.has(key)) continue
    const value = typeof item.value === 'string' ? item.value.trim() : ''
    const normalized = normalizePremiereDate(value)
    if (normalized) return normalized
  }
  return ''
}

/** 统一的放送状态文案与固定位置：放送中带星期；未开播带开播季；其余视为已完结 */
export function airingInfo(weekday?: number | null, date?: string | null, eps?: number | null) {
  if (weekday) {
    const wd = WEEKDAYS[weekday] || ''
    return { active: true, upcoming: false, label: wd ? `${wd} 放送中` : '放送中' }
  }
  const premiere = String(date || '').trim().slice(0, 10)
  if (premiere) {
    if (premiere > localDateString()) return { active: false, upcoming: true, label: '未开播' }
    return { active: false, upcoming: false, label: '已完结' }
  }
  if (eps === 0 || eps == null) return { active: false, upcoming: true, label: '未开播' }
  return { active: false, upcoming: false, label: '已完结' }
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