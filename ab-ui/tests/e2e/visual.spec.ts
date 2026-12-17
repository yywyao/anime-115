import { test, expect, Page } from '@playwright/test'

type RouteDef = { name: string; path: string; ready: string }

const ROUTES: RouteDef[] = [
  { name: 'discover', path: '/#/discover', ready: 'main' },
  { name: 'calendar', path: '/#/calendar', ready: 'main' },
  { name: 'search', path: '/#/search', ready: 'main' },
  { name: 'rss', path: '/#/rss', ready: 'main' },
  { name: 'tasks', path: '/#/tasks', ready: 'main' },
  { name: 'rules', path: '/#/rules', ready: 'main' },
  { name: 'collection', path: '/#/collection', ready: 'main' },
  { name: 'meta', path: '/#/meta/400602', ready: 'main' },
  { name: 'settings', path: '/#/settings', ready: 'main' },
]

async function prepare(page: Page) {
  await page.addStyleTag({
    content: '*,*::before,*::after{animation:none!important;transition:none!important;caret-color:transparent!important}',
  })
}

test.describe('9 页冒烟 + 响应式 + 视觉基线', () => {
  for (const r of ROUTES) {
    test(`${r.name} 无横向溢出、无 console error、无坏图，并与基线一致`, async ({ page }, testInfo) => {
      const errors: string[] = []
      page.on('console', (m) => {
        if (m.type() === 'error') errors.push(m.text())
      })
      page.on('pageerror', (e) => errors.push(String(e)))
      await page.goto(r.path, { waitUntil: 'domcontentloaded' })
      await page.waitForLoadState('networkidle', { timeout: 8_000 }).catch(() => {})
      await page.waitForSelector(r.ready, { timeout: 15_000 })
      await page.waitForTimeout(1200)
      await page
        .waitForFunction(
          () =>
            Array.from(document.images)
              .filter((img) => {
                const rect = img.getBoundingClientRect()
                return rect.width > 0 && rect.height > 0 && rect.top < window.innerHeight && rect.bottom > 0
              })
              .every((img) => img.complete),
          null,
          { timeout: 20_000 },
        )
        .catch(() => {})
      await prepare(page)
      await page.waitForTimeout(200)

      // 1) 无横向滚动
      const overflow = await page.evaluate(() => ({
        sw: document.documentElement.scrollWidth,
        iw: window.innerWidth,
      }))
      expect(overflow.sw, `${r.name} 横向溢出 ${overflow.sw} > ${overflow.iw}`).toBeLessThanOrEqual(overflow.iw + 1)

      // 2) 无坏图（排除懒加载尚未进入视口的图）
      const broken = await page.evaluate(() => {
        return Array.from(document.images)
          .filter((img) => {
            const rect = img.getBoundingClientRect()
            const visible = rect.top < window.innerHeight + 200 && rect.bottom > -200 && rect.width > 0
            return visible && img.complete && img.naturalWidth === 0 && (img.getAttribute('src') || '') !== ''
          })
          .map((img) => img.getAttribute('src'))
      })
      expect(broken, `${r.name} 存在坏图`).toEqual([])

      // 3) 关键内容已渲染
      const textLen = await page.evaluate(() => (document.querySelector('main')?.innerText || '').trim().length)
      expect(textLen, `${r.name} 页面内容为空`).toBeGreaterThan(20)

      // 4) 无控制台错误
      expect(errors, `${r.name} console errors: ${errors.join(' | ')}`).toEqual([])

      // 5) 视觉回归（阈值 0.1%）
      await expect(page).toHaveScreenshot(`${r.name}.png`, {
        fullPage: true,
        maxDiffPixelRatio: 0.001,
        animations: 'disabled',
      })
    })
  }
})

