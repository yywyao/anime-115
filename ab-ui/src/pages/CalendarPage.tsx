import { useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import type { DiscoverResponse } from '../types'
import { fetchDiscover, peekDiscover } from '../discoverCache'
import { WEEKDAYS } from '../metaFormat'
import BgmCard from '../components/BgmCard'
import StateBlock from '../components/StateBlock'
import { CardSkeleton, Skeleton } from '../components/Skeleton'

const WEEKDAY_OPTIONS = [1, 2, 3, 4, 5, 6, 7]

function localWeekday() {
  return new Date().getDay() || 7
}

export default function CalendarPage() {
  const [data, setData] = useState<DiscoverResponse | null>(() => peekDiscover())
  const [loading, setLoading] = useState(() => peekDiscover() === null)
  const [error, setError] = useState('')
  const [reloadKey, setReloadKey] = useState(0)
  const [params, setParams] = useSearchParams()
  const picked = Number(params.get('day'))
  function setPicked(day: number | null) {
    const next = new URLSearchParams(params)
    if (day === null) next.delete('day')
    else next.set('day', String(day))
    setParams(next, {replace: true})
    tabListRef.current?.closest('main')?.scrollTo({top:0})
  }
  const tabListRef = useRef<HTMLDivElement>(null)

  const todayWd =
    data?.weekday && data.weekday >= 1 && data.weekday <= 7 ? data.weekday : localWeekday()
  const selected = picked && picked >= 1 && picked <= 7 ? picked : todayWd

  useEffect(() => {
    const list = tabListRef.current
    const tab = list?.querySelector<HTMLElement>(`#calendar-tab-${selected}`)
    if (!list || !tab) return
    const listRect = list.getBoundingClientRect()
    const tabRect = tab.getBoundingClientRect()
    const left = list.scrollLeft + (tabRect.left - listRect.left) - (listRect.width - tabRect.width) / 2
    list.scrollTo({ left: Math.max(0, left), behavior: 'auto' })
  }, [selected, data])

  useEffect(() => {
    let alive = true
    setError('')
    setLoading(true)
    fetchDiscover(reloadKey > 0)
      .then((d) => {
        if (alive) setData(d)
      })
      .catch((e: any) => {
        if (alive) setError(e?.message || '加载失败')
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [reloadKey])

  if (loading && !data) {
    return (
      <div className="pb-24">
        <div className="px-5 pb-3 pt-[calc(1.5rem+env(safe-area-inset-top))] sm:px-8 md:pt-6 lg:px-10">
          <div className="mx-auto w-full max-w-[1600px]">
            <Skeleton className="h-7 w-28" />
            <div className="mt-4 flex gap-1.5 overflow-hidden">
              {WEEKDAY_OPTIONS.map((wd) => (
                <Skeleton key={wd} className="h-11 w-[78px] shrink-0 rounded-full" />
              ))}
            </div>
          </div>
        </div>
        <div className="mx-auto max-w-[1600px] px-5 pt-5 sm:px-8 lg:px-10">
          <Skeleton className="mb-4 h-6 w-36" />
          <div className="grid grid-cols-2 gap-x-4 gap-y-7 sm:grid-cols-3 sm:gap-x-5 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6">
            {Array.from({ length: 12 }).map((_, i) => (
              <CardSkeleton key={i} />
            ))}
          </div>
        </div>
      </div>
    )
  }

  if (error && !data) {
    return (
      <div className="page-shell">
        <header className="page-head">
          <h1 className="page-title">放送日历</h1>
        </header>
        <StateBlock
          kind="error"
          title="放送日历没加载出来"
          desc={error}
          action={
            <button className="btn-secondary btn-sm" onClick={() => setReloadKey((v) => v + 1)}>
              重试
            </button>
          }
        />
      </div>
    )
  }

  const days = Array.isArray(data?.week) ? data!.week : []
  const dayMap = new Map(days.map((d) => [d.weekday, d.items]))
  const selectedLabel = WEEKDAYS[selected] || ''
  const items = dayMap.get(selected) || []
  const totalCount = days.reduce((sum, d) => sum + (d.items?.length || 0), 0)

  return (
    <div className="pb-24">
      <header className="page-sticky-head">
        <div className="page-sticky-inner">
          <div className="flex items-start justify-between gap-3">
            <div>
              <h1 className="page-title">放送日历</h1>
              <p className="page-sub">按放送日浏览在播番剧</p>
            </div>
            {selected !== todayWd && (
              <button type="button" className="btn-ghost btn-sm shrink-0" onClick={() => setPicked(null)}>
                回到今天
              </button>
            )}
          </div>

          <div
            ref={tabListRef}
            className="no-scrollbar -mx-1 mt-3 flex gap-1.5 overflow-x-auto px-1 pb-0.5"
            role="tablist"
            aria-label="星期"
          >
            {WEEKDAY_OPTIONS.map((wd) => {
              const active = selected === wd
              const isToday = wd === todayWd
              const count = dayMap.get(wd)?.length || 0
              const label = WEEKDAYS[wd]
              return (
                <button
                  key={wd}
                  id={`calendar-tab-${wd}`}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  tabIndex={active ? 0 : -1}
                  onKeyDown={e => {
                    const next = { ArrowLeft: wd === 1 ? 7 : wd - 1, ArrowRight: wd === 7 ? 1 : wd + 1, Home: 1, End: 7 }[e.key]
                    if (!next) return
                    e.preventDefault()
                    setPicked(next)
                    document.getElementById(`calendar-tab-${next}`)?.focus({preventScroll:true})
                  }}
                  aria-controls="calendar-panel"
                  aria-label={`${label}，${count} 部${isToday ? '，今天' : ''}`}
                  onClick={() => setPicked(wd)}
                  className={`filter-chip min-h-[44px] shrink-0 gap-1.5 ${active ? 'filter-chip-on' : ''}`}
                >
                  {isToday && <span aria-hidden="true" className="h-1.5 w-1.5 shrink-0 rounded-full bg-brand-400" />}
                  <span>{label}</span>
                  {isToday && (
                    <span className={`text-[10.5px] leading-none ${active ? 'text-black/55' : 'font-medium text-brand-300'}`}>
                      今天
                    </span>
                  )}
                  <span className={`text-[11px] tabular-nums ${active ? 'text-black/55' : 'text-fg-4'}`}>{count}</span>
                </button>
              )
            })}
          </div>
        </div>
      </header>

      <div className="page-body">
        {totalCount === 0 ? (
          <StateBlock
            kind="empty"
            title="放送日历暂时没有内容"
            desc="采集器更新放送日历后，在播番剧会按星期出现在这里。"
            action={
              <Link to="/discover" className="btn-primary btn-sm">
                去发现
              </Link>
            }
          />
        ) : (
          <div id="calendar-panel" role="tabpanel" aria-labelledby={`calendar-tab-${selected}`}>
            <div className="mb-4 flex items-center justify-between gap-3">
              <h2 className="section-title">
                {selectedLabel} 放送
                <span className="ml-2 text-[13px] font-normal tabular-nums text-fg-3">{items.length} 部</span>
              </h2>
            </div>

            {items.length > 0 ? (
              <div className="grid grid-cols-2 gap-x-4 gap-y-7 sm:grid-cols-3 sm:gap-x-5 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6">
                {items.map((it) => (
                  <BgmCard key={it.bgm} item={it} />
                ))}
              </div>
            ) : (
              <StateBlock
                kind="empty"
                title="这一天暂时没有在播番剧"
                desc="切换到其他星期看看，或回到今天。"
              />
            )}
          </div>
        )}
      </div>
    </div>
  )
}
