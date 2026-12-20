/*
 * Anime115 PWA Service Worker
 * 只缓存应用壳（index.html / manifest / 图标 / 带哈希的静态资源），
 * 所有业务接口（登录、状态、元数据、封面代理、任务、订阅……）一律直连网络，绝不缓存。
 */
const CACHE = 'anime115-shell-v52-local1'

const APP_ROOT = new URL('./', self.location.href).pathname // 根作用域 '/'
const PRECACHE = [
  './index.html',
  './manifest.webmanifest',
  './logo-a-32.png',
  './logo-a-192.png',
  './logo-a-512.png',
  './apple-touch-icon.png',
  './ratings/bgm.png',
  './ratings/tmdb.svg',
  './ratings/mal.svg',
  './ratings/anilist.png',
]

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      .then((cache) => cache.addAll(PRECACHE))
      .catch(() => {})
      .then(() => self.skipWaiting()),
  )
})

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((k) => k.startsWith('anime115-shell-') && k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  )
})

self.addEventListener('message', (event) => {
  if (event.data === 'SKIP_WAITING') self.skipWaiting()
})

async function handleNavigate(req) {
  try {
    const resp = await fetch(req)
    if (resp && resp.ok) {
      const cache = await caches.open(CACHE)
      cache.put('./index.html', resp.clone()).catch(() => {})
    }
    return resp
  } catch (err) {
    const cached = await caches.match('./index.html')
    if (cached) return cached
    return new Response('离线，且没有缓存的页面', {
      status: 503,
      headers: { 'Content-Type': 'text/plain; charset=utf-8' },
    })
  }
}

async function handleAsset(req) {
  const cached = await caches.match(req)
  if (cached) return cached
  const resp = await fetch(req)
  if (resp && resp.ok) {
    const cache = await caches.open(CACHE)
    cache.put(req, resp.clone()).catch(() => {})
  }
  return resp
}

// 非哈希静态资源（图标 / 评分标志 / 字体）：先返回缓存，后台拉新并回写，替换文件无需清缓存即可更新
async function handleStale(event) {
  const req = event.request
  const cache = await caches.open(CACHE)
  const cached = await cache.match(req)
  const network = fetch(req)
    .then((resp) => {
      if (resp && resp.ok) cache.put(req, resp.clone()).catch(() => {})
      return resp
    })
    .catch(() => null)
  if (cached) {
    event.waitUntil(network)
    return cached
  }
  const resp = await network
  return resp || new Response('', { status: 504 })
}

self.addEventListener('fetch', (event) => {
  const req = event.request
  if (req.method !== 'GET') return
  const url = new URL(req.url)
  if (url.origin !== self.location.origin) return
  // 只接管应用壳路径下的请求；其余（含所有业务 API）一律不拦截
  if (!url.pathname.startsWith(APP_ROOT) || url.pathname.startsWith(APP_ROOT + 'api/')) return

  const isNavigation = req.mode === 'navigate' || url.pathname.endsWith('/index.html')
  if (isNavigation) {
    event.respondWith(handleNavigate(req))
    return
  }
  const path = url.pathname.slice(APP_ROOT.length)
  // 带哈希的静态资源：缓存优先（文件名随内容变化）
  if (path.startsWith('assets/')) {
    event.respondWith(handleAsset(req))
    return
  }
  // 图标 / 评分标志 / 字体等非哈希资源：stale-while-revalidate
  if (/\.(png|ico|svg|woff2?)$/i.test(path)) {
    event.respondWith(handleStale(event))
    return
  }
  // sw.js / manifest 等：直连网络（浏览器自行处理更新检查）
})