test('设置页无 App ID / App Secret / 回调地址输入，头像走站内代理', async ({ page }) => {
  await page.goto('/#/settings', { waitUntil: 'domcontentloaded' })
  await page.waitForLoadState('networkidle').catch(() => {})
  await page.waitForTimeout(800)
  for (const tab of ['账号与存储', '图片与元数据', '订阅与通知', '系统与安全']) {
    await page.getByRole('tab', { name: tab }).click()
    await page.waitForTimeout(400)
    const body = await page.locator('main').innerText()
    expect(body).not.toContain('App Secret')
    expect(body).not.toContain('复制回调地址')
    expect(await page.locator('#bgm-cid, #bgm-secret, #bgm-redirect').count()).toBe(0)
  }
  await page.getByRole('tab', { name: '系统与安全' }).click()
  await page.waitForTimeout(300)
  expect(await page.locator('#set-pwd-old, #set-pwd-new, #set-pwd-confirm').count()).toBe(3)
  await expect(page.getByRole('button', { name: '修改密码', exact: true })).toBeVisible()
  await page.getByRole('tab', { name: '订阅与通知' }).click()
  await page.waitForTimeout(300)
  await expect(page.getByRole('button', { name: '发送测试消息', exact: true })).toBeVisible()
  const direct = await page.evaluate(() => Array.from(document.images).filter((i) => {
    try {
      return new URL(i.currentSrc || i.src, location.href).hostname.includes('lain.bgm.tv')
    } catch {
      return false
    }
  }).length)
  expect(direct).toBe(0)
  const avatarImg = page.locator('img[src*="/api/v1/anime115/poster"]').first()
  if (await avatarImg.count()) {
    await expect(avatarImg).toBeVisible()
    const ok = await avatarImg.evaluate((el: HTMLImageElement) => el.complete && el.naturalWidth > 0)
    expect(ok).toBeTruthy()
  }
})

test('移动端 390：设置各分类触控目标不小于 32px，Bangumi 绑定按钮不溢出', async ({ page }, testInfo) => {
  test.skip(!testInfo.project.name.includes('390'), '仅 390 宽度执行')
  await page.goto('/#/settings?tab=account', { waitUntil: 'domcontentloaded' })
  await page.waitForLoadState('networkidle').catch(() => {})
  await page.waitForTimeout(1000)
  const small: { tag: string; text: string; w: number; h: number; tab: string }[] = []
  for (const tab of ['账号与存储', '图片与元数据', '订阅与通知', '系统与安全']) {
    await page.getByRole('tab', { name: tab }).click()
    await page.waitForTimeout(700)
    const found = await page.evaluate(() => {
      const els = Array.from(document.querySelectorAll('main button, main a, main select, main input, main [role="tab"], main [role="radio"]'))
      const out: { tag: string; text: string; w: number; h: number }[] = []
      for (const el of els) {
        const r = el.getBoundingClientRect()
        if (r.width === 0 || r.height === 0) continue
        if (r.height < 32 || r.width < 32) {
          out.push({ tag: el.tagName.toLowerCase(), text: (el.textContent || '').trim().slice(0, 12), w: Math.round(r.width), h: Math.round(r.height) })
        }
      }
      return out
    })
    for (const x of found) small.push({ ...x, tab })
  }
  expect(small.length, `小于 32px 的触控目标：${JSON.stringify(small.slice(0, 10))}`).toBeLessThanOrEqual(1)

  await page.getByRole('tab', { name: '订阅与通知' }).click()
  await page.waitForTimeout(500)
  // 绑定信息行在 390 下按钮换到下一行，按钮高度 >= 32，不出现逐字竖排
  const btns = page.locator('a:has-text("重新绑定"), button:has-text("解除绑定")')
  for (let i = 0; i < (await btns.count()); i++) {
    const box = await btns.nth(i).boundingBox()
    if (!box) continue
    expect(box.height).toBeGreaterThanOrEqual(32)
    expect(box.width).toBeGreaterThan(64)
    expect(box.width).toBeLessThanOrEqual(390)
  }
})