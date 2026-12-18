import { request, API, APP } from './http'
import type {
  BangumiAccount,
  BangumiAction,
  BangumiAutoMode,
  BangumiCollectionsResponse,
  BangumiPublicStatus,
  BangumiSetResult,
  CollectionStatusMapResponse,
  CollectionItem,
} from '../types'

export const bangumiApi = {
  // ---------------- Bangumi 集成 ----------------
  bangumiAccount(): Promise<BangumiAccount> {
    return request(`${APP}/bangumi/account`)
  },

  bangumiUnbind(): Promise<{ ok: boolean; account: BangumiAccount }> {
    return request(`${APP}/bangumi/unbind`, { method: 'POST', body: '{}' })
  },

  bangumiSaveSettings(payload: {
    auto_mode?: BangumiAutoMode
    auto_since?: string | null
    baseline_apply?: boolean
    actions?: Partial<Record<'wish' | 'doing' | 'done' | 'on_hold' | 'dropped', BangumiAction>>
  }): Promise<{ ok: boolean; account: BangumiAccount }> {
    return request(`${APP}/bangumi/settings`, { method: 'POST', body: JSON.stringify(payload) })
  },

  bangumiCollections(type?: number): Promise<BangumiCollectionsResponse> {
    return request(`${APP}/bangumi/collections${type ? `?type=${type}` : ''}`)
  },

  bangumiCollection(bgm: number): Promise<{ item: CollectionItem | null; bound: boolean }> {
    return request(`${APP}/bangumi/collections/${bgm}`)
  },

  /** 首页卡片共用：一次获取全部收藏状态，避免每张卡片各发一次请求 */
  bangumiCollectionStatusMap(): Promise<CollectionStatusMapResponse> {
    return request(`${APP}/bangumi/collections/status-map`)
  },

  bangumiSetCollection(payload: { bgm: number; type?: number; rate?: number }): Promise<BangumiSetResult> {
    return request(`${APP}/bangumi/collections`, { method: 'POST', body: JSON.stringify(payload) })
  },

  bangumiSync(): Promise<{
    ok: boolean
    pulled?: number
    changed?: number
    rate_changed?: number
    pushed_now?: number
    message?: string
    account?: BangumiAccount
  }> {
    return request(`${APP}/bangumi/sync`, { method: 'POST', body: '{}' })
  },

  /** 登录页用：Bangumi 登录是否可用（公开接口） */
  async bangumiPublicStatus(): Promise<BangumiPublicStatus> {
    try {
      const resp = await fetch('/api/v1/auth/bangumi/status', { credentials: 'same-origin' })
      if (!resp.ok) return { configured: false, bound: false, login_enabled: false }
      return (await resp.json()) as BangumiPublicStatus
    } catch {
      return { configured: false, bound: false, login_enabled: false }
    }
  },
}
