import { test, expect } from '@playwright/test'

const STATUS_LABELS = ['想看', '在看', '看过', '搁置', '抛弃']

test('桌面卡片悬浮层底部展示五状态收藏切换且不溢出', async ({ page }, testInfo) => {
  test.skip(!testInfo.project.name.includes('1440'), '仅桌面端检查悬浮层')
  await page.goto('/#/discover', { waitUntil: 'domcontentloaded' })
  await page.waitForLoadState('networkidle').catch(() => {})
  await page.waitForSelector('main')

  const card = page.locator('main section div[class*="group/card"]').first()
  await expect(card).toBeVisible()
  await card.hover()

  const popup = card.locator('div.shadow-popup')
  await expect(popup).toBeVisible()
  const group = card.getByRole('group', { name: 'Bangumi 收藏状态' })
  await expect(group).toBeVisible()
  await expect(group.getByRole('button')).toHaveCount(5)
  for (const label of STATUS_LABELS) {
    await expect(group.getByRole('button', { name: label, exact: true })).toBeVisible()
  }
  expect(await group.locator('button[aria-pressed="true"]').count()).toBeLessThanOrEqual(1)

  // 鼠标移到收藏按钮上弹层保持打开
  await group.getByRole('button', { name: '搁置', exact: true }).hover()
  await expect(group).toBeVisible()

  // 收藏条完整落在弹层边界内且没有横向溢出
  const popupBox = await popup.boundingBox()
  const groupBox = await group.boundingBox()
  expect(popupBox).not.toBeNull()
  expect(groupBox).not.toBeNull()
  expect(groupBox!.x).toBeGreaterThanOrEqual(popupBox!.x - 1)
  expect(groupBox!.y).toBeGreaterThanOrEqual(popupBox!.y - 1)
  expect(groupBox!.x + groupBox!.width).toBeLessThanOrEqual(popupBox!.x + popupBox!.width + 1)
  expect(groupBox!.y + groupBox!.height).toBeLessThanOrEqual(popupBox!.y + popupBox!.height + 1)
  const metrics = await group.evaluate((el) => ({ sw: el.scrollWidth, cw: el.clientWidth }))
  expect(metrics.sw).toBeLessThanOrEqual(metrics.cw + 1)

  // 点击弹层非操作区仍进入详情
  await page.mouse.click(popupBox!.x + popupBox!.width / 2, popupBox!.y + 40)
  await expect(page).toHaveURL(/#\/meta\/\d+/)
})

test('移动端不渲染桌面悬浮收藏条，点击卡片仍进详情', async ({ page }, testInfo) => {
  test.skip(!testInfo.project.name.includes('390'), '仅移动端检查')
  await page.goto('/#/discover', { waitUntil: 'domcontentloaded' })
  await page.waitForLoadState('networkidle').catch(() => {})
  await page.waitForSelector('main')

  await expect(page.locator('main [aria-label="Bangumi 收藏状态"]')).toHaveCount(0)
  const card = page.locator('main section div[class*="group/card"] [role="button"]').first()
  await expect(card).toBeVisible()
  await card.click()
  await expect(page).toHaveURL(/#\/meta\/\d+/)
})