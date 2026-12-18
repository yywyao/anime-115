import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import { useToast } from '../App'
import ConfirmDialog from './ConfirmDialog'
import HelpTip from './HelpTip'

interface CacheStatus {
  used_bytes: number
  limit_bytes: number
  limit_mb: number
  files: number
  negatives: number
  last_cleanup_at?: number | null
}

function fmtBytes(n: number): string {
  if (!Number.isFinite(n) || n <= 0) return '0 MB'
  if (n >= 1024 * 1024 * 1024) return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`
  return `${(n / (1024 * 1024)).toFixed(1)} MB`
}

function fmtTime(ts?: number | null): string {
  if (!ts) return '尚未清理'
  try {
    return new Date(ts * 1000).toLocaleString()
  } catch {
    return '—'
  }
}

export default function PosterCacheCard() {
  const toast = useToast()
  const [status, setStatus] = useState<CacheStatus | null>(null)
  const [limitInput, setLimitInput] = useState('512')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [cleaning, setCleaning] = useState(false)
  const [confirmAll, setConfirmAll] = useState(false)

  const applyStatus = useCallback((next: any) => {
    const st = next?.status || next
    if (!st || typeof st.used_bytes !== 'number') return
    setStatus(st)
    setLimitInput(String(st.limit_mb ?? 0))
  }, [])

  const load = useCallback(async () => {
    try {
      applyStatus(await api.posterCacheStatus())
    } catch (e: any) {
      toast.push(e?.message || '读取封面缓存状态失败', 'err')
    } finally {
      setLoading(false)
    }
  }, [applyStatus, toast])

  useEffect(() => {
    load()
  }, [load])

  const saveLimit = async () => {
    const raw = limitInput.trim()
    if (!/^\d+$/.test(raw)) {
      toast.push('缓存上限需为整数（MB），0 表示不限制', 'err')
      return
    }
    const mb = Number(raw)
    if (mb !== 0 && (mb < 64 || mb > 20480)) {
      toast.push('缓存上限需为 0 或 64-20480 MB', 'err')
      return
    }
    setSaving(true)
    try {
      const res = await api.setPosterCacheLimit(mb)
      applyStatus(res)
      toast.push('封面缓存上限已保存', 'ok')
    } catch (e: any) {
      toast.push(e?.message || '保存缓存上限失败', 'err')
    } finally {
      setSaving(false)
    }
  }

  const cleanup = async (mode: 'lru' | 'all') => {
    setCleaning(true)
    try {
      const res = await api.cleanupPosterCache(mode)
      applyStatus(res.status)
      toast.push(mode === 'all' ? `已清空缓存，释放 ${fmtBytes(res.freed_bytes || 0)}` : `已清理 ${res.removed || 0} 个文件`, 'ok')
    } catch (e: any) {
      toast.push(e?.message || '清理缓存失败', 'err')
    } finally {
      setCleaning(false)
      setConfirmAll(false)
    }
  }

  const unlimited = (status?.limit_mb ?? 512) === 0
  const overLimit = !!status && !unlimited && status.used_bytes > status.limit_bytes

  return (
    <section className="card mb-4">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-1">
          <h2 className="section-title">封面缓存</h2>
          <HelpTip topic="posterCache" />
        </div>
        <span className={`text-[11px] ${overLimit ? 'text-state-warn' : 'text-fg-4'}`}>
          {loading ? '读取中…' : overLimit ? '已超出上限，请清理或调高上限' : '自动按最久未使用清理'}
        </span>
      </div>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <div className="rounded-xl bg-bg-2 px-3 py-2.5">
          <div className="text-[11px] text-fg-4">已用空间</div>
          <div className="mt-1 text-sm font-semibold text-fg-1">{status ? fmtBytes(status.used_bytes) : '—'}</div>
        </div>
        <div className="rounded-xl bg-bg-2 px-3 py-2.5">
          <div className="text-[11px] text-fg-4">当前上限</div>
          <div className="mt-1 text-sm font-semibold text-fg-1">{status ? (unlimited ? '不限制' : `${status.limit_mb} MB`) : '—'}</div>
        </div>
        <div className="rounded-xl bg-bg-2 px-3 py-2.5">
          <div className="text-[11px] text-fg-4">缓存文件</div>
          <div className="mt-1 text-sm font-semibold text-fg-1">
            {status ? `${status.files} 张` : '—'}
            {status && status.negatives > 0 ? <span className="ml-1 text-[11px] font-normal text-fg-4">（失败缓存 {status.negatives}）</span> : null}
          </div>
        </div>
        <div className="rounded-xl bg-bg-2 px-3 py-2.5">
          <div className="text-[11px] text-fg-4">上次清理</div>
          <div className="mt-1 truncate text-xs font-medium text-fg-2" title={fmtTime(status?.last_cleanup_at)}>
            {fmtTime(status?.last_cleanup_at)}
          </div>
        </div>
      </div>
      <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-[1fr_auto_auto_auto] sm:items-end">
        <div>
          <label className="label" htmlFor="set-poster-cache-limit">
            空间上限（MB，0 表示不限制，64-20480）
          </label>
          <input
            id="set-poster-cache-limit"
            type="number"
            min={0}
            max={20480}
            step={1}
            className="input"
            value={limitInput}
            onChange={(e) => setLimitInput(e.target.value)}
            placeholder="512"
          />
        </div>
        <button className="btn-primary min-h-[40px]" disabled={saving || loading} onClick={saveLimit}>
          {saving ? '保存中…' : '保存上限'}
        </button>
        <button className="btn-secondary min-h-[40px]" disabled={cleaning || loading} onClick={() => cleanup('lru')}>
          {cleaning ? '清理中…' : '立即清理'}
        </button>
        <button className="btn-ghost min-h-[40px] text-state-danger" disabled={cleaning || loading} onClick={() => setConfirmAll(true)}>
          清空缓存
        </button>
      </div>
      <p className="mt-3 text-[11.5px] leading-5 text-fg-3">
        保存上限后立即生效；下载新封面时若超过上限，会自动按最久未使用淘汰到 80%；服务每天及启动后也会自动清理过期失败缓存与临时文件。清空缓存只会删除可重新下载的封面图片，不会影响收藏、订阅与元数据。
      </p>
      <ConfirmDialog
        open={confirmAll}
        title="清空封面缓存？"
        desc="将删除全部本地缓存的封面图片与失败记录，之后首次访问会重新向图片来源拉取。"
        confirmText="清空缓存"
        busy={cleaning}
        onConfirm={() => cleanup('all')}
        onCancel={() => setConfirmAll(false)}
      />
    </section>
  )
}
