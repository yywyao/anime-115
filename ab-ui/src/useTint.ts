import { useEffect, useState } from 'react'

/**
 * 抓取图片里「大面积」的主色，用作 Hero / 详情页顶部图下方的底色。
 * - 统计时忽略近黑 / 近白像素（海报常见的大片留白与黑边），避免底色退化成黑或白
 * - 保留主色本身的色相，并统一归一到固定亮度 luma 44：Hero 底部过渡终点、详情主色块、
 *   页面长底色全部用同一个颜色，不同海报的过渡区不再有的发灰、有的发亮、有的比页面还暗
 * - 图片与页面同源（走 /poster 代理），canvas 不会被污染；跨域或读取失败时回退默认底色
 * - 结果按 URL 缓存，切页/切图不重复计算
 */

export interface TintSwatch {
  r: number
  g: number
  b: number
  css: string
  rgba: (alpha: number) => string
}

export interface Tint extends TintSwatch {
  /** 页面长底色：与顶部主色同色，向下滚动时一直铺在内容下面（带主色色相，但不是黑也不是亮色） */
  page: TintSwatch
}

const BASE: [number, number, number] = [10, 10, 10]
const TONE_LUMA = 44 // 全站统一底色亮度：带主色色相、够深不刺眼，所有海报的过渡区观感一致
const NEAR_BLACK = 26 // luma 低于此值视为近黑，不参与主色统计
const NEAR_WHITE = 228 // luma 高于此值视为近白，不参与主色统计
const cache = new Map<string, Tint>()

type Bucket = { n: number; r: number; g: number; b: number }

function swatch(r: number, g: number, b: number): TintSwatch {
  return {
    r,
    g,
    b,
    css: `rgb(${r}, ${g}, ${b})`,
    rgba: (a: number) => `rgba(${r}, ${g}, ${b}, ${a})`,
  }
}

function makeTint(r: number, g: number, b: number): Tint {
  // 顶部过渡色与页面长底色共用同一个归一化颜色：图底部渐隐到它、页面也铺它，过渡区彻底统一
  const [tr, tg, tb] = scaleTo(r, g, b, TONE_LUMA)
  return { ...swatch(tr, tg, tb), page: swatch(tr, tg, tb) }
}

/** 把任意明暗的主色等比缩放到固定亮度：保留色相与饱和度关系，所有海报的过渡区观感统一 */
function scaleTo(r: number, g: number, b: number, target: number): [number, number, number] {
  const luma = lumaOf(r, g, b)
  const k = target / Math.max(luma, 1)
  const cut = (v: number) => Math.max(0, Math.min(255, Math.round(v * k)))
  return [cut(r), cut(g), cut(b)]
}

export const BASE_TINT = makeTint(...BASE)

function lumaOf(r: number, g: number, b: number) {
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

function add(map: Map<number, Bucket>, r: number, g: number, b: number) {
  const key = ((r >> 4) << 8) | ((g >> 4) << 4) | (b >> 4)
  const cur = map.get(key)
  if (cur) {
    cur.n += 1
    cur.r += r
    cur.g += g
    cur.b += b
  } else {
    map.set(key, { n: 1, r, g, b })
  }
}

function bestOf(map: Map<number, Bucket>): Bucket | null {
  let best: Bucket | null = null
  for (const v of map.values()) if (!best || v.n > best.n) best = v
  return best
}

function pick(img: HTMLImageElement): Tint | null {
  const SIZE = 28
  const cv = document.createElement('canvas')
  cv.width = SIZE
  cv.height = SIZE
  const ctx = cv.getContext('2d', { willReadFrequently: true } as CanvasRenderingContext2DSettings)
  if (!ctx) return null
  try {
    ctx.drawImage(img, 0, 0, SIZE, SIZE)
    const data = ctx.getImageData(0, 0, SIZE, SIZE).data
    // 4bit/通道 分桶统计，取像素数最多（面积最大）的一桶
    const mid = new Map<number, Bucket>() // 忽略近黑 / 近白后的候选
    const all = new Map<number, Bucket>() // 兜底：整张图的主色
    for (let i = 0; i < data.length; i += 4) {
      if (data[i + 3] < 200) continue
      const r = data[i]
      const g = data[i + 1]
      const b = data[i + 2]
      add(all, r, g, b)
      const luma = lumaOf(r, g, b)
      if (luma > NEAR_BLACK && luma < NEAR_WHITE) add(mid, r, g, b)
    }
    const best = bestOf(mid) || bestOf(all)
    if (!best) return null
    return makeTint(Math.round(best.r / best.n), Math.round(best.g / best.n), Math.round(best.b / best.n))
  } catch {
    return null
  }
}

/** 取图片主色；src 为空或失败时回退默认底色。新图解析完成前保持上一张的颜色，过渡更自然。 */
export function useTint(src?: string | null): Tint {
  const [tint, setTint] = useState<Tint>(() => (src && cache.get(src)) || BASE_TINT)

  useEffect(() => {
    if (!src) {
      setTint(BASE_TINT)
      return
    }
    const hit = cache.get(src)
    if (hit) {
      setTint(hit)
      return
    }
    let alive = true
    const img = new Image()
    img.decoding = 'async'
    img.onload = () => {
      const t = pick(img) || BASE_TINT
      cache.set(src, t)
      if (alive) setTint(t)
    }
    img.onerror = () => {
      cache.set(src, BASE_TINT)
      if (alive) setTint(BASE_TINT)
    }
    img.src = src
    return () => {
      alive = false
    }
  }, [src])

  return tint
}
