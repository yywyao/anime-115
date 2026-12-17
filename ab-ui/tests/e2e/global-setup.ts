import os from 'node:os'
import path from 'node:path'
import { request } from '@playwright/test'

/**
 * 真实登录：使用环境变量 ANIME115_TEST_USER / ANIME115_TEST_PASS，
 * 通过 /api/v1/auth/login 建立会话并把 Cookie 写入系统临时 storageState。
 * 不在仓库中保存任何账号密码或会话 Cookie。
 */
export default async function globalSetup() {
  const baseURL = process.env.ANIME115_BASE_URL || 'http://127.0.0.1:7897'
  const user = process.env.ANIME115_TEST_USER || ''
  const pass = process.env.ANIME115_TEST_PASS || ''
  if (!user || !pass) {
    throw new Error('缺少 ANIME115_TEST_USER / ANIME115_TEST_PASS，无法执行真实登录冒烟测试')
  }
  const statePath = process.env.ANIME115_AUTH_STATE || path.join(os.tmpdir(), 'anime115-e2e-auth.json')

  // 公网链路偶发 ECONNRESET：登录建立会话重试几次，避免整套 E2E 在全局阶段直接失败
  let lastErr: unknown = null
  for (let attempt = 1; attempt <= 4; attempt += 1) {
    const ctx = await request.newContext({ baseURL, ignoreHTTPSErrors: true })
    try {
      const resp = await ctx.post('/api/v1/auth/login', {
        form: { username: user, password: pass },
      })
      if (!resp.ok()) {
        throw new Error(`登录失败：HTTP ${resp.status()} ${await resp.text()}`)
      }
      await ctx.storageState({ path: statePath })
      await ctx.dispose()
      return
    } catch (err) {
      await ctx.dispose().catch(() => {})
      lastErr = err
      if (attempt < 4) await new Promise((resolve) => setTimeout(resolve, attempt * 1500))
    }
  }
  throw lastErr
}