import { useEffect, useState } from 'react'
import { api } from '../api'
import { useToast } from '../App'
import type { CollectionItem } from '../types'

const STATUSES: { type: number; label: string }[] = [
  { type: 1, label: '想看' },
  { type: 3, label: '在看' },
  { type: 2, label: '看过' },
  { type: 4, label: '搁置' },
  { type: 5, label: '抛弃' },
]

const ACTION_NAMES: Record<string, string> = {
  scope: '加入追番范围',
  subscribe: '自动追番',
  pause: '暂停订阅',
  stop: '停止追新',
  drop: '弃番',
  resumed: '恢复订阅',
  resumed_dup: '恢复订阅',
  pending: '等待元数据后就绪后自动订阅',
}

const COLLECTION_EVENT = 'anime115:collection-updated'
const CACHE_TTL = 30_000

interface CollectionState {
  bound: boolean
  item: CollectionItem | null
  at: number
}

const cache = new Map<number, CollectionState>()

interface Props {
  bgm: number
  className?: string
  /** full：详情页完整收藏条；compact：桌面卡片悬浮层的单行状态胶囊 */
  variant?: 'full' | 'compact'
}

/** Bangumi 收藏条：五种收藏状态 + 完整形态下的 1–10 评分；未绑定 Bangumi 时不渲染。 */
export default function CollectionBar({ bgm, className = '', variant = 'full' }: Props) {
  const toast = useToast()
  const [bound, setBound] = useState<boolean | null>(null)
  const [item, setItem] = useState<CollectionItem | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [rateOpen, setRateOpen] = useState(false)

  useEffect(() => {
    let alive = true
    setBound(null)
    setItem(null)

    const onUpdated = (ev: Event) => {
      const detail = (ev as CustomEvent<{ bgm: number; bound: boolean; item: CollectionItem | null }>).detail
      if (!detail || detail.bgm !== bgm) return
      setBound(!!detail.bound)
      setItem(detail.item || null)
    }
    window.addEventListener(COLLECTION_EVENT, onUpdated)

    const hit = cache.get(bgm)
    if (hit && Date.now() - hit.at < CACHE_TTL) {
      setBound(hit.bound)
      setItem(hit.item)
    } else {
      api
        .bangumiCollection(bgm)
        .then((res) => {
          if (!alive) return
          const nextBound = !!res.bound
          const nextItem = res.item || null
          if (nextBound) cache.set(bgm, { bound: true, item: nextItem, at: Date.now() })
          setBound(nextBound)
          setItem(nextItem)
        })
        .catch(() => {
          if (alive) setBound(false)
        })
    }

    return () => {
      alive = false
      window.removeEventListener(COLLECTION_EVENT, onUpdated)
    }
  }, [bgm])

  if (bound === null) {
    if (variant === 'compact') {
      return (
        <div className={`flex w-full justify-center ${className}`} aria-hidden="true">
          <div className="shimmer h-7 w-full rounded-full bg-surface-1" />
        </div>
      )
    }
    return null
  }
  if (!bound) return null

  async function apply(patch: { type?: number; rate?: number }, key: string) {
    if (busy) return
    setBusy(key)
    try {
      const res = await api.bangumiSetCollection({ bgm, ...patch })
      const nextItem = res.item || null
      setItem(nextItem)
      cache.set(bgm, { bound: true, item: nextItem, at: Date.now() })
      window.dispatchEvent(
        new CustomEvent(COLLECTION_EVENT, { detail: { bgm, bound: true, item: nextItem } }),
      )
      if (patch.type !== undefined) setRateOpen(false)
      if (patch.type === 0) toast.push('已取消收藏', 'info')
      if (res.push_error) {
        toast.push(`已保存到本地，Bangumi 同步失败：${res.push_error}`, 'err')
      } else if (res.action && res.action.action && res.action.action !== 'none') {
        const a = res.action
        const name = ACTION_NAMES[a.action] || a.action
        if (a.ok) toast.push(`${name}：${a.message || '完成'}`, 'ok')
        else if (a.pending || a.action === 'pending') toast.push(`${name}：${a.message || '已加入待办'}`, 'info')
        else toast.push(`${name}未完成：${a.message || '请到设置页查看'}`, 'err')
      }
    } catch (err: any) {
      toast.push(err?.message || '收藏操作失败', 'err')
    } finally {
      setBusy(null)
    }
  }

  const curType = item?.type || 0
  const curRate = item?.rate || 0

  function pickStatus(type: number) {
    if (busy) return
    // 再次点击当前状态 = 取消收藏；误触可恢复
    apply({ type: curType === type ? 0 : type }, curType === type ? 't0' : `t${type}`)
  }

  if (variant === 'compact') {
    return (
      <div className={`flex w-full justify-center ${className}`} onClick={(e) => e.stopPropagation()}>
        <div
          className="grid w-full grid-cols-5 gap-0.5 rounded-full bg-black/25 p-0.5 backdrop-blur-lg ring-1 ring-white/10"
          role="group"
          aria-label="Bangumi 收藏状态"
        >
          {STATUSES.map((s) => {
            const active = curType === s.type
            return (
              <button
                key={s.type}
                type="button"
                disabled={busy !== null}
                aria-pressed={active}
                title={active ? '再次点击取消收藏' : s.label}
                onClick={(e) => {
                  e.stopPropagation()
                  pickStatus(s.type)
                }}
                className={`inline-flex h-7 min-w-0 items-center justify-center rounded-full px-0 text-[11px] font-medium leading-none transition-colors duration-150 disabled:opacity-60 ${
                  active ? 'bg-brand-500/75 text-white ring-1 ring-white/15' : 'text-fg-2 hover:bg-white/10 hover:text-white'
                }`}
              >
                {busy === `t${s.type}` || (active && busy === 't0') ? '…' : s.label}
              </button>
            )
          })}
        </div>
      </div>
    )
  }

  return (
    <div className={`flex flex-wrap items-center justify-center gap-2 ${className}`}>
      <div
        className="inline-flex items-center gap-0.5 rounded-full bg-black/25 p-1 backdrop-blur-lg ring-1 ring-white/10"
        role="group"
        aria-label="Bangumi 收藏状态"
      >
        {STATUSES.map((s) => {
          const active = curType === s.type
          return (
            <button
              key={s.type}
              type="button"
              disabled={busy !== null}
              aria-pressed={active}
              title={active ? '再次点击取消收藏' : s.label}
              onClick={() => pickStatus(s.type)}
              className={`inline-flex h-8 items-center rounded-full px-3 text-[12.5px] font-medium transition-colors duration-150 disabled:opacity-60 ${
                active ? 'bg-brand-500/75 text-white ring-1 ring-white/15' : 'text-fg-2 hover:bg-white/10 hover:text-white'
              }`}
            >
              {busy === `t${s.type}` || (active && busy === 't0') ? '…' : s.label}
            </button>
          )
        })}
      </div>

      <div className="relative">
        <button
          type="button"
          disabled={busy !== null}
          aria-expanded={rateOpen}
          onClick={() => setRateOpen((v) => !v)}
          className={`inline-flex h-[40px] items-center gap-1.5 rounded-full bg-black/25 px-3.5 text-[12.5px] font-medium backdrop-blur-lg ring-1 ring-white/10 transition-colors duration-150 disabled:opacity-60 ${
            curRate > 0 ? 'text-amber-300' : 'text-fg-2 hover:text-white'
          }`}
        >
          <svg viewBox="0 0 24 24" fill="currentColor" className="h-3.5 w-3.5" aria-hidden="true">
            <path d="M12 2.6l2.9 5.9 6.5.95-4.7 4.6 1.1 6.45L12 17.45 6.2 20.5l1.1-6.45L2.6 9.45l6.5-.95L12 2.6z" />
          </svg>
          {curRate > 0 ? `${curRate} 分` : '评分'}
        </button>

        {rateOpen && (
          <div className="absolute left-1/2 top-full z-30 mt-2 w-[268px] -translate-x-1/2 rounded-2xl bg-[#1b1b1b]/90 p-2 shadow-card ring-1 ring-white/10 backdrop-blur-xl">
            <div className="grid grid-cols-5 gap-1">
              {Array.from({ length: 10 }, (_, i) => i + 1).map((n) => (
                <button
                  key={n}
                  type="button"
                  disabled={busy !== null}
                  onClick={() => {
                    apply({ rate: n }, `r${n}`)
                    setRateOpen(false)
                  }}
                  className={`h-9 rounded-lg text-[12.5px] font-medium transition-colors ${
                    curRate === n ? 'bg-amber-400 text-black' : 'bg-white/5 text-fg-2 hover:bg-white/15 hover:text-white'
                  }`}
                >
                  {n}
                </button>
              ))}
            </div>
            <div className="mt-1.5 flex items-center justify-between px-1 text-[11px] text-fg-4">
              <span>1 最差 · 10 最好</span>
              {curRate > 0 && (
                <button
                  type="button"
                  className="text-fg-3 underline-offset-2 hover:text-white hover:underline"
                  onClick={() => {
                    apply({ rate: 0 }, 'r0')
                    setRateOpen(false)
                  }}
                >
                  清除评分
                </button>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}