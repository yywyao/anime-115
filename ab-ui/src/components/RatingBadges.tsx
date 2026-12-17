import { useState } from 'react'
import type { Ratings } from '../types'

type Site = 'bgm' | 'tmdb' | 'mal' | 'anilist'

const ORDER: Site[] = ['bgm', 'tmdb', 'mal', 'anilist']
const TITLE: Record<Site, string> = { bgm: 'Bangumi', tmdb: 'TMDB', mal: 'MyAnimeList', anilist: 'AniList' }

/** 各站官方彩色 LOGO（本地静态资源，随应用一起部署） */
const LOGO: Record<Site, string> = {
  bgm: './ratings/bgm.png',
  tmdb: './ratings/tmdb.svg',
  mal: './ratings/mal.svg',
  anilist: './ratings/anilist.png',
}

/** LOGO 与数字共用同一套高度：LOGO 盒高与数字行高一致，避免一个高一个矮 */
const MARK_H = 'h-[11px]'
/** BGM LOGO 顶部有天线；盒高只按天线下方主体计算，天线向上溢出且不撑高评分行 */
const BGM_MARK_H = 'h-[11px] w-4'
const NUM_TXT = 'text-[12.5px] leading-none'

function fmt10(v?: number | null) {
  if (v == null) return ''
  const n = Number(v)
  if (!Number.isFinite(n) || n <= 0) return ''
  return n.toFixed(1)
}

function fmt100(v?: number | null) {
  if (v == null) return ''
  const n = Number(v)
  if (!Number.isFinite(n) || n <= 0) return ''
  return String(Math.round(n))
}

/** 官方彩色 LOGO；加载失败时回退到原单色 SVG/字标 */
function Mark({ site }: { site: Site }) {
  const [failed, setFailed] = useState(false)
  if (!failed) {
    if (site === 'bgm') {
      return (
        <span className={`relative inline-flex shrink-0 overflow-visible ${BGM_MARK_H}`} aria-hidden="true">
          <img
            src={LOGO.bgm}
            alt=""
            draggable={false}
            loading="lazy"
            decoding="async"
            onError={() => setFailed(true)}
            className="absolute bottom-0 left-0 h-4 w-4 max-w-none object-contain object-left-bottom"
          />
        </span>
      )
    }
    return (
      <img
        src={LOGO[site]}
        alt=""
        aria-hidden="true"
        draggable={false}
        loading="lazy"
        decoding="async"
        onError={() => setFailed(true)}
        className={`${MARK_H} w-auto max-w-[24px] shrink-0 object-contain object-left`}
      />
    )
  }
  if (site === 'bgm') {
    return (
      <svg viewBox="0 0 24 24" className={`${MARK_H} w-auto shrink-0 text-fg-3`} fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <rect x="3" y="8" width="18" height="12" rx="3" />
        <path d="M8 4l2.6 4M16 4l-2.6 4" />
        <circle cx="9" cy="14" r="1" fill="currentColor" stroke="none" />
        <circle cx="15" cy="14" r="1" fill="currentColor" stroke="none" />
      </svg>
    )
  }
  if (site === 'tmdb') {
    return <span className={`inline-flex ${MARK_H} w-[22px] items-center justify-center text-[8.5px] font-extrabold leading-none tracking-[-0.07em] text-fg-3`}>TMDB</span>
  }
  if (site === 'mal') {
    return <span className={`inline-flex ${MARK_H} w-[22px] items-center justify-center text-[9px] font-extrabold leading-none tracking-[-0.03em] text-fg-3`}>MAL</span>
  }
  return (
    <svg viewBox="0 0 24 24" className={`${MARK_H} w-auto shrink-0 text-fg-3`} fill="currentColor" aria-hidden="true">
      <path d="M12 3 3 20h4.6l1.6-3.4h5.6L16.4 20H21L12 3Zm0 7.2 1.5 3.1h-3L12 10.2Z" />
    </svg>
  )
}

/** 多站评分：官方彩色 LOGO + 数字（BGM / TMDB / MAL 10 分制一位小数；AniList 百分制整数） */
export default function RatingBadges({
  ratings,
  score,
  className = '',
  center = false,
}: {
  ratings?: Ratings | null
  score?: number | null
  className?: string
  center?: boolean
}) {
  const r: Ratings = ratings || {}
  const vals: Record<Site, string> = {
    bgm: fmt10(r.bgm ?? score ?? null),
    tmdb: fmt10(r.tmdb),
    mal: fmt10(r.mal),
    anilist: fmt100(r.anilist),
  }
  const list = ORDER.filter((s) => vals[s])
  if (!list.length) return null
  return (
    <span className={`inline-flex flex-wrap items-center gap-x-2.5 gap-y-1.5 ${center ? 'justify-center' : ''} ${className}`}>
      {list.map((s) => (
        <span key={s} title={`${TITLE[s]} ${vals[s]}`} className="inline-flex h-3.5 items-center gap-1">
          <Mark site={s} />
          <span className={`inline-flex h-3.5 items-center ${NUM_TXT} font-medium tabular-nums text-fg-2`}>{vals[s]}</span>
        </span>
      ))}
    </span>
  )
}
