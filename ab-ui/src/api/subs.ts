import { request, API, APP } from './http'
import type {
  GroupRankResponse,
  RefillJob,
  SubscriptionEpisodes,
  SubscriptionResponse,
  SuggestResponse,
} from '../types'

export const subsApi = {
  subscriptions(): Promise<SubscriptionResponse> {
    return request(`${APP}/subscriptions`)
  },

  toggleSubscription(id: string, enabled: boolean) {
    return request(`${APP}/subscriptions/toggle`, {
      method: 'POST',
      body: JSON.stringify({ id, enabled }),
    })
  },

  removeSubscription(id: string) {
    return request(`${APP}/subscriptions/remove`, {
      method: 'POST',
      body: JSON.stringify({ id }),
    })
  },

  /** 单个订阅已转存过的集号 */
  subscriptionEpisodes(id: string): Promise<SubscriptionEpisodes> {
    return request(`${APP}/subscriptions/${encodeURIComponent(id)}/episodes`)
  },

  /** 改订阅参数（集数上限 / 季度 / 启用状态） */
  updateSubscription(payload: {
    id: string
    limit?: number
    season?: number
    enabled?: boolean
    group?: string | null
    resolution?: string | null
    subtitle_tags?: string[]
    subtitle_effect?: string
  }) {
    return request(`${APP}/subscriptions/update`, {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },

  /** 给历史订阅补封面 */
  setSubscriptionPoster(id: string, poster: string) {
    return request(`${APP}/subscriptions/poster`, {
      method: 'POST',
      body: JSON.stringify({ id, poster }),
    })
  },

  /** 立刻检查一次（不传 id 则检查全部启用的订阅），返回后台任务 */
  checkSubscriptions(id?: string): Promise<RefillJob> {
    return request(`${APP}/subscriptions/check/async`, {
      method: 'POST',
      body: JSON.stringify(id ? { id } : {}),
    })
  },

  /** 手动触发续季检查（不传 push 时默认真实执行） */
  checkSeasons(push = true): Promise<{ ok: boolean; created: any[]; pushed: number[] }> {
    return request(`${APP}/subscriptions/seasons/check`, {
      method: 'POST',
      body: JSON.stringify({ push }),
    })
  },

  /** 按全局规则给某部番推荐字幕组 / 分辨率 */
  suggestSub(bgm: number): Promise<SuggestResponse> {
    return request(`${APP}/subscriptions/suggest`, {
      method: 'POST',
      body: JSON.stringify({ bgm }),
    })
  },

  /** 按当前 RSS 聚合的字幕组 / 分辨率 / 字幕统计（采集器聚合） */
  groupRank(limit = 120): Promise<GroupRankResponse> {
    return request(`${APP}/groups/rank?limit=${limit}`)
  },
}
