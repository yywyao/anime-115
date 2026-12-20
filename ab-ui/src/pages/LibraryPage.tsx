import { useEffect, useMemo, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api } from '../api'
import type { BgmItem, DiscoverItem } from '../types'
import BgmCard from '../components/BgmCard'
import { CardSkeleton } from '../components/Skeleton'
import StateBlock from '../components/StateBlock'
import Icon from '../components/Icon'

const TTL = 10 * 60 * 1000

function cacheKey(kw: string) {
  return `anime115:search:${kw.normalize('NFKC').trim().toLowerCase().replace(/\s+/g, ' ')}`
}

function readCache(kw: string): BgmItem[] | null {
  try {
    const raw = sessionStorage.getItem(cacheKey(kw))
    if (!raw) return null
    const obj = JSON.parse(raw)
    if (obj && obj.t && Date.now() - obj.t < TTL && Array.isArray(obj.items)) return obj.items as BgmItem[]
  } catch {
    /* ignore */
  }
  return null
}

function toCard(it: BgmItem): DiscoverItem {
  return {
    bgm: Number(it.bgm),
    name: it.name,
    name_cn: it.name_cn,
    date: it.date,
    score: it.score,
    ratings: it.ratings,
    eps: it.eps,
    poster: it.poster,
    summary: it.summary,
  }
}

const SUGGEST = ['葬送的芙莉莲', '我推的孩子', '败犬女主太多了', '地狱乐', '咒术回战']

