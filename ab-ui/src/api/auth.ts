import { request, API, APP } from './http'

export const authApi = {
  async login(username: string, password: string) {
    const body = new URLSearchParams({ username, password })
    return request(`${API}/auth/login`, {
      method: 'POST',
      body,
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    })
  },

  /** 退出登录：作废服务端会话并清 Cookie */
  async logout() {
    return request(`${API}/auth/logout`, { method: 'POST', body: '{}' })
  },

  /** 公开会话探测：未登录返回 authenticated=false（HTTP 200） */
  authSession(): Promise<{ authenticated: boolean; user: string }> {
    return request(`${API}/auth/session`)
  },

  /** 凭原密码修改登录密码；成功后吊销其他设备会话，当前设备保持登录 */
  async changePassword(oldPassword: string, newPassword: string): Promise<{ ok: boolean; sessions_revoked: number }> {
    return request(`${API}/auth/password`, {
      method: 'POST',
      body: JSON.stringify({ old_password: oldPassword, new_password: newPassword }),
    })
  },
}
