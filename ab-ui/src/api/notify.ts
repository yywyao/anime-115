import { request, API, APP } from './http'
import type {
  NotifyStatus,
  NotifyTestResult,
} from '../types'

export const notifyApi = {
  /** Telegram 通知状态（不含 token） */
  notifyStatus(): Promise<NotifyStatus> {
    return request(`${APP}/notify`)
  },

  /** 通知 dry-run：只返回预览，不实机发送 */
  notifyTest(): Promise<NotifyTestResult> {
    return request(`${APP}/notify/test`, { method: 'POST', body: '{}' })
  },

  /** 通知真实测试发送：向当前配置的 Telegram 发一条测试消息 */
  notifyTestSend(): Promise<NotifyTestResult> {
    return request(`${APP}/notify/test-send`, { method: 'POST', body: '{}' })
  },

  saveNotifyConfig(payload: {
    enabled: boolean; token?: string; chat_id?: string; clear?: boolean;
    events?: string[]; quiet_start?: string; quiet_end?: string
  }): Promise<NotifyStatus> {
    return request(`${APP}/notify/config`, { method: 'POST', body: JSON.stringify(payload) })
  },
}
