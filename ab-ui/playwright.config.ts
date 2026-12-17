import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig } from '@playwright/test'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const BASE = process.env.ANIME115_BASE_URL || 'http://127.0.0.1:7897'
// 登录态写到系统临时目录，避免测试 Cookie 落进源码/发布包
const AUTH_STATE = process.env.ANIME115_AUTH_STATE || path.join(os.tmpdir(), 'anime115-e2e-auth.json')

export default defineConfig({
  testDir: './tests/e2e',
  timeout: 90_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  // 公网链路偶发 ECONNRESET/超时，多几次重试兜底网络抖动，不放宽断言与视觉阈值
  retries: 4,
  reporter: [['list']],
  globalSetup: './tests/e2e/global-setup.ts',
  snapshotPathTemplate: '{snapshotDir}/{projectName}/{arg}{ext}',
  use: {
    baseURL: BASE,
    ignoreHTTPSErrors: true,
    storageState: AUTH_STATE,
    viewport: { width: 1440, height: 900 },
    // 关闭动画与轮播自动播放，保证视觉截图可复现（同时覆盖减少动态效果偏好）
    reducedMotion: 'reduce',
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
  },
  projects: [
    { name: 'desktop-1440', use: { viewport: { width: 1440, height: 900 } } },
    { name: 'mobile-390', use: { viewport: { width: 390, height: 844 } } },
  ],
})