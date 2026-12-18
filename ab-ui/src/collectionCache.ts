import { api } from './api'
import type { BangumiCollectionsResponse, CollectionItem } from './types'

/** 收藏列表页内存缓存：详情页返回时立即恢复列表，避免重新请求与骨架闪烁 */
const TTL = 5 * 60 * 1000

let cached: { at: number; data: BangumiCollectionsResponse } | null = null

export function peekCollections(ignoreTtl = false): BangumiCollectionsResponse | null {
  if (!cached) return null
  if (!ignoreTtl && Date.now() - cached.at > TTL) return null
  return cached.data
}

export async function fetchCollections(force = false): Promise<BangumiCollectionsResponse> {
  if (!force) {
    const hit = peekCollections()
    if (hit) return hit
  }
  const data = await api.bangumiCollections()
  cached = { at: Date.now(), data }
  return data
}

export function invalidateCollectionsCache() {
  cached = null
}

function recalcCounts(items: CollectionItem[]) {
  const counts: Record<string, number> = { '1': 0, '2': 0, '3': 0, '4': 0, '5': 0 }
  for (const it of items) {
    const key = String(it.type)
    if (key in counts) counts[key] += 1
  }
  return counts
}

/** 收藏状态在详情页/列表页修改后，同步修正内存缓存，返回列表页不必重新抓取 */
export function patchCollectionsCache(bgm: number, item: CollectionItem | null) {
  if (!cached) return
  const current = cached.data
  const items = [...(current.items || [])]
  const idx = items.findIndex((it) => it.bgm === bgm)
  if (!item || !item.type) {
    if (idx >= 0) items.splice(idx, 1)
  } else if (idx >= 0) {
    items[idx] = { ...items[idx], ...item }
  } else {
    items.unshift(item)
  }
  items.sort((a, b) =>
    String(b.changed_at || b.updated_at || '').localeCompare(String(a.changed_at || a.updated_at || '')),
  )
  cached = {
    at: cached.at,
    data: { ...current, items, counts: recalcCounts(items) },
  }
}