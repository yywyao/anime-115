import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { artSrc, tmdbSrc } from '../api'
import { useTint, type Tint } from '../useTint'
import type { DiscoverItem } from '../types'
import { pickGenres } from '../metaFormat'
import RatingBadges from './RatingBadges'
import MetaLine from './MetaLine'

const AUTOPLAY_MS = 10000

const MASK_BOTTOM =
  'linear-gradient(to bottom, #000 0%, #000 50%, rgba(0,0,0,0.55) 76%, transparent 100%)'
const MASK_LEFT =
  'linear-gradient(to right, transparent 0%, rgba(0,0,0,0.35) 20%, #000 56%)'

// 文案压暗：断点用固定像素——文字块左起 312px、右至约 984px，与视口宽度无关；
// 百分比断点会让 768–1024 宽度下文案右半段落在亮图上（P23 修过的问题，不能回退）。
// 320px 之后与 P23 的断点完全一致（.78 → .7@600 → .5@900 → 0@1150），可读性不变。
// 左端从 0 渐入：侧栏区（0–68px）继续透出整页底色，保住原版的侧栏/图片过渡。
const TEXT_SCRIM =
  'linear-gradient(to right, rgba(0,0,0,0) 0px, rgba(0,0,0,.5) 120px, rgba(0,0,0,.78) 320px, rgba(0,0,0,.7) 600px, rgba(0,0,0,.5) 900px, rgba(0,0,0,0) 1150px)'
// 只在 Hero 底部 10%（= pb-14 的 56px 留白）内渐隐：文字底边仍在满强度区，底边不留横线。
// 刻意不放在带 MASK_BOTTOM 的图片容器里——容器遮罩在 90% 处只剩 0.23，会把文案压暗一起削弱。
const SCRIM_MASK_BOTTOM =
  'linear-gradient(to bottom, #000 0%, #000 90%, rgba(0,0,0,0) 100%)'

interface HeroCarouselProps {
  items: DiscoverItem[]
  compact?: boolean
  className?: string
  /** 当前轮播项主色变化时通知页面，页面整层底色跟着同步过渡 */
  onTint?: (tint: Tint) => void
}

