import { useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import { Link, useLocation } from 'react-router-dom'
import type { DiscoverItem, DiscoverResponse } from '../types'
import { fetchDiscover, peekDiscover } from '../discoverCache'
import { BASE_TINT, type Tint } from '../useTint'
import HeroCarousel from '../components/HeroCarousel'
import BgmCard from '../components/BgmCard'
import Rail from '../components/Rail'
import StateBlock from '../components/StateBlock'
import { RowSkeleton, Skeleton } from '../components/Skeleton'

const CARD_W = 'w-[148px] sm:w-[168px] md:w-[188px] lg:w-[212px] xl:w-[232px]'

function Section({ title, items, action }: { title: string; items: DiscoverItem[]; action?: ReactNode }) {
  return (
    <section>
      <div className="mb-1 flex items-center justify-between gap-3">
        <h2 className="section-title">{title}</h2>
        {action}
      </div>
      <Rail className="-mx-5 px-5 sm:-mx-8 sm:px-8 lg:-mx-10 lg:px-10" label={title}>
        {items.map((it) => (
          <div key={it.bgm} className={`shrink-0 ${CARD_W}`}>
            <BgmCard item={it} overlay={it.relation || undefined} />
          </div>
        ))}
      </Rail>
    </section>
  )
}

export default function DiscoverPage() {
  const location = useLocation()
  const [data, setData] = useState<DiscoverResponse | null>(() => peekDiscover())
  const [loading, setLoading] = useState(!peekDiscover())
  const [error, setError] = useState('')
  const [reloadKey, setReloadKey] = useState(0)
  // 当前 Hero 图片主色的深色版：整页（含向下滚动后的卡片带）都铺这层底色
  const [tint, setTint] = useState<Tint>(BASE_TINT)

  useEffect(() => {
    let alive = true
    setError('')
    fetchDiscover()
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
        {/* 移动端骨架 */}
        <div className="md:hidden">
          <Skeleton className="h-[50vh] min-h-[340px] max-h-[460px] w-full rounded-none" />
        </div>
        {/* 桌面端骨架（原样） */}
        <div className="hidden px-5 pt-5 sm:px-8 md:block lg:px-10">
          <Skeleton className="h-[30rem] w-full rounded-2xl" />
        </div>
        <div className="mx-auto mt-6 max-w-[1600px] space-y-8 px-5 sm:px-8 md:mt-8 lg:px-10">
          {[0, 1].map((i) => (
            <div key={i}>
              <Skeleton className="mb-3 h-6 w-32" />
              <RowSkeleton />
            </div>
          ))}
        </div>
      </div>
    )
  }

  if (error && !data) {
    return (
      <div className="flex min-h-[70vh] items-center justify-center">
        <StateBlock
          kind="error"
          title="没能加载发现页"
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

  const hero = data?.hero || []
  const rails = [
    { title: '今日放送', items: data?.today || [] },
    { title: '本季新番', items: data?.season || [] },
    { title: '高分榜', items: data?.top || [] },
    { title: '关联推荐', items: data?.related || [] },
  ].filter((r) => r.items.length > 0)
  const empty = !hero.length && !rails.length

  return (
    <div
      className="min-h-[100dvh] pb-24 transition-colors duration-[1000ms] ease-out md:-ml-[68px] md:pl-[68px]"
      style={{ backgroundColor: tint.css }}
    >
      {hero.length > 0 && <HeroCarousel key={location.key} items={hero} onTint={setTint} />}
      <div className="relative z-10 mx-auto max-w-[1600px] px-5 sm:px-8 lg:px-10">
        {empty ? (
          <StateBlock
            kind="empty"
            title="还没有可展示的番剧"
            desc="采集器跑完一轮后这里会出内容，通常几分钟内完成。"
            action={
              <button className="btn-secondary btn-sm" onClick={() => setReloadKey((v) => v + 1)}>
                重新加载
              </button>
            }
          />
        ) : (
          <div className={`space-y-6 ${hero.length ? 'pt-2' : 'pt-7'}`}>
            {rails.map((r) => (
              <Section
                key={r.title}
                title={r.title}
                items={r.items}
                action={
                  r.title === '今日放送' ? (
                    <Link
                      to="/calendar"
                      className="-my-2 inline-flex min-h-[44px] shrink-0 items-center gap-1 px-1 text-[12.5px] text-fg-3 transition-colors hover:text-fg-1"
                    >
                      放送日历
                      <svg
                        viewBox="0 0 24 24"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="1.8"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                        className="h-3.5 w-3.5"
                        aria-hidden="true"
                      >
                        <path d="m9 6 6 6-6 6" />
                      </svg>
                    </Link>
                  ) : undefined
                }
              />
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
