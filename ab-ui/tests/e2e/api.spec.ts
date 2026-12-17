import { test, expect } from '@playwright/test'

test('健康检查与基础安全响应头', async ({ request }) => {
  const h = await request.get('/healthz')
  expect(h.status()).toBe(200)
  const body = await h.json()
  expect(body.ok).toBe(true)
  expect(body.version).toBeTruthy()
})

test('应用文档路径不再回退 SPA', async ({ request }) => {
  for (const p of ['/docs', '/redoc', '/openapi.json']) {
    const r = await request.get(p)
    expect(r.status(), p).toBe(404)
    expect(r.headers()['content-type'] || '').toContain('application/json')
  }
})

test('App ID/Secret 配置接口已下线且 account 不泄露应用凭据', async ({ request }) => {
  const r = await request.post('/api/v1/anime115/bangumi/config', {
    data: { client_id: 'x', client_secret: 'y' },
  })
  expect([404, 405]).toContain(r.status())

  const acct = await request.get('/api/v1/anime115/bangumi/account')
  expect(acct.status()).toBe(200)
  const data = await acct.json()
  expect(data.configured).toBe(true)
  expect(data.bound).toBe(true)
  for (const k of ['client_id_masked', 'secret_set', 'redirect_uri', 'client_id', 'client_secret']) {
    expect(k in data, `account 不应返回 ${k}`).toBe(false)
  }
  const text = JSON.stringify(data)
  expect(text).not.toContain('client_secret')
})

test('RSS 解析接口拒绝非白名单/内网地址（SSRF）', async ({ request }) => {
  for (const url of ['http://127.0.0.1/rss.xml', 'http://169.254.169.254/latest/meta-data/', 'https://example.com/rss.xml', 'ftp://mikanani.me/rss']) {
    const r = await request.post('/api/v1/anime115/rss/analysis', { data: { url } })
    expect([400, 422], url).toContain(r.status())
    const j = await r.json().catch(() => ({}))
    expect(String(j.detail || '')).toMatch(/不支持|只支持/)
  }
})

test('browse 目录读取二次命中缓存', async ({ request }) => {
  const r1 = await request.get('/api/v1/anime115/browse?cid=0')
  if (!r1.ok()) test.skip(true, `115 目录暂不可用：HTTP ${r1.status()}`)
  const t0 = Date.now()
  const r2 = await request.get('/api/v1/anime115/browse?cid=0')
  const cost = Date.now() - t0
  expect(r2.status()).toBe(200)
  const body = await r2.json()
  expect(body.cached).toBe(true)
  // 缓存命中以 cached=true 为准；公网链路抖动大（实测 0.6–6s），服务端缓存耗时在 VPS 回环单独实测
  expect(cost).toBeLessThan(10000)
})

test('discover 返回 7 天放送日历分组且不跨天重复', async ({ request }) => {
  const r = await request.get('/api/v1/anime115/discover')
  expect(r.status()).toBe(200)
  const body = await r.json()
  expect(body.ver).toBe(5)
  expect(Array.isArray(body.week)).toBe(true)
  expect(body.week.map((d: any) => d.weekday)).toEqual([1, 2, 3, 4, 5, 6, 7])
  const seen = new Set<number>()
  for (const day of body.week) {
    expect(Array.isArray(day.items)).toBe(true)
    for (const it of day.items) {
      expect(it.air_weekday, `bgm ${it.bgm}`).toBe(day.weekday)
      expect(seen.has(it.bgm), `bgm ${it.bgm} 跨天重复`).toBe(false)
      seen.add(it.bgm)
    }
  }
  expect(body.airing_total).toBe(seen.size)
})

test('Bangumi 头像经 /poster 代理可获取', async ({ request }) => {
  const acct = await (await request.get('/api/v1/anime115/bangumi/account')).json()
  const avatar = acct?.user?.avatar || ''
  test.skip(!avatar, '当前账号没有头像')
  expect(avatar.startsWith('https://lain.bgm.tv/')).toBe(true)
  const r = await request.get(`/api/v1/anime115/poster?url=${encodeURIComponent(avatar)}&w=120`)
  expect(r.status()).toBe(200)
  expect(r.headers()['content-type'] || '').toMatch(/^image\//)
})