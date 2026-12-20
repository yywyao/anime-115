import { request, APP } from './http'
import type {
  JobsResponse,
  RefillJob,
  RefillRequest,
  TasksResponse,
} from '../types'

export async function waitForJob(job: RefillJob, signal?: AbortSignal): Promise<RefillJob> {
  let current = job
  while (!signal?.aborted && current.state !== 'done' && current.state !== 'failed' && current.state !== 'canceled') {
    await new Promise(resolve => window.setTimeout(resolve, 650))
    if (signal?.aborted) break
    current = await tasksApi.refillJob(current.id, signal)
  }
  return current
}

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

  listJobs(params: { state?: string; kind?: string; limit?: number; offset?: number } = {}): Promise<JobsResponse> {
    const q = new URLSearchParams()
    if (params.state) q.set('state', params.state)
    if (params.kind) q.set('kind', params.kind)
    if (params.limit != null) q.set('limit', String(params.limit))
    if (params.offset != null) q.set('offset', String(params.offset))
    return request(`${APP}/jobs?${q.toString()}`)
  },

  cancelJob(id: string): Promise<RefillJob> {
    return request(`${APP}/jobs/${encodeURIComponent(id)}/cancel`, { method: 'POST', body: '{}' })
  },

  retryJob(id: string): Promise<RefillJob> {
    return request(`${APP}/jobs/${encodeURIComponent(id)}/retry`, { method: 'POST', body: '{}' })
  },

  transfer(payload: {
    rss_url?: string
    torrent_url?: string
    title: string
    season?: number | null
    limit?: number
    source_title?: string
  }): Promise<RefillJob> {
    return request(`${APP}/transfer/async`, {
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
    subtitle_tags?: string[]
    subtitle_effect?: string
    bgm?: number
  }): Promise<RefillJob> {
    return request(`${APP}/subscribe/async`, {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },
}
