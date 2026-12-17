import { test, expect } from '@playwright/test'

test.describe('界面改进回归', () => {
  test('设置页 TMDB 图片语言选择保存并恢复默认', async ({ page }) => {
    await page.goto('/#/settings?tab=images', { waitUntil: 'domcontentloaded' })
    await page.waitForLoadState('networkidle').catch(() => {})
    await expect(page.locator('#set-tmdb-poster-lang')).toBeVisible()
    await expect(page.locator('#set-tmdb-backdrop-lang')).toBeVisible()
    await page.selectOption('#set-tmdb-poster-lang', 'zh')
    await page.selectOption('#set-tmdb-backdrop-lang', 'en')
    await page.getByRole('button', { name: '保存图片语言' }).click()
    await expect(page.getByText('图片语言偏好已保存，立即生效')).toBeVisible({ timeout: 15000 })
    await page.selectOption('#set-tmdb-poster-lang', 'none')
    await page.selectOption('#set-tmdb-backdrop-lang', 'none')
    await page.getByRole('button', { name: '保存图片语言' }).click()
    await expect(page.getByText('图片语言偏好已保存，立即生效')).toBeVisible({ timeout: 15000 })
  })

  test('桌面详情页横图固定置顶且滚动后仍可见', async ({ page }) => {
    test.skip(test.info().project.name !== 'desktop-1440', '仅桌面端')
    await page.goto('/#/meta/400602', { waitUntil: 'domcontentloaded' })
    await page.waitForLoadState('networkidle').catch(() => {})
    const layer = page.locator('div.pointer-events-none.fixed').first()
    await expect(layer).toBeVisible({ timeout: 20000 })
    const before = await layer.boundingBox()
    await page.evaluate(() => window.scrollTo(0, 900))
    await page.waitForTimeout(300)
    const after = await layer.boundingBox()
    expect(before && after).toBeTruthy()
    expect(Math.abs((after?.y || 0) - (before?.y || 0))).toBeLessThan(4)
    expect(after?.y || 0).toBeLessThan(2)
  })

  test('RSS 管理快速切回不重复请求订阅列表', async ({ page }) => {
    test.skip(test.info().project.name !== 'desktop-1440', '仅桌面端')
    let calls = 0
    page.on('request', (r) => {
      if (/\/api\/v1\/anime115\/subscriptions(\?|$)/.test(r.url())) calls += 1
    })
    await page.goto('/#/rss', { waitUntil: 'domcontentloaded' })
    await page.waitForLoadState('networkidle').catch(() => {})
    await expect(page.getByRole('heading', { name: 'RSS 管理' })).toBeVisible()
    await page.waitForTimeout(500)
    expect(calls).toBe(1)
    await page.goto('/#/discover', { waitUntil: 'domcontentloaded' })
    await page.waitForTimeout(400)
    await page.goto('/#/rss', { waitUntil: 'domcontentloaded' })
    await page.waitForTimeout(900)
    expect(calls).toBe(1)
  })
})