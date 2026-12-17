import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import type { BgmItem, DiscoverItem } from '../types'
import BgmCard from '../components/BgmCard'
import { CardSkeleton } from '../components/Skeleton'
import StateBlock from '../components/StateBlock'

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
    poster: it.poster,
    summary: it.summary,
  }
}

const SUGGEST = ['葬送的芙莉莲', '我推的孩子', '败犬女主太多了', '地狱乐', '咒术回战']

export default function LibraryPage() {
  const [q, setQ] = useState('')
  const [items, setItems] = useState<BgmItem[]>([])
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState(false)
  const [err, setErr] = useState('')
  const inputRef = useRef<HTMLInputElement>(null)
  const abortRef = useRef<AbortController | null>(null)
  const seqRef = useRef(0)
  const debounceRef = useRef<number | null>(null)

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
    if (debounceRef.current !== null) window.clearTimeout(debounceRef.current)
    const kw = value.trim()
    if (!kw) {
      cancelPending()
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
      <header className="sticky top-0 z-sticky bg-surface-0/90 px-5 pb-3 pt-[calc(1.5rem+env(safe-area-inset-top))] backdrop-blur-xl sm:px-8 md:pt-6 lg:px-10">
        <div className="mx-auto w-full max-w-[1600px]">
          <h1 className="page-title">搜索</h1>
          <div className="pill-input mt-3">
            <svg
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.9"
              strokeLinecap="round"
              className="h-[18px] w-[18px] shrink-0 text-fg-4"
              aria-hidden="true"
            >
              <circle cx="11" cy="11" r="7" />
              <path d="m20 20-3.6-3.6" />
            </svg>
            <input
              ref={inputRef}
              value={q}
              onChange={(e) => onQueryChange(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') run()
              }}
              placeholder="番剧名"
              aria-label="搜索番剧"
              className="min-w-0 flex-1 bg-transparent text-[15px] text-fg-1 outline-none placeholder:text-fg-4"
            />
            {q && (
              <button
                onClick={() => {
                  cancelPending()
                  setQ('')
                  setDone(false)
                  setItems([])
                  setErr('')
                  setBusy(false)
                  inputRef.current?.focus()
                }}
                className="grid h-6 w-6 shrink-0 place-items-center rounded-full text-fg-4 transition-colors hover:bg-surface-4 hover:text-fg-1"
                aria-label="清空搜索词"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" className="h-3.5 w-3.5">
                  <path d="M18 6 6 18M6 6l12 12" />
                </svg>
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

      <div className="mx-auto max-w-[1600px] px-5 pt-5 sm:px-8 lg:px-10">
        {/* 初始态：进入页面不再是整屏空白 */}
        {!done && !busy && (
          <div className="pt-10">
            <StateBlock
              kind="empty"
              title="搜点什么"
              desc="输入番剧的中文或日文名，回车或点搜索。只收录日漫，结果按相关度排序。"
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

        <div className="grid grid-cols-2 gap-x-4 gap-y-8 sm:grid-cols-3 sm:gap-x-5 md:grid-cols-4 lg:grid-cols-5">
          {busy && !items.length && Array.from({ length: 10 }).map((_, i) => <CardSkeleton key={`sk-${i}`} />)}
          {items.map((it) => (
            <BgmCard key={it.bgm} item={toCard(it)} />
          ))}
        </div>
      </div>
    </div>
  )
}
