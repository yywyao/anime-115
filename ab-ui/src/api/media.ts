import { APP } from './http'

/** 封面走服务端代理：tmdb 在国内直连不通，由服务端抓取并本地缓存 */
export function posterSrc(url?: string | null, width = 780) {
  if (!url) return ''
  if (url.startsWith('/') || url.startsWith('data:')) return url
  return `${APP}/poster?url=${encodeURIComponent(url)}&w=${width}`
}

/** TMDB 图片路径 → 代理地址（svg 标题 LOGO 只有 original 原图） */
export function tmdbSrc(path?: string | null, width = 342) {
  if (!path) return ''
  if (/\.svg(\?|$)/i.test(path)) {
    return posterSrc(`https://image.tmdb.org/t/p/original${path}`, 1280)
  }
  return posterSrc(`https://image.tmdb.org/t/p/w${width}${path}`, width)
}

/** 统一取图：http(s) 直链（如 BGM 封面）走代理；以 / 开头视为 TMDB 路径 */
export function artSrc(p?: string | null, width = 342) {
  if (!p) return ''
  if (p.startsWith('http')) return posterSrc(p, width)
  if (p.startsWith('/')) return tmdbSrc(p, width)
  return posterSrc(p, width)
}
