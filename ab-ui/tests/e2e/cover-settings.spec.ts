import { test, expect } from '@playwright/test'

test.describe('封面管理与设置分类', () => {
  test('设置页四类分区可切换，封面候选可按名称搜索并预览', async ({ page }) => {
    await page.goto('/#/settings?tab=images', { waitUntil: 'domcontentloaded' })
    await page.waitForLoadState('networkidle').catch(() => {})

    const tabs = page.locator('nav[aria-label="设置分类"] button')
    await expect(tabs).toHaveCount(4)
    await expect(page.getByRole('switch', { name: '收藏页使用 TMDB 封面' })).toBeVisible()
    await expect(page.getByText('封面管理与方案')).toBeVisible({ timeout: 15000 })

    const search = page.getByLabel('按作品名称搜索封面候选')
    await search.fill('芙莉莲')
    await page.waitForFunction(() => document.body.innerText.includes('葬送的芙莉莲'), null, { timeout: 15000 })
    await page.locator('button', { hasText: '葬送的芙莉莲' }).first().click()
    const previews = page.locator('button[title="预览大图"]')
    await expect(previews.first()).toBeVisible({ timeout: 20000 })

    await previews.first().click()
    await expect(page.getByRole('dialog')).toBeVisible({ timeout: 10000 })
    await page.getByRole('button', { name: '关闭' }).click()
  })
})