import { test, expect } from '@playwright/test'

const WEEKDAYS = ['', '周一', '周二', '周三', '周四', '周五', '周六', '周日']

test('放送日历：7 天分组、默认今天、切换与进入详情', async ({ page }) => {
  await page.goto('/#/calendar', { waitUntil: 'domcontentloaded' })
  await page.waitForLoadState('networkidle').catch(() => {})
  await expect(page.getByRole('heading', { name: '放送日历', exact: true })).toBeVisible()
  await expect(page.getByRole('tab')).toHaveCount(7)

  const payload = await page.evaluate(async () => {
    const r = await fetch('/api/v1/anime115/discover')
    if (!r.ok) throw new Error(`discover HTTP ${r.status}`)
    return r.json()
  })
  expect(payload.week).toHaveLength(7)
  const todayLabel = WEEKDAYS[payload.weekday]
  const todayTab = page.locator(`#calendar-tab-${payload.weekday}`)
  await expect(todayTab).toHaveAttribute('aria-selected', 'true')
  await expect(todayTab).toContainText(todayLabel)

  const todayDay = payload.week.find((d: any) => d.weekday === payload.weekday)
  await expect(page.locator('#calendar-panel h2')).toContainText(`${todayLabel} 放送`)
  await expect(page.locator('#calendar-panel h2')).toContainText(`${todayDay.items.length} 部`)

  const target =
    payload.week.find((d: any) => d.weekday !== payload.weekday && d.items.length > 0) ||
    payload.week.find((d: any) => d.weekday !== payload.weekday)
  expect(target).toBeTruthy()
  await page.locator(`#calendar-tab-${target.weekday}`).click()
  await expect(page.locator(`#calendar-tab-${target.weekday}`)).toHaveAttribute('aria-selected', 'true')
  await expect(page.locator('#calendar-panel h2')).toContainText(`${WEEKDAYS[target.weekday]} 放送`)
  await expect(page.locator('#calendar-panel h2')).toContainText(`${target.items.length} 部`)

  if (target.items.length > 0) {
    await expect(page.locator('#calendar-panel .grid > div')).toHaveCount(target.items.length)
    await page.locator('#calendar-panel .grid > div').first().click()
    await expect(page).toHaveURL(/#\/meta\/\d+/)
  } else {
    await expect(page.getByText('这一天暂时没有在播番剧')).toBeVisible()
  }
})

test('发现页“今日放送”可进入放送日历', async ({ page }) => {
  await page.goto('/#/discover', { waitUntil: 'domcontentloaded' })
  await page.waitForLoadState('networkidle').catch(() => {})
  await page.waitForSelector('main')
  const link = page.locator('main').getByRole('link', { name: '放送日历' })
  test.skip(!(await link.count()), '当前数据下发现页没有今日放送入口')
  await link.first().click()
  await expect(page).toHaveURL(/#\/calendar$/)
  await expect(page.getByRole('heading', { name: '放送日历', exact: true })).toBeVisible()
})

test('移动端“更多”可进入放送日历且页签可横向滚动', async ({ page }, testInfo) => {
  test.skip(!testInfo.project.name.includes('390'), '仅 390 宽度执行')
  await page.goto('/#/discover', { waitUntil: 'domcontentloaded' })
  await page.waitForLoadState('networkidle').catch(() => {})
  await page.getByRole('button', { name: '更多' }).click()
  await page.getByRole('button', { name: /放送日历/ }).click()
  await expect(page).toHaveURL(/#\/calendar$/)
  await expect(page.getByRole('tab')).toHaveCount(7)

  const box = await page.getByRole('tab').first().boundingBox()
  expect(box).not.toBeNull()
  expect(box!.height).toBeGreaterThanOrEqual(44)
  const overflow = await page.evaluate(() => ({
    sw: document.documentElement.scrollWidth,
    iw: window.innerWidth,
  }))
  expect(overflow.sw).toBeLessThanOrEqual(overflow.iw + 1)
})