export default function LibraryPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const initialQ = (searchParams.get('q') || '').trim()
  const [initialCached] = useState(() => initialQ ? readCache(initialQ) : null)
  const [q, setQ] = useState(initialQ)
  const [items, setItems] = useState<BgmItem[]>(() => initialCached || [])
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState(Boolean(initialCached))
  const [err, setErr] = useState('')
  const inputRef = useRef<HTMLInputElement>(null)
  const abortRef = useRef<AbortController | null>(null)
  const seqRef = useRef(0)
  const debounceRef = useRef<number | null>(null)
  const composing = useRef(false)
  const cards = useMemo(() => items.map(toCard), [items])

  function syncUrlQuery(kw: string) {
    const next = new URLSearchParams(searchParams)
    const val = kw.trim()
    if (val) next.set('q', val)
    else next.delete('q')
    if (next.toString() !== searchParams.toString()) setSearchParams(next, { replace: true })
  }

  function cancelPending() {
    if (debounceRef.current !== null) {
      window.clearTimeout(debounceRef.current)
      debounceRef.current = null
    }
    abortRef.current?.abort()
    abortRef.current = null
    seqRef.current += 1
  }

  useEffect(() => {
    return () => {
      if (debounceRef.current !== null) window.clearTimeout(debounceRef.current)
      abortRef.current?.abort()
    }
  }, [])

  // 从详情页返回或刷新带 ?q= 的地址时，恢复搜索词并重新呈现结果（命中会话缓存时同步渲染）
  useEffect(() => {
    if (!initialQ) return
    if (!initialCached) run(initialQ)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  async function run(kwArg?: string) {
    const kw = (kwArg ?? q).trim()
    if (!kw) {
      inputRef.current?.focus()
      return
    }
    if (debounceRef.current !== null) {
      window.clearTimeout(debounceRef.current)
      debounceRef.current = null
    }
    abortRef.current?.abort()
    const seq = ++seqRef.current
    setQ(kw)
    syncUrlQuery(kw)
    setErr('')
    const cached = readCache(kw)
    if (cached) {
      setItems(cached)
      setDone(true)
      setBusy(false)
      return
    }
    const ctrl = new AbortController()
    abortRef.current = ctrl
    setBusy(true)
    try {
      const r = await api.searchBgm(kw, ctrl.signal)
      if (seq !== seqRef.current) return
      const list = r.items || []
      setItems(list)
      try {
        sessionStorage.setItem(cacheKey(kw), JSON.stringify({ t: Date.now(), items: list }))
      } catch {
        /* ignore */
      }
      setDone(true)
    } catch (e: any) {
      if (seq !== seqRef.current || e?.name === 'AbortError') return
      setItems([])
      setDone(true)
      setErr(e?.message || '搜索失败，请稍后重试')
    } finally {
      if (seq === seqRef.current) setBusy(false)
    }
  }

  function onQueryChange(value: string) {
    setQ(value)
    cancelPending()
    setBusy(false)
    setErr('')
    if (composing.current) return
    const kw = value.trim()
    if (!kw) {
      cancelPending()
      syncUrlQuery('')
      setBusy(false)
      setDone(false)
      setItems([])
      setErr('')
      return
    }
    debounceRef.current = window.setTimeout(() => {
      debounceRef.current = null
      run(value)
    }, 280)
  }

  return (
    <div className="pb-24">
      <header className="page-sticky-head">
        <div className="page-sticky-inner">
          <div className="flex items-baseline justify-between gap-3">
            <h1 className="page-title">搜索</h1>
            <span className="text-xs tabular-nums text-fg-3" role="status">
              {done && !busy && !err && items.length > 0 && initialQ === q.trim() ? `找到 ${items.length} 部番剧` : ''}
            </span>
          </div>
          <div className="pill-input mt-3">
            <Icon name="search" size={18} className="text-fg-4" />
            <input
              ref={inputRef}
              value={q}
              onChange={(e) => onQueryChange(e.target.value)}
              onCompositionStart={() => { composing.current = true; cancelPending() }}
              onCompositionEnd={(e) => { composing.current = false; onQueryChange(e.currentTarget.value) }}
              enterKeyHint="search"
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.nativeEvent.isComposing && !composing.current) run()
              }}
              placeholder="输入中文名或日文名"
              aria-label="搜索番剧"
              className="min-w-0 flex-1 bg-transparent text-[15px] text-fg-1 outline-none placeholder:text-fg-4"
            />
            {q && (
              <button
                onClick={() => {
                  cancelPending()
                  syncUrlQuery('')
                  setQ('')
                  setDone(false)
                  setItems([])
                  setErr('')
                  setBusy(false)
                  inputRef.current?.focus()
                }}
                className="grid h-10 w-10 shrink-0 place-items-center rounded-full text-fg-3 transition-colors hover:bg-surface-4 hover:text-fg-1"
                aria-label="清空搜索词"
              >
                <Icon name="close" size={14} />
              </button>
            )}
            <button
              onClick={() => run()}
              disabled={busy || !q.trim()}
              className="btn-primary btn-sm shrink-0"
            >
              {busy ? '搜索中…' : '搜索'}
            </button>
          </div>
        </div>
      </header>

      <div className="page-body">
        {/* 初始态：进入页面不再是整屏空白 */}
        {!done && !busy && (
          <div className="pt-10">
            <StateBlock
              kind="empty"
              title="搜索日本动画"
              desc="输入片名即可搜索，也可以试试下方的关键词。"
            />
            <div className="mt-1 flex flex-wrap items-center justify-center gap-2">
              {SUGGEST.map((s) => (
                <button key={s} onClick={() => run(s)} className="filter-chip bg-surface-2 hover:bg-surface-3">
                  {s}
                </button>
              ))}
            </div>
          </div>
        )}

        {err && (
          <StateBlock
            kind="error"
            title="搜索没成功"
            desc={err}
            action={
              <button className="btn-secondary btn-sm" onClick={() => run()}>
                重试
              </button>
            }
          />
        )}

        {done && !err && items.length === 0 && !busy && (
          <StateBlock
            kind="empty"
            title={`没有找到「${q}」`}
            desc="试试更短的关键词，或换用日文原名。只收录日漫，非日漫内容不会出现在结果里。"
            action={
              <button
                className="btn-secondary btn-sm"
                onClick={() => {
                  cancelPending()
                  syncUrlQuery('')
                  setQ('')
                  setDone(false)
                  setItems([])
                  setErr('')
                  setBusy(false)
                  inputRef.current?.focus()
                }}
              >
                重新搜索
              </button>
            }
          />
        )}

        <div aria-busy={busy} className="grid grid-cols-2 gap-x-4 gap-y-6 sm:grid-cols-3 sm:gap-x-5 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6">
          {busy && !items.length && Array.from({ length: 10 }).map((_, i) => <CardSkeleton key={`sk-${i}`} />)}
          {cards.map((it) => (
            <BgmCard key={it.bgm} item={it} />
          ))}
        </div>
      </div>
    </div>
  )
}
