import { test, expect } from '@playwright/test'

test.describe('搜索与设置页功能回归', () => {
  test('搜索输入防抖自动查询，清空时取消待发请求', async ({ page }) => {
    let calls = 0
    page.on('request', (r) => {
      if (/\/api\/v1\/anime115\/search2\?/.test(r.url())) calls += 1
    })
    await page.goto('/#/search', { waitUntil: 'domcontentloaded' })
    await page.waitForLoadState('networkidle').catch(() => {})
    const input = page.getByLabel('搜索番剧')
    await input.fill('芙莉莲')
    await page.waitForTimeout(900)
    expect(calls).toBeGreaterThanOrEqual(1)
    await expect(page.locator('main').getByText('芙莉莲').first()).toBeVisible({ timeout: 15000 })

    const before = calls
    await input.fill('临时输入')
    await page.waitForTimeout(60)
    await page.getByLabel('清空搜索词').click()
    await page.waitForTimeout(600)
    expect(calls).toBe(before)
  })

  test('设置页显示系统更新与反馈卡片，反馈预览自动脱敏', async ({ page }) => {
    await page.goto('/#/settings?tab=system', { waitUntil: 'domcontentloaded' })
    await page.waitForLoadState('networkidle').catch(() => {})
    await expect(page.getByRole('heading', { name: '系统更新' })).toBeVisible({ timeout: 15000 })
    await expect(page.getByRole('heading', { name: '帮助与反馈' })).toBeVisible()
    await expect(page.getByRole('switch', { name: '自动更新' })).toBeVisible()

    await page.getByRole('button', { name: '反馈问题 / 提建议' }).click()
    await expect(page.getByRole('dialog', { name: '反馈到 GitHub' })).toBeVisible()
    await page.locator('#fb-title').fill('搜索慢测试')
    await page.locator('#fb-desc').fill('password=should_not_leak_123 搜索较慢')
    await page.getByRole('button', { name: '生成脱敏报告' }).click()
    const preview = page.getByTestId('feedback-preview')
    await expect(preview).toBeVisible({ timeout: 15000 })
    const text = await preview.innerText()
    expect(text).toContain('搜索慢测试')
    expect(text).not.toContain('should_not_leak_123')
    expect(text).toContain('***')
    const link = page.getByTestId('feedback-github-link')
    await expect(link).toHaveAttribute('href', /https:\/\/github\.com\/yywyao\/anime-115\/issues\/new\?title=/)
  })
})