/** 发现页 Hero：桌面保持横图布局（无按钮，海报/标题可点）；移动端竖版海报（整张可点），底部渐隐进整页底色 */
export default function HeroCarousel({ items, compact = false, className = '', onTint }: HeroCarouselProps) {
  const nav = useNavigate()
  const list = items.slice(0, 12)
  const [idx, setIdx] = useState(0)
  const [hover, setHover] = useState(false)
  const [logoFailed, setLogoFailed] = useState(false)
  const [isDesktop, setIsDesktop] = useState(
    () => typeof window !== 'undefined' && window.matchMedia('(min-width: 768px)').matches,
  )
  const touchX = useRef<number | null>(null)

  useEffect(() => {
    const mq = window.matchMedia('(min-width: 768px)')
    const onChange = () => setIsDesktop(mq.matches)
    onChange()
    if (mq.addEventListener) mq.addEventListener('change', onChange)
    else mq.addListener(onChange)
    return () => {
      if (mq.removeEventListener) mq.removeEventListener('change', onChange)
      else mq.removeListener(onChange)
    }
  }, [])

  useEffect(() => {
    if (idx >= list.length) setIdx(0)
  }, [idx, list.length])

  useEffect(() => {
    setLogoFailed(false)
  }, [idx])

  const go = useCallback(
    (i: number) => {
      if (!list.length) return
      setIdx(((i % list.length) + list.length) % list.length)
    },
    [list.length],
  )

  useEffect(() => {
    if (hover || list.length <= 1) return
    const reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches
    if (reduce) return
    const t = window.setInterval(() => setIdx((v) => (v + 1) % list.length), AUTOPLAY_MS)
    return () => window.clearInterval(t)
  }, [hover, list.length])

  // 当前项与主色必须在提前 return 之前算好（Hooks 顺序固定）
  const cur = list[Math.min(idx, Math.max(0, list.length - 1))]
  const mobileArt = cur ? cur.poster_tl || cur.poster || cur.backdrop : ''
  const desktopArt = cur ? cur.backdrop || cur.poster || cur.poster_tl : ''
  const tintArt = isDesktop ? desktopArt : mobileArt
  const tint = useTint(tintArt ? artSrc(tintArt, 780) : '')
  useEffect(() => {
    onTint?.(tint)
  }, [tint, onTint])

  if (!list.length) return null
  // Hero 只展示中文名；没有中文名时留空，不回退日文原名
  const title = cur.name_cn || ''
  const genres = pickGenres(cur.genres)
  const score = Number(cur.score) || 0

  // 只挂载「当前 ±1」张背景图（3 图窗口），减少首屏图片体积
  const near = (i: number) => {
    const n = list.length
    if (n <= 3) return true
    const d = Math.min((i - idx + n) % n, (idx - i + n) % n)
    return d <= 1
  }

  if (isDesktop) {
    // ===== 桌面端：横图 Hero（无底色块/无按钮；图片遮罩渐隐到整页底色，海报与标题可点进详情） =====
    const poster = artSrc(cur.poster, 342)
    const hClass = compact ? 'h-[28rem]' : 'h-[35rem]'
    const contentPad = compact ? 'pb-24' : 'pb-14'
    const dotsPos = compact ? 'bottom-[5.5rem] right-10' : 'bottom-7 right-10'
    const detail = () => nav(`/meta/${cur.bgm}`)

    return (
      <div
        role="link"
        tabIndex={0}
        aria-label={`进入《${title || cur.name || '这部番'}》详情`}
        onClick={detail}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault()
            detail()
          }
        }}
        className={`relative w-full cursor-pointer ${hClass} ${className}`}
        onMouseEnter={() => setHover(true)}
        onMouseLeave={() => setHover(false)}
      >
        {/* 背景图到底色：底部/左侧都用遮罩渐隐，底下就是整页主色层，切换时只有一层颜色在过渡 */}
        <div
          className="absolute inset-y-0 left-0 right-0 overflow-hidden md:-left-[68px]"
          style={{ maskImage: MASK_BOTTOM, WebkitMaskImage: MASK_BOTTOM }}
        >
          <div
            className="absolute inset-0"
            style={{ maskImage: MASK_LEFT, WebkitMaskImage: MASK_LEFT }}
          >
            {list.map((it, i) => (
              <div
                key={it.bgm}
                className={`absolute inset-0 transition-opacity duration-[1000ms] ease-out ${
                  i === idx ? 'opacity-100' : 'opacity-0'
                }`}
              >
                {near(i) && (it.backdrop || it.poster) ? (
                  <img
                    src={artSrc(it.backdrop || it.poster, 1280)}
                    alt=""
                    loading={i === idx ? 'eager' : 'lazy'}
                    decoding="async"
                    className={`h-full w-full object-cover object-center transition-transform duration-[1400ms] ease-out ${
                      i === idx ? 'scale-100' : 'scale-[1.03]'
                    }`}
                  />
                ) : null}
              </div>
            ))}
          </div>
        </div>

        {/* 顶部轻微压暗，提升文字可读性（中性黑，不带主色，避免与底色形成第二种颜色）。
            必须跟图片容器一样全幅（md:-left-[68px]）：否则左边缘正好落在侧栏右边界 68px，形成一条竖线 */}
        <div className="pointer-events-none absolute inset-x-0 top-0 h-1/2 bg-gradient-to-b from-black/45 via-black/10 to-transparent md:-left-[68px]" />

        {/* 文案区压暗：亮色横图（如《航海王》米色背景）上白字此前几乎不可读，这里补一层中性黑。
            三条硬边全部消除：外层全幅（左端由 0 渐入，侧栏区仍透出底色）、
            内层固定 1150px 且被外层 overflow-hidden 裁掉（窄视口不会留右边缘硬线，也不撑横向滚动条）、
            底部用 SCRIM_MASK_BOTTOM 在最后 10% 渐隐，与「今日放送」的整页底色无缝衔接 */}
        <div className="pointer-events-none absolute inset-y-0 left-0 right-0 overflow-hidden md:-left-[68px]">
          <div
            className="absolute inset-y-0 left-0 w-[1150px]"
            style={{
              backgroundImage: TEXT_SCRIM,
              maskImage: SCRIM_MASK_BOTTOM,
              WebkitMaskImage: SCRIM_MASK_BOTTOM,
            }}
          />
        </div>

        {/* 文案层：按 idx 重挂载触发入场动画 */}
        <div className="absolute inset-0 flex flex-col justify-end">
          <div key={idx} className={`mx-auto flex w-full max-w-[1600px] items-end gap-6 px-10 ${contentPad}`}>
            <div
              onClick={(e) => {
                e.stopPropagation()
                detail()
              }}
              className={`anim-hero-poster hidden shrink-0 cursor-pointer overflow-hidden rounded-lg bg-surface-2 shadow-card md:block ${
                compact ? 'h-[220px] w-[150px]' : 'h-[280px] w-[180px]'
              }`}
            >
              {poster && <img src={poster} alt="" className="h-full w-full object-cover" loading="eager" />}
            </div>

            <div className="min-w-0 flex-1 pb-0.5">
              <div className="anim-hero-slide max-w-2xl">
                {title && (
                  <h1 className="line-clamp-2 text-pretty text-[28px] font-bold leading-tight text-white [text-shadow:_0_1px_12px_rgb(0_0_0_/_45%)] lg:text-[32px]">
                    {title}
                  </h1>
                )}
                {genres.length > 0 && (
                  <div className="anim-hero-text mt-2 flex flex-wrap gap-3 text-[12.5px] font-semibold text-white/85">
                    {genres.map((g) => (
                      <span key={g}>{g}</span>
                    ))}
                  </div>
                )}
                <MetaLine className="anim-hero-text mt-2.5" date={cur.date} eps={cur.eps} weekday={cur.air_weekday} />
                <div className="anim-hero-text mt-2">
                  <RatingBadges ratings={cur.ratings} score={cur.score} />
                </div>
              </div>

              <div className="anim-hero-text max-w-xl">
                {cur.summary && <p className="mt-3 line-clamp-2 text-[13px] leading-6 text-white/75">{cur.summary}</p>}
              </div>
            </div>
          </div>
        </div>

        {/* 圆点 */}
        {list.length > 1 && (
          <div className={`absolute z-10 flex items-center gap-2 ${dotsPos}`}>
            {list.map((it, i) => (
              <button
                key={it.bgm}
                aria-label={`第 ${i + 1} 个`}
                onClick={(e) => {
                  e.stopPropagation()
                  go(i)
                }}
                onKeyDown={(e) => e.stopPropagation()}
                className={`h-1.5 rounded-full transition-all duration-300 ${
                  i === idx ? 'w-6 bg-white/85' : 'w-3 bg-white/25 hover:bg-white/45'
                }`}
              />
            ))}
          </div>
        )}
      </div>
    )
  }

  // ===== 移动端：竖版海报 Hero，图片底部用遮罩渐隐进整页底色（无独立底色块/无尾巴） =====
  // 无字竖图 + 标题 LOGO → 用 LOGO 代替文字标题；带字图或 LOGO 加载失败 → 普通中文标题
  const useLogo = !!cur.poster_tl && !!cur.logo && !logoFailed

  return (
    <div
      className={`relative w-full cursor-pointer overflow-hidden ${className}`}
      // 移动端 Hero 高度 = 详情页顶部竖图 + 到白色「订阅」按钮底部的距离（129px），两页切换时底部对齐
      style={{ height: compact ? '34rem' : 'calc(clamp(340px, 50vh, 460px) + 129px)' }}
      onClick={() => nav(`/meta/${cur.bgm}`)}
      onTouchStart={(e) => {
        touchX.current = e.touches[0].clientX
      }}
      onTouchEnd={(e) => {
        if (touchX.current == null) return
        const dx = e.changedTouches[0].clientX - touchX.current
        touchX.current = null
        if (Math.abs(dx) > 40) go(idx + (dx < 0 ? 1 : -1))
      }}
    >
      {/* 竖版海报：整块用 mask 向下渐隐，直接露出整页底色 */}
      <div
        className="absolute inset-0 overflow-hidden"
        style={{ maskImage: MASK_BOTTOM, WebkitMaskImage: MASK_BOTTOM }}
      >
        {list.map((it, i) => {
          const p = it.poster_tl || it.poster || it.backdrop
          if (!near(i) || !p) return null
          return (
            <div
              key={it.bgm}
              className={`absolute inset-0 transition-opacity duration-[1000ms] ease-out ${
                i === idx ? 'opacity-100' : 'opacity-0'
              }`}
            >
              <img
                src={artSrc(p, 780)}
                alt=""
                loading={i === idx ? 'eager' : 'lazy'}
                decoding="async"
                className={`h-full w-full object-cover object-[center_22%] transition-transform duration-[1400ms] ease-out ${
                  i === idx ? 'scale-100' : 'scale-[1.03]'
                }`}
              />
            </div>
          )
        })}
      </div>

      {/* 顶部轻微压暗，提升文字可读性 */}
      <div className="pointer-events-none absolute inset-x-0 top-0 h-1/3 bg-gradient-to-b from-black/30 to-transparent" />

      {/* 文案层：整张 Hero 可点进详情，不再放详情/订阅按钮 */}
      <div className="relative z-10 flex h-full flex-col justify-end">
        <div key={idx} className="flex w-full flex-col items-center px-5 pb-3 text-center">
          <div className="anim-hero-slide flex w-full flex-col items-center">
            {useLogo ? (
              <>
                <img
                  src={tmdbSrc(cur.logo, 500)}
                  alt={title}
                  className="max-h-[64px] w-auto max-w-[78%] object-contain drop-shadow-[0_2px_14px_rgba(0,0,0,0.72)]"
                  onError={() => setLogoFailed(true)}
                />
                {title && <h1 className="sr-only">{title}</h1>}
              </>
            ) : (
              title && (
                <h1 className="line-clamp-2 text-pretty text-[24px] font-bold leading-tight text-white [text-shadow:_0_1px_12px_rgb(0_0_0_/_45%)]">
                  {title}
                </h1>
              )
            )}
          </div>

          <MetaLine className="anim-hero-text mt-2" date={cur.date} eps={cur.eps} weekday={cur.air_weekday} center />

          <div className="anim-hero-text mt-2 flex justify-center">
            <RatingBadges ratings={cur.ratings} score={score} center />
          </div>

          {genres.length > 0 && (
            <div className="anim-hero-text mt-2 flex flex-wrap items-center justify-center gap-x-2.5 gap-y-1 text-[12px] text-white/75">
              {genres.map((g, i) => (
                <span key={g} className="inline-flex items-center gap-2.5">
                  {i > 0 && <span className="text-white/30">·</span>}
                  {g}
                </span>
              ))}
            </div>
          )}

          {cur.summary && (
            <p className="anim-hero-text mt-2 line-clamp-2 max-w-[34rem] text-[12.5px] leading-5 text-white/75">
              {cur.summary}
            </p>
          )}
        </div>

        {/* 圆点 */}
        {list.length > 1 && (
          <div className="relative z-10 mb-3 flex items-center justify-center gap-2">
            {list.map((it, i) => (
              <button
                key={it.bgm}
                aria-label={`第 ${i + 1} 个`}
                onClick={(e) => {
                  e.stopPropagation()
                  go(i)
                }}
                className={`h-1.5 rounded-full transition-all duration-300 ${
                  i === idx ? 'w-5 bg-white/90' : 'w-1.5 bg-white/30'
                }`}
              />
            ))}
          </div>
        )}
      </div>
    </div>
  )
}