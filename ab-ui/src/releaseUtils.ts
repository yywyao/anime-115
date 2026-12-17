/** 字幕 token 中文映射 + 标题里的片源/封装/编码解析 */
import type { ReleaseItem } from './types'

function tokensOf(raw?: string | null): string[] {
  return String(raw || '')
    .split(/[,\/|]/)
    .map((s) => s.trim())
    .filter(Boolean)
}

/** 字幕标签中文：CHS→简中，CHT→繁中，两者都有→简繁，JP→日文，EN→英文 */
export function subtitleLabel(raw?: string | null): string {
  const toks = tokensOf(raw)
  if (!toks.length) return ''
  let sc = false
  let tc = false
  let jp = false
  let en = false
  const other: string[] = []
  for (const tok of toks) {
    const u = tok.toUpperCase()
    let hit = false
    if (/(CHS|\bGB\b|\bSC\b|简)/i.test(u)) {
      sc = true
      hit = true
    }
    if (/(CHT|BIG5|\bTC\b|繁)/i.test(u)) {
      tc = true
      hit = true
    }
    if (/(\bJP\b|JPN|日)/i.test(u)) {
      jp = true
      hit = true
    }
    if (/(\bEN\b|\bENG\b|英)/i.test(u)) {
      en = true
      hit = true
    }
    if (!hit) other.push(tok)
  }
  const parts: string[] = []
  if (sc && tc) parts.push('简繁')
  else if (sc) parts.push('简中')
  else if (tc) parts.push('繁中')
  if (jp) parts.push('日文')
  if (en) parts.push('英文')
  for (const o of other) {
    if (!parts.includes(o)) parts.push(o)
  }
  return parts.join(' / ')
}

/** 原始 token 列表（用于筛选匹配，忽略大小写） */
export function subtitleTokens(raw?: string | null): string[] {
  return tokensOf(raw).map((t) => t.toUpperCase())
}

export interface ParsedReleaseInfo {
  source: string
  format: string
  codec: string
}

/** 从种子标题里抽取区分同组同集不同版本的有效信息 */
export function parseReleaseInfo(title?: string | null): ParsedReleaseInfo {
  const t = String(title || '')
  let source = ''
  const sm = t.match(/(WEB[\s-]?DL|WEBRip|WEB-Rip|WEB|BDRip|BD[\s-]?Rip|BluRay|BD|HDTV|DVDRip|TVRip)/i)
  if (sm) {
    const k = sm[1].toUpperCase().replace(/\s+/g, '')
    if (k.startsWith('WEB')) source = k === 'WEB' ? 'WEB' : k === 'WEBRIP' || k === 'WEB-RIP' ? 'WEBRip' : 'WEB-DL'
    else if (k.startsWith('BD') || k === 'BLURAY') source = k.startsWith('BD') && k.endsWith('RIP') ? 'BDRip' : 'BD'
    else source = k
  }
  let format = ''
  const fm = t.match(/\b(MP4|MKV|AVI|TS|MOV|M4V)\b/i)
  if (fm) format = fm[1].toUpperCase()
  let codec = ''
  const cm = t.match(/(\bAV1\b|\bx265\b|\bHEVC\b|\bH\.?265\b|\bx264\b|\bAVC\b|\bH\.?264\b|\bVP9\b)/i)
  if (cm) {
    const k = cm[1].toUpperCase().replace(/\./g, '')
    if (k === 'AV1' || k === 'VP9') codec = k
    else if (k.includes('265') || k === 'HEVC') codec = 'HEVC'
    else codec = 'AVC'
  }
  return { source, format, codec }
}

export interface ReleaseSpan {
  start: number | null
  end: number | null
  isBatch: boolean
  label: string
  episodes: number[]
}

const BATCH_WORD_RE =
  /合集|全集|全\s*\d*\s*[话話]|(?<![A-Za-z])batch(?![A-Za-z])|(?<![A-Za-z])complete(?![A-Za-z])|(?<![A-Za-z])fin(?![A-Za-z])/i

/** 统一解析单集 / 合集区间：后端字段优先，旧缓存标题兜底；合集展开为覆盖的集号 */
export function releaseSpan(
  it: Pick<ReleaseItem, 'episode' | 'episode_end' | 'is_batch' | 'title'>,
): ReleaseSpan {
  const title = String(it.title || '')
  const keyword = BATCH_WORD_RE.test(title)
  let start = typeof it.episode === 'number' && it.episode > 0 ? it.episode : null
  let end = typeof it.episode_end === 'number' && it.episode_end > 0 ? it.episode_end : null

  // 合集可能从 13/25 等大集号开始，只用标题里的显式区间，不臆造 1–N
  if (start === null || end === null) {
    const mRange = title.match(
      /(?:S\d{1,2}[\s._-]*E(?:P)?|第\s*|[\[【]|\s)(\d{1,4})\s*[-~–—]\s*(?:E)?(\d{1,4})(?!\d)/i,
    )
    if (mRange) {
      const a = Number(mRange[1])
      const b = Number(mRange[2])
      if (a >= 1 && b > a && b <= 5000) {
        if (start === null) start = a
        if (end === null) end = b
      }
    }
  }
  if (keyword && start === null) {
    const mr = title.match(/(?<!\d)(\d{1,4})\s*[-~–—]\s*(\d{1,4})(?!\d)/)
    if (mr) {
      const a = Number(mr[1])
      const b = Number(mr[2])
      if (a >= 1 && b > a && b <= 5000) {
        start = a
        end = b
      }
    }
  }

  if (end !== null && start !== null && end <= start) end = null
  const isBatch = Boolean(it.is_batch) || keyword || (start !== null && end !== null && end > start)
  const episodes: number[] = []
  if (start !== null) {
    if (end !== null && end - start <= 500) {
      for (let n = start; n <= end; n += 1) episodes.push(n)
    } else {
      episodes.push(start)
    }
  }
  const label = isBatch
    ? start !== null && end !== null
      ? `合集 ${String(start).padStart(2, '0')}–${String(end).padStart(2, '0')}`
      : '合集'
    : start !== null
      ? `E${String(start).padStart(2, '0')}`
      : ''
  return { start, end, isBatch, label, episodes }
}