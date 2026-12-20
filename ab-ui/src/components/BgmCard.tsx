import { memo, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { artSrc } from '../api'
import type { DiscoverItem } from '../types'
import CollectionBar from './CollectionBar'
import RatingBadges from './RatingBadges'
import Icon from './Icon'

const SEASONS = ['冬', '春', '夏', '秋']

export function seasonOf(date?: string | null) {
  if (!date || date.length < 7) return ''
  const m = Number(date.slice(5, 7))
  if (!m) return ''
  return SEASONS[Math.floor((m - 1) / 3)] || ''
}

export function yearOf(date?: string | null) {
  return date && date.length >= 4 ? date.slice(0, 4) : ''
}

interface BgmCardProps {
  item: DiscoverItem
  overlay?: string | null
  onOpen?: (item: DiscoverItem) => void
}

/** 竖版番剧卡 + 桌面悬浮快捷弹层；整张卡与弹层都可点进详情 */
function BgmCard({ item, overlay, onOpen }: BgmCardProps) {
  const nav = useNavigate()
  const [armed, setArmed] = useState(false)
  const [loaded, setLoaded] = useState(false)
  const [broken, setBroken] = useState('')
  const timer = useRef<number | undefined>(undefined)

  useEffect(
    () => () => {
      if (timer.current) window.clearTimeout(timer.current)
    },
    [],
  )

  const title = item.name_cn || item.name || '…'
  const alt = item.name_cn && item.name && item.name_cn !== item.name ? item.name : ''
  const year = yearOf(item.date)
  const season = seasonOf(item.date)
  const poster = artSrc(item.poster, 342)
  const posterSrcSet = item.poster
    ? [342, 500, 780].map((w) => `${artSrc(item.poster, w)} ${w}w`).join(', ')
    : undefined
  // 横图位只使用横图，不使用竖图裁切填充
  const backdrop = item.backdrop ? artSrc(item.backdrop, 780) : ''
  const dateLabel = [year, season ? `${season}番` : ''].filter(Boolean).join(' ')
  const tags = (item.tags || []).filter((t) => {
    const s = String(t).trim()
    if (!s || s === year || s === dateLabel) return false
    return !/^\d{4}\s*年/.test(s) && !/^\d{4}\s*[-/]/.test(s)
  })

  function open() {
    if (onOpen) onOpen(item)
    else nav(`/meta/${item.bgm}`)
  }

  function enter() {
    if (timer.current) {
      window.clearTimeout(timer.current)
      timer.current = undefined
    }
    setArmed(true)
  }

  function leave() {
    if (timer.current) window.clearTimeout(timer.current)
    timer.current = window.setTimeout(() => setArmed(false), 35)
  }

  return (
    <div data-card={item.bgm} className="group/card relative z-0 h-full hover:z-30" onMouseEnter={enter} onMouseLeave={leave}>
      <div
        role="button"
        tabIndex={0}
        onClick={open}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault()
            open()
          }
        }}
        aria-label={`${title}${year ? `（${year}）` : ''}`}
        className="block w-full cursor-pointer rounded-[10px] text-left outline-none focus-visible:ring-2 focus-visible:ring-brand-400/70"
      >
        <div className="relative aspect-[6/8] w-full overflow-hidden rounded-[10px] bg-surface-2">
          {!loaded && poster && broken !== poster && <div className="shimmer absolute inset-0" />}
          {poster && broken !== poster ? (
            <img
              src={poster}
              srcSet={posterSrcSet}
              sizes="(min-width: 1280px) 232px, (min-width: 1024px) 212px, (min-width: 768px) 188px, (min-width: 640px) 168px, 148px"
              alt=""
              loading="lazy"
              decoding="async"
              draggable={false}
              onLoad={() => setLoaded(true)}
              onError={() => setBroken(poster)}
              className={`absolute inset-0 h-full w-full object-cover transition-[transform,opacity] duration-[400ms] ease-out group-hover/card:scale-110 ${
                loaded ? 'opacity-100' : 'opacity-0 scale-[0.95]'
              }`}
            />
          ) : (
            <div className="absolute inset-0 flex flex-col items-center justify-center gap-2.5 bg-gradient-to-br from-[#2a2633] via-[#17181d] to-[#0c0d10] p-4 text-center">
              <span className="text-[9px] font-semibold uppercase tracking-[0.24em] text-white/25">Anime115</span>
              <span className="line-clamp-3 text-[13px] font-medium leading-snug text-white/60">{title}</span>
            </div>
          )}
          <div className="pointer-events-none absolute inset-x-0 bottom-0 h-1/2 bg-gradient-to-t from-black/70 to-transparent" />
          {item.air_weekday ? (
            <span className="absolute left-2 top-2 rounded-md bg-black/55 px-1.5 py-0.5 text-[10.5px] font-medium leading-3 text-fg-2 backdrop-blur-sm">
              放送中
            </span>
          ) : null}
          {item.score ? (
            <span className="absolute bottom-2 right-2 rounded-md bg-black/60 px-1.5 py-0.5 text-[11px] font-semibold leading-3 text-fg-1 backdrop-blur-sm">
              ★ {item.score.toFixed(1)}
            </span>
          ) : null}
        </div>
        <div className="pt-2">
          <div className="line-clamp-2 min-h-[2.75em] text-pretty text-[14px] font-medium leading-snug text-white transition-colors group-hover/card:text-brand-100 lg:text-[15px]">
            {title}
          </div>
          <div className="mt-1 whitespace-nowrap text-[12px] tabular-nums text-fg-3">
            {[year, season ? `${season}番` : '', item.eps ? `${item.eps} 集` : ''].filter(Boolean).join(' · ') || '\u00a0'}
          </div>
        </div>
      </div>

      {/* 桌面悬浮弹层：非操作区可点进详情，底部收藏快捷区单独响应 */}
      <div
        onClick={open}
        className="pointer-events-none absolute inset-0 z-20 hidden cursor-pointer flex-col overflow-hidden rounded-[10px] border border-line-1 bg-[#0c0c0e]/95 p-2.5 opacity-0 shadow-popup backdrop-blur-sm transition-opacity duration-150 ease-in-out group-hover/card:pointer-events-auto group-hover/card:opacity-100 lg:flex"
      >
        {armed && (
          <div className="flex h-full w-full flex-col">
            <div className="relative mb-2 aspect-[2/1] w-full overflow-hidden rounded-md bg-surface-2">
              {backdrop && (
                <img src={backdrop} alt="" loading="lazy" decoding="async" draggable={false} className="h-full w-full object-cover" />
              )}
              <div className="absolute inset-x-0 bottom-0 h-2/3 bg-gradient-to-t from-[#0c0c0e] to-transparent" />
              {item.air_weekday ? (
                <span className="pulse-dot absolute right-2 top-2 h-2 w-2 rounded-full bg-brand-400" />
              ) : null}
              {overlay ? (
                <span className="absolute left-1.5 top-1.5 rounded bg-black/65 px-1.5 py-0.5 text-[10.5px] leading-3 text-fg-2">
                  {overlay}
                </span>
              ) : item.eps ? (
                <span className="absolute left-1.5 top-1.5 rounded bg-black/60 px-1.5 py-0.5 text-[10.5px] leading-3 text-fg-2">
                  共 {item.eps} 集
                </span>
              ) : null}
            </div>
            <div className="px-1 text-center">
              <div className="line-clamp-2 text-pretty text-[14px] font-medium leading-tight text-white">{title}</div>
              {alt && <div className="mt-0.5 line-clamp-1 text-[11px] text-fg-3">{alt}</div>}
              <RatingBadges ratings={item.ratings} score={item.score} center className="mt-1.5" />
              {dateLabel && (
                <div className="mt-1 flex items-center justify-center gap-1.5 text-[11.5px] text-fg-3">
                  <Icon name="calendar" size={12} />
                  <span>{dateLabel}</span>
                </div>
              )}
              {tags.length > 0 && (
                <div className="mt-0.5 line-clamp-1 text-[11px] text-fg-4">{tags.slice(0, 3).join(' · ')}</div>
              )}
            </div>
            <div
              className="mt-auto border-t border-white/[0.06] pt-2"
              onClick={(e) => e.stopPropagation()}
            >
              <CollectionBar bgm={item.bgm} variant="compact" className="w-full" />
            </div>
          </div>
        )}
      </div>
    </div>
  )
}

export default memo(BgmCard)
