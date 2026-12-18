import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, artSrc } from '../api'
import { fetchCollections, patchCollectionsCache, peekCollections } from '../collectionCache'
import { useToast } from '../App'
import HelpTip from '../components/HelpTip'
import { CardSkeleton } from '../components/Skeleton'
import StateBlock from '../components/StateBlock'
import type { CollectionItem } from '../types'

const TABS: { key: string; type: number | null; label: string }[] = [
  { key: 'all', type: null, label: '全部' },
  { key: '1', type: 1, label: '想看' },
  { key: '3', type: 3, label: '在看' },
  { key: '2', type: 2, label: '看过' },
  { key: '4', type: 4, label: '搁置' },
  { key: '5', type: 5, label: '抛弃' },
]

const PAGE_SIZE = 48

const STATUS_NAMES: Record<number, string> = { 1: '想看', 2: '看过', 3: '在看', 4: '搁置', 5: '抛弃' }

type SortKey = 'recent' | 'rate' | 'title'

/** 跨路由保留筛选、分页与滚动位置；配合 collectionCache 让详情页返回时无感恢复 */
const viewState: { tab: string; query: string; sort: SortKey; page: number; scrollTop: number } = {
  tab: 'all',
  query: '',
  sort: 'recent',
  page: 1,
  scrollTop: 0,
}

const loadedPosters = new Set<string>()

const ACTION_NAMES: Record<string, string> = {
  scope: '加入追番范围',
  subscribe: '自动追番',
  pause: '暂停订阅',
  stop: '停止追新',
  drop: '弃番',
}

function titleOf(it: CollectionItem) {
  return it.name_cn || it.title || `#${it.bgm}`
}

function CollectionCard({
  item,
  busy,
  onPatch,
}: {
  item: CollectionItem
  busy: boolean
  onPatch: (bgm: number, patch: { type?: number; rate?: number }) => void
}) {
  const nav = useNavigate()
  const title = titleOf(item)
  const poster = artSrc(item.poster, 342)
  const [loaded, setLoaded] = useState(() => Boolean(poster && loadedPosters.has(poster)))

  return (
    <div className="group/card">
      <div
        role="button"
        tabIndex={0}
        onClick={() => nav(`/meta/${item.bgm}`)}
        onKeyDown={(e) => {
          if (e.key === 'Enter') nav(`/meta/${item.bgm}`)
        }}
        aria-label={`${title}，${STATUS_NAMES[item.type] || ''}${item.rate ? `，${item.rate} 分` : ''}`}
        className="block w-full cursor-pointer rounded-[10px] outline-none focus-visible:ring-2 focus-visible:ring-brand-400/70"
      >
        <div className="relative aspect-[6/8] w-full overflow-hidden rounded-[10px] bg-surface-2">
          {!loaded && <div className="shimmer absolute inset-0" />}
          {poster ? (
            <img
              src={poster}
              alt=""
              loading="lazy"
              decoding="async"
              onLoad={() => {
                loadedPosters.add(poster)
                setLoaded(true)
              }}
              className={`absolute inset-0 h-full w-full object-cover transition-[transform,opacity] duration-[400ms] ease-out group-hover/card:scale-[1.04] ${
                loaded ? 'opacity-100' : 'opacity-0 scale-[0.97]'
              }`}
            />
          ) : (
            <div className="absolute inset-0 grid place-items-center bg-gradient-to-br from-brand-900/40 via-[#151515] to-[#0d0d0d] text-2xl font-medium text-brand-300/35">
              {title.slice(0, 1)}
            </div>
          )}
          <div className="pointer-events-none absolute inset-x-0 bottom-0 h-1/2 bg-gradient-to-t from-black/70 to-transparent" />
          <span className="absolute left-2 top-2 rounded-md bg-black/60 px-1.5 py-0.5 text-[10.5px] font-medium leading-3 text-brand-200 backdrop-blur-sm">
            {STATUS_NAMES[item.type] || '未分类'}
          </span>
          {item.rate > 0 && (
            <span className="absolute bottom-2 right-2 rounded-md bg-black/65 px-1.5 py-0.5 text-[11px] font-semibold leading-3 text-amber-300 backdrop-blur-sm">
              ★ {item.rate}
            </span>
          )}
          {item.sync_state === 'pending' && (
            <span className="absolute bottom-2 left-2 rounded-md bg-black/60 px-1.5 py-0.5 text-[10px] leading-3 text-fg-3">
              待同步
            </span>
          )}
        </div>
        <div className="line-clamp-2 min-h-[2.75em] pt-2 text-pretty text-[14px] font-medium leading-snug text-white transition-colors group-hover/card:text-brand-100 lg:text-[15px]">
          {title}
        </div>
      </div>

      <div className="mt-1.5 grid grid-cols-[1fr_auto] gap-1.5" onClick={(e) => e.stopPropagation()}>
        <select
          className="input min-h-[36px] !py-1.5 !text-[12px]"
          aria-label={`修改《${title}》的收藏状态`}
          value={item.type}
          disabled={busy}
          onChange={(e) => onPatch(item.bgm, { type: Number(e.target.value) })}
        >
          {[1, 3, 2, 4, 5].map((t) => (
            <option key={t} value={t}>
              {STATUS_NAMES[t]}
            </option>
          ))}
        </select>
        <select
          className="input min-h-[36px] !w-auto !py-1.5 !text-[12px]"
          aria-label={`修改《${title}》的评分`}
          value={item.rate || 0}
          disabled={busy}
          onChange={(e) => onPatch(item.bgm, { rate: Number(e.target.value) })}
        >
          <option value={0}>未评分</option>
          {Array.from({ length: 10 }, (_, i) => i + 1).map((n) => (
            <option key={n} value={n}>
              {n} 分
            </option>
          ))}
        </select>
      </div>
    </div>
  )
}

export default function CollectionPage() {
  const toast = useToast()
  const [initial] = useState(() => peekCollections(true))
  const [items, setItems] = useState<CollectionItem[]>(() => initial?.items || [])
  const [bound, setBound] = useState<boolean>(() => (initial ? initial.bound !== false : true))
  const [loading, setLoading] = useState(!initial)
  const [err, setErr] = useState('')
  const [tab, setTab] = useState(viewState.tab)
  const [busyBgm, setBusyBgm] = useState<number | null>(null)
  const [query, setQuery] = useState(viewState.query)
  const [sort, setSort] = useState<SortKey>(viewState.sort)
  const [page, setPage] = useState(viewState.page)

  const filterKey = `${tab}\u0000${query}\u0000${sort}`
  const prevFilterKey = useRef(filterKey)
  useEffect(() => {
    if (prevFilterKey.current === filterKey) return
    prevFilterKey.current = filterKey
    setPage(1)
  }, [filterKey])

  useEffect(() => {
    viewState.tab = tab
    viewState.query = query
    viewState.sort = sort
    viewState.page = page
  }, [tab, query, sort, page])

  useEffect(() => {
    const scroller = document.querySelector('main')
    if (!scroller) return
    const onScroll = () => {
      viewState.scrollTop = scroller.scrollTop
    }
    scroller.addEventListener('scroll', onScroll, { passive: true })
    let raf1 = 0
    let raf2 = 0
    raf1 = requestAnimationFrame(() => {
      if (viewState.scrollTop > 0) scroller.scrollTop = viewState.scrollTop
      raf2 = requestAnimationFrame(() => {
        if (viewState.scrollTop > 0) scroller.scrollTop = viewState.scrollTop
      })
    })
    return () => {
      cancelAnimationFrame(raf1)
      cancelAnimationFrame(raf2)
      scroller.removeEventListener('scroll', onScroll)
    }
  }, [])

  const load = useCallback(async (force = false) => {
    setErr('')
    if (force) setLoading(true)
    try {
      const res = await fetchCollections(force)
      setItems(res.items || [])
      setBound(res.bound !== false)
    } catch (e: any) {
      if (force || !peekCollections(true)) setErr(e?.message || '加载收藏失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    load()
  }, [load])

  const counts = useMemo(() => {
    const c: Record<string, number> = { all: items.length, '1': 0, '2': 0, '3': 0, '4': 0, '5': 0 }
    for (const it of items) {
      const k = String(it.type)
      if (k in c) c[k] += 1
    }
    return c
  }, [items])

  const shown = useMemo(() => {
    const cur = TABS.find((t) => t.key === tab)
    let list = cur?.type == null ? items : items.filter((it) => it.type === cur.type)
    const q = query.trim().toLowerCase()
    if (q) {
      list = list.filter((it) => {
        const t = `${titleOf(it)} ${it.title || ''} ${it.bgm}`.toLowerCase()
        return t.includes(q)
      })
    }
    const sorted = [...list]
    if (sort === 'rate') {
      sorted.sort((a, b) => (b.rate || 0) - (a.rate || 0) || titleOf(a).localeCompare(titleOf(b), 'zh-Hans-CN'))
    } else if (sort === 'title') {
      sorted.sort((a, b) => titleOf(a).localeCompare(titleOf(b), 'zh-Hans-CN'))
    } else {
      sorted.sort((a, b) => String(b.changed_at || b.updated_at || '').localeCompare(String(a.changed_at || a.updated_at || '')))
    }
    return sorted
  }, [items, tab, query, sort])

  const pageCount = Math.max(1, Math.ceil(shown.length / PAGE_SIZE))
  const safePage = Math.min(page, pageCount)
  const pageItems = useMemo(
    () => shown.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE),
    [shown, safePage],
  )

  async function patch(bgm: number, p: { type?: number; rate?: number }) {
    if (busyBgm !== null) return
    setBusyBgm(bgm)
    try {
      const res = await api.bangumiSetCollection({ bgm, ...p })
      const nextItem = res.item || null
      setItems((list) => list.map((it) => (it.bgm === bgm ? { ...it, ...nextItem } : it)))
      patchCollectionsCache(bgm, nextItem)
      if (res.push_error) {
        toast.push(`已保存到本地，Bangumi 同步失败：${res.push_error}`, 'err')
      } else if (res.action && res.action.action && res.action.action !== 'none') {
        const a = res.action
        const name = ACTION_NAMES[a.action] || a.action
        if (a.ok) toast.push(`${name}：${a.message || '完成'}`, 'ok')
        else if (a.pending) toast.push(`${name}：${a.message || '已加入待办'}`, 'info')
        else toast.push(`${name}未完成：${a.message || '请到设置页查看'}`, 'err')
      } else if (res.pushed) {
        toast.push('已同步到 Bangumi', 'ok')
      }
    } catch (e: any) {
      toast.push(e?.message || '修改收藏失败', 'err')
    } finally {
      setBusyBgm(null)
    }
  }

  if (!loading && !bound) {
    return (
      <div className="page-shell">
        <header className="page-head">
          <div className="flex items-center gap-1">
            <h1 className="page-title">我的收藏</h1>
            <HelpTip topic="collection" />
          </div>
        </header>
        <StateBlock
          kind="empty"
          title="尚未绑定 Bangumi"
          desc="绑定 Bangumi 账号后，可在这里查看想看、在看、看过、搁置、抛弃五个收藏列表，并修改状态与评分。"
          action={
            <Link to="/settings" className="btn-primary btn-sm">
              前往设置绑定
            </Link>
          }
        />
      </div>
    )
  }

  return (
    <div className="pb-24">
      <header className="page-sticky-head">
        <div className="page-sticky-inner">
          <div className="flex items-center justify-between gap-3">
            <div className="flex items-center gap-1">
              <h1 className="page-title">我的收藏</h1>
              <HelpTip topic="collection" />
            </div>
            <button className="btn-ghost btn-sm" onClick={() => load(true)} disabled={loading}>
              刷新
            </button>
          </div>
          <div className="mt-3 flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
            <div className="no-scrollbar -mx-1 flex gap-1.5 overflow-x-auto px-1 pb-0.5" role="tablist" aria-label="收藏状态">
              {TABS.map((t) => {
                const active = tab === t.key
                return (
                  <button
                    key={t.key}
                    role="tab"
                    aria-selected={active}
                    onClick={() => setTab(t.key)}
                    className={`filter-chip inline-flex shrink-0 items-center gap-1.5 ${
                      active ? 'filter-chip-on' : ''
                    }`}
                  >
                    {t.label}
                    <span className={`text-[11px] tabular-nums ${active ? 'text-black/55' : 'text-fg-4'}`}>
                      {counts[t.key] ?? 0}
                    </span>
                  </button>
                )
              })}
            </div>
            <div className="flex shrink-0 items-center gap-2">
              <input
                type="search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="搜索收藏…"
                aria-label="搜索收藏"
                className="input min-h-[36px] !w-40 !py-1.5 text-xs sm:!w-48"
              />
              <select
                value={sort}
                onChange={(e) => setSort(e.target.value as SortKey)}
                aria-label="收藏排序"
                className="input min-h-[36px] !w-auto !py-1.5 text-xs"
              >
                <option value="recent">最近更新</option>
                <option value="rate">评分最高</option>
                <option value="title">名称</option>
              </select>
            </div>
          </div>
        </div>
      </header>

      <div className="page-body">
        {err && (
          <StateBlock
            kind="error"
            title="收藏列表没加载出来"
            desc={err}
            action={
              <button className="btn-secondary btn-sm" onClick={() => load(true)}>
                重试
              </button>
            }
          />
        )}

        <div className="grid grid-cols-2 gap-x-4 gap-y-7 sm:grid-cols-3 sm:gap-x-5 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6">
          {loading && !items.length && Array.from({ length: 12 }).map((_, i) => <CardSkeleton key={`sk-${i}`} />)}
          {!loading && !err && pageItems.map((it) => (
            <CollectionCard key={it.bgm} item={it} busy={busyBgm === it.bgm} onPatch={patch} />
          ))}
        </div>

        {!loading && !err && shown.length > PAGE_SIZE && (
          <div className="mt-8 flex flex-wrap items-center justify-center gap-3 text-xs text-fg-3">
            <button
              type="button"
              className="btn-ghost btn-sm min-h-[36px]"
              disabled={safePage <= 1}
              onClick={() => setPage((p) => Math.max(1, Math.min(pageCount, p) - 1))}
            >
              上一页
            </button>
            <span className="tabular-nums">
              第 {safePage} / {pageCount} 页 · 共 {shown.length} 条（每页 {PAGE_SIZE} 条）
            </span>
            <button
              type="button"
              className="btn-ghost btn-sm min-h-[36px]"
              disabled={safePage >= pageCount}
              onClick={() => setPage((p) => Math.min(pageCount, Math.min(pageCount, p) + 1))}
            >
              下一页
            </button>
          </div>
        )}

        {!loading && !err && items.length === 0 && (
          <StateBlock
            kind="empty"
            title="还没有收藏"
            desc="在番剧详情页选择「想看 / 在看 / 看过 / 搁置 / 抛弃」即可收藏；已绑定 Bangumi 的话，也可以在设置页点「立即同步」把 Bangumi 上的收藏拉过来。"
            action={
              <Link to="/discover" className="btn-primary btn-sm">
                去发现
              </Link>
            }
          />
        )}

        {!loading && !err && items.length > 0 && shown.length === 0 && (
          <StateBlock
            kind="empty"
            title={query.trim() ? '没有匹配的收藏' : '这个状态下暂时没有收藏'}
            desc={query.trim() ? '换个关键词，或清空搜索后重试。' : '换个状态标签看看，或在番剧详情页修改收藏状态。'}
          />
        )}
      </div>
    </div>
  )
}