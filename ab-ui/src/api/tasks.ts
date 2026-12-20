import { request, APP } from './http'
import type {
  RefillJob,
  RefillPreview,
  RefillRequest,
  SubscribeResponse,
  TasksResponse,
  TransferResponse,
} from '../types'

export const tasksApi = {
  previewRefill(payload: RefillRequest, signal?: AbortSignal): Promise<RefillJob> {
    return request(`${APP}/refill/preview`, {
      method: 'POST', body: JSON.stringify(payload), signal,
    })
  },

  submitRefill(payload: RefillRequest & { token: string; ids: string[] }): Promise<RefillJob> {
    return request(`${APP}/refill/submit`, {
      method: 'POST', body: JSON.stringify(payload),
    })
  },

  refillJob(id: string, signal?: AbortSignal): Promise<RefillJob> {
    return request(`${APP}/refill/jobs/${encodeURIComponent(id)}`, { signal })
  },

  transfer(payload: {
    rss_url?: string
    torrent_url?: string
    title: string
    season?: number | null
    limit?: number
    source_title?: string
  }): Promise<TransferResponse> {
    return request(`${APP}/transfer`, {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },

  reorganize(tid?: string, force = false) {
    const q = new URLSearchParams()
    if (tid) q.set('tid', tid)
    if (force) q.set('force', 'true')
    return request(`${APP}/reorganize?${q.toString()}`, { method: 'POST' })
  },

  dropTask(tid: string) {
    return request(`${APP}/queue/drop?tid=${encodeURIComponent(tid)}`, {
      method: 'POST',
    })
  },

  /** 转存任务聚合（任务行 + 按番分组 + 计数） */
  tasks(): Promise<TasksResponse> {
    return request(`${APP}/tasks`)
  },

  /** 失败任务重试：改名失败→重跑改名；失败/取消→用原链接重新提交这一集 */
  retryTask(tid: string): Promise<{ ok: boolean; action?: string; tid?: string; message?: string }> {
    return request(`${APP}/tasks/retry`, {
      method: 'POST',
      body: JSON.stringify({ tid }),
    })
  },

  /** 内部运行状态：请求指标、缓存、队列与资源占用 */
  observability(): Promise<any> {
    return request(`${APP}/observability`)
  },

  // ---------------- 订阅（订阅即转存 115） ----------------
  /** 订阅：登记订阅并立即把最新 N 集转存到 115 */
  subscribe115(payload: {
    rss_url: string
    title: string
    season?: number | null
    limit?: number
    poster?: string
    group?: string
    resolution?: string
    bgm?: number
  }): Promise<SubscribeResponse> {
    return request(`${APP}/subscribe`, {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },
}
