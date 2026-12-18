import { request, API, APP } from './http'
import type {
  UpdateStatus,
} from '../types'

export const updateApi = {
  systemUpdate(): Promise<UpdateStatus> {
    return request(`${APP}/system/update`)
  },

  checkUpdate(): Promise<UpdateStatus> {
    return request(`${APP}/system/update/check`, { method: 'POST', body: '{}' })
  },

  saveUpdatePrefs(auto_update: boolean): Promise<UpdateStatus> {
    return request(`${APP}/system/update/prefs`, {
      method: 'POST',
      body: JSON.stringify({ auto_update }),
    })
  },

  applyUpdate(target_version?: string): Promise<UpdateStatus> {
    return request(`${APP}/system/update/apply`, {
      method: 'POST',
      body: JSON.stringify({ target_version: target_version || null }),
    })
  },

  rollbackUpdate(): Promise<UpdateStatus> {
    return request(`${APP}/system/update/rollback`, { method: 'POST', body: '{}' })
  },
}
