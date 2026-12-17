import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api, posterSrc } from '../api'
import { useToast } from '../App'
import type { PluginStatus, QueueEntry, Subscription, SubscriptionEpisodes } from '../types'
import Modal from '../components/Modal'
import ConfirmDialog from '../components/ConfirmDialog'
import StateBlock from '../components/StateBlock'

function relTime(iso?: string | null) {
  if (!iso) return '—'
  const t = new Date(iso.replace(' ', 'T')).getTime()
  if (Number.isNaN(t)) return iso
  const s = Math.max(0, Math.round((Date.now() - t) / 1000))
  if (s < 60) return `${s} 秒前`
  if (s < 3600) return `${Math.round(s / 60)} 分钟前`
  if (s < 86400) return `${Math.round(s / 3600)} 小时前`
  return `${Math.round(s / 86400)} 天前`
}

function letter(title?: string) {
  return (title || '?').trim().slice(0, 1).toUpperCase()
}

export default function SeriesPage() {
  const { id = '' } = useParams()
  const nav = useNavigate()
  const toast = useToast()
  const [subs, setSubs] = useState<Subscription[]>([])
  const [detail, setDetail] = useState<SubscriptionEpisodes | null>(null)
  const [status, setStatus] = useState<PluginStatus | null>(null)
  const [busy, setBusy] = useState('')
  const [editing, setEditing] = useState(false)
  const [limit, setLimit] = useState(3)
  const [season, setSeason] = useState(1)
  const [loaded, setLoaded] = useState(false)
  const [dropOpen, setDropOpen] = useState(false)

  const load = useCallback(() => {
    api
      .subscriptions()
      .then((r) => setSubs(r?.items || []))
      .catch(() => {})
    api
      .subscriptionEpisodes(id)
      .then((r) => {
        setDetail(r)
        setLimit(r.limit || 3)
        setSeason(r.season || 1)
        setLoaded(true)
      })
      .catch(() => setLoaded(true))
    api.status().then(setStatus).catch(() => {})
  }, [id])

  useEffect(() => {
    load()
  }, [load])

  const sub = useMemo(() => subs.find((s) => s.id === id), [subs, id])
  const series = sub?.series || detail?.series || ''
  const seasonNo = sub?.season ?? detail?.season ?? 1
  const episodes = detail?.episodes || []
  const maxEp = Math.max(12, ...episodes, 0)

  const tasks: QueueEntry[] = useMemo(() => {
    const all = [...(status?.pending || []), ...(status?.history || [])]
    return all.filter((t) => t.series === series).slice(0, 8)
  }, [status, series])

  async function check() {
    setBusy('check')
    try {
      const r = await api.checkSubscriptions(id)
      if (r.submitted > 0) toast.push(`检查完成，新转存 ${r.submitted} 集`, 'ok')
      else if (r.items?.[0]?.error) toast.push(r.items[0].error, 'err')
      else toast.push('检查完成，暂时没有新集', 'info')
      load()
    } catch (e: any) {
      toast.push(e?.message || '检查失败', 'err')
    } finally {
      setBusy('')
    }
  }

  async function toggle() {
    if (!sub) return
    setBusy('toggle')
    try {
      await api.updateSubscription({ id, enabled: !sub.enabled })
      toast.push(sub.enabled ? '已暂停追新' : '已恢复追新', 'ok')
      load()
    } catch (e: any) {
      toast.push(e?.message || '操作失败', 'err')
    } finally {
      setBusy('')
    }
  }

  async function saveEdit() {
    setBusy('save')
    try {
      await api.updateSubscription({ id, limit, season })
      toast.push('订阅已更新', 'ok')
      setEditing(false)
      load()
    } catch (e: any) {
      toast.push(e?.message || '保存失败', 'err')
    } finally {
      setBusy('')
    }
  }

  async function remove() {
    setBusy('remove')
    try {
      await api.removeSubscription(id)
      toast.push('订阅已移除', 'ok')
      setDropOpen(false)
      nav('/rss', { replace: true })
    } catch (e: any) {
      toast.push(e?.message || '移除失败', 'err')
    } finally {
      setBusy('')
    }
  }

  return (
    <div className="page-shell">
      <section className="relative overflow-hidden">
        <div className="absolute inset-0 bg-[radial-gradient(620px_320px_at_28%_0%,rgba(97,82,223,0.22),transparent_72%)]" />
        <div className="pointer-events-none absolute inset-x-0 bottom-0 h-24 bg-gradient-to-b from-transparent to-surface-0" />

        <div className="relative pt-6">
          <button
            onClick={() => nav(-1)}
            className="mb-5 inline-flex items-center gap-1.5 text-[13px] text-fg-3 transition-colors hover:text-fg-1"
          >
            <svg
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.9"
              strokeLinecap="round"
              className="h-4 w-4"
              aria-hidden="true"
            >
              <path d="m15 18-6-6 6-6" />
            </svg>
            返回
          </button>

          <div className="flex items-end gap-5">
            <div className="shimmer relative h-[120px] w-[80px] shrink-0 overflow-hidden rounded-lg bg-surface-3">
              <div className="absolute inset-0 grid place-items-center bg-gradient-to-br from-brand-700/40 via-[#151515] to-[#0d0d0d] text-2xl font-medium text-brand-200/50">
                {letter(series)}
              </div>
              {sub?.poster && (
                <img
                  src={posterSrc(sub.poster, 342)}
                  alt=""
                  className="absolute inset-0 h-full w-full object-cover transition-opacity duration-300"
                  style={{ opacity: 0 }}
                  onLoad={(e) => ((e.currentTarget as HTMLImageElement).style.opacity = '1')}
                  onError={(e) => {
                    ;(e.currentTarget as HTMLImageElement).style.display = 'none'
                  }}
                />
              )}
            </div>
            <div className="min-w-0">
              <h1 className="truncate text-[19px] font-bold leading-tight tracking-tight text-fg-1 sm:text-[26px]">
                {series || (loaded ? '订阅不存在' : '加载中…')}
              </h1>
              <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px] text-fg-2">
                <span className={`text-[12px] ${sub?.enabled === false ? 'text-fg-4' : 'text-state-ok'}`}>
                  {sub?.enabled === false ? '已暂停' : '追新中'}
                </span>
                <span>S{seasonNo}</span>
                <span className="divider-dot" />
                <span>已转存 {episodes.length} 集</span>
                <span className="divider-dot" />
                <span>最近检查 {relTime(detail?.last_check)}</span>
              </div>

              <div className="mt-4 flex flex-wrap items-center gap-2">
                <button onClick={check} disabled={!!busy} className="btn-primary">
                  {busy === 'check' ? '检查中…' : '立即检查'}
                </button>
                <button onClick={toggle} disabled={!!busy || !sub} className="btn-secondary">
                  {sub?.enabled === false ? '恢复追新' : '暂停追新'}
                </button>
                <button onClick={() => setEditing(true)} className="btn-secondary">
                  编辑订阅
                </button>
                <button onClick={() => setDropOpen(true)} disabled={!!busy} className="btn-danger">
                  移除
                </button>
              </div>
            </div>
          </div>
        </div>
      </section>

      <div className="mt-8">
        {detail?.last_error && (
          <div className="mb-6 rounded-xl bg-state-warn/10 px-4 py-3 text-[12.5px] leading-5 text-state-warn">
            上次异常：{detail.last_error}
          </div>
        )}

        <section className="mb-9">
          <h2 className="section-title mb-3">
            已转存的集
            <span className="ml-2 text-[13px] font-normal text-fg-4">{episodes.length}</span>
          </h2>
          <div className="flex flex-wrap gap-2">
            {Array.from({ length: maxEp }).map((_, i) => {
              const ep = i + 1
              const has = episodes.includes(ep)
              return (
                <div
                  key={ep}
                  className={`grid h-9 min-w-[42px] place-items-center rounded-md px-2 text-[12.5px] tabular-nums ${
                    has ? 'bg-surface-4 text-fg-1' : 'bg-surface-1 text-fg-4'
                  }`}
                  title={has ? `${ep} 已转存到 115` : `${ep} 还没有转存`}
                >
                  {ep}
                </div>
              )
            })}
          </div>
          {episodes.length === 0 && (
            <div className="mt-3 text-[13px] text-fg-3">还没有转存记录，点「立即检查」把最新集拉下来。</div>
          )}
        </section>

        <section className="mb-9">
          <h2 className="section-title mb-3">订阅来源</h2>
          <div className="card !p-4">
            <div className="break-all font-mono text-[11.5px] leading-5 text-fg-3">{sub?.rss_url || '—'}</div>
            <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11.5px] text-fg-4">
              <span>每轮最多转存 {sub?.limit ?? limit} 集</span>
              <span>最近提交 {relTime(detail?.last_submit)}</span>
              <span>累计 {detail?.total ?? sub?.total ?? 0}</span>
            </div>
          </div>
        </section>

        <section>
          <h2 className="section-title mb-3">
            相关任务
            <span className="ml-2 text-[13px] font-normal text-fg-4">{tasks.length}</span>
          </h2>
          {tasks.length === 0 ? (
            <StateBlock kind="empty" title="这段时间还没有这个番的任务" className="!py-10" />
          ) : (
            <div className="flex flex-col gap-2">
              {tasks.map((t, i) => (
                <div key={t.tid || i} className="list-row px-4 py-3">
                  <div className="truncate text-[13px] text-fg-2">{t.title}</div>
                  <div className="mt-1 truncate text-[11px] text-fg-4">
                    {t.state || '处理中'} · {t.created || ''}
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>

      <Modal
        open={editing}
        onClose={() => setEditing(false)}
        title="编辑订阅"
        footer={
          <>
            <button className="btn-ghost" onClick={() => setEditing(false)}>
              取消
            </button>
            <button className="btn-primary min-w-[96px]" disabled={busy === 'save'} onClick={saveEdit}>
              {busy === 'save' ? '保存中…' : '保存'}
            </button>
          </>
        }
      >
        <div className="grid grid-cols-2 gap-4">
          <div>
            <label className="label" htmlFor="series-limit">
              每轮最多转存
            </label>
            <input
              id="series-limit"
              className="input"
              type="number"
              min={1}
              max={30}
              value={limit}
              onChange={(e) => setLimit(Math.max(1, Math.min(30, Number(e.target.value) || 1)))}
            />
            <p className="mt-1.5 text-[11px] text-fg-4">1–30 集，合集只算一次提交。</p>
          </div>
          <div>
            <label className="label" htmlFor="series-season">
              季度
            </label>
            <input
              id="series-season"
              className="input"
              type="number"
              min={0}
              value={season}
              onChange={(e) => setSeason(Math.max(0, Number(e.target.value) || 1))}
            />
            <p className="mt-1.5 text-[11px] text-fg-4">用于拼目录和去重，一般不用改。</p>
          </div>
        </div>
      </Modal>

      <ConfirmDialog
        open={dropOpen}
        title={`移除订阅「${series}」？`}
        desc="已经转存到 115 的文件不会被删除。"
        confirmText="移除"
        busy={busy === 'remove'}
        onConfirm={remove}
        onCancel={() => setDropOpen(false)}
      />
    </div>
  )
}
