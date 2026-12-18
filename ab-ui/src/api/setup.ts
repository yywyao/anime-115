import { request, API, APP } from './http'
import type {
  SetupStatus,
} from '../types'

export const setupApi = {
  /** 首次安装初始化（无账号时的公开接口）：查询是否需要初始化 */
  async setupPublicStatus(): Promise<SetupStatus> {
    try {
      const resp = await fetch('/api/v1/auth/setup/status', { credentials: 'same-origin' })
      if (!resp.ok) return { need_setup: false }
      return (await resp.json()) as SetupStatus
    } catch {
      return { need_setup: false }
    }
  },

  async setupPublicComplete(username: string, password: string): Promise<{ ok: boolean }> {
    const resp = await fetch('/api/v1/auth/setup/complete', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password }),
    })
    const text = await resp.text()
    let data: any = null
    try {
      data = text ? JSON.parse(text) : null
    } catch {
      data = text
    }
    if (!resp.ok) throw new Error(data?.detail || `HTTP ${resp.status}`)
    return data
  },
}
