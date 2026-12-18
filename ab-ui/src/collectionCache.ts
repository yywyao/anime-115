import { api } from './api'
import type { BangumiCollectionsResponse, CollectionItem, CollectionStatusItem } from './types'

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
  patchCollectionStatus(bgm, item)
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

/* ------------------------------------------------------------------ *
 * 卡片收藏状态共享缓存：首页所有卡片共用一份 status-map 快照，
 * 只由挂载时的单次请求刷新（single-flight），各卡片不再逐卡请求。
 * ------------------------------------------------------------------ */
const STATUS_TTL = 60 * 1000

interface StatusSnapshot {
  bound: boolean
  items: Map<number, CollectionStatusItem>
  at: number
}

let statusCache: StatusSnapshot | null = null
let statusInflight: Promise<StatusSnapshot> | null = null
const statusListeners = new Set<() => void>()

function notifyStatus() {
  for (const fn of Array.from(statusListeners)) {
    try {
      fn()
    } catch {
      /* ignore subscriber errors */
    }
  }
}

export function subscribeCollectionStatus(fn: () => void): () => void {
  statusListeners.add(fn)
  return () => {
    statusListeners.delete(fn)
  }
}

/** 读取某个 bgm 的收藏状态快照；即使略过期也可先用于渲染，随后后台刷新。 */
export function peekCollectionStatus(
  bgm: number,
): { bound: boolean; item: CollectionStatusItem | null; stale: boolean } | null {
  if (!statusCache) return null
  return {
    bound: statusCache.bound,
    item: statusCache.items.get(bgm) || null,
    stale: Date.now() - statusCache.at > STATUS_TTL,
  }
}

/** 获取共享收藏状态映射；并发调用复用同一个请求，TTL 内直接命中。 */
export async function ensureCollectionStatusMap(force = false): Promise<StatusSnapshot> {
  if (!force && statusCache && Date.now() - statusCache.at <= STATUS_TTL) return statusCache
  if (statusInflight) return statusInflight
  const p = api
    .bangumiCollectionStatusMap()
    .then((res) => {
      const items = new Map<number, CollectionStatusItem>()
      for (const [key, val] of Object.entries(res.items || {})) {
        const bgm = Number(key)
        if (!Number.isFinite(bgm) || !val) continue
        items.set(bgm, { type: Number(val.type) || 0, rate: Number(val.rate) || 0 })
      }
      statusCache = { bound: !!res.bound, items, at: Date.now() }
      notifyStatus()
      return statusCache
    })
  statusInflight = p
  p.finally(() => {
    if (statusInflight === p) statusInflight = null
  }).catch(() => {})
  return p
}

/** 收藏状态修改后同步写入共享快照，并通知所有正在显示的卡片。 */
export function patchCollectionStatus(
  bgm: number,
  item: { type?: number; rate?: number } | null,
) {
  if (!statusCache) return
  if (!item || !item.type) {
    statusCache.items.delete(bgm)
  } else {
    statusCache.items.set(bgm, { type: Number(item.type) || 0, rate: Number(item.rate) || 0 })
  }
  statusCache = { ...statusCache, items: new Map(statusCache.items), at: statusCache.at }
  notifyStatus()
}
