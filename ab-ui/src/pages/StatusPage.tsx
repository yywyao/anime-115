import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api'

type SourceRow = {
  requests?: number
  success?: number
  failed?: number
  attempts?: number
  failed_attempts?: number
  retries?: number
  rate_429?: number
  rate_403?: number
  rate_5xx?: number
  cache_hits?: number
  cache_misses?: number
  cache_stale?: number
  cache_negative?: number
  cache_hit_rate?: number
  latency_avg_ms?: number
  latency_p95_ms?: number
  last_success_at?: number
  last_error?: string
  circuit?: { state?: string }
}

type Obs = {
  ok: boolean
  generated_at: number
  version?: string
  network?: { ua?: string; sources?: Record<string, SourceRow>; cache_entries?: number }
  jobs?: {
    total?: number
    done?: number
    failed?: number
    success_rate?: number
    counts?: Record<string, number>
    paused?: { cookie?: boolean; msg?: string; at?: number }
    runs?: Record<string, { last_run?: number; last_success?: number; last_error?: string; last_success_ts?: number }>
  }
  collector?: { ok?: number; errors?: number; scope?: number; exported?: number; initial?: number; polled?: number; refreshed?: number; finished_at?: number; last_run?: number; meta_files?: number }
  system?: {
    cpu?: { cpu_percent?: number; load1?: number; cpu_count?: number }
    memory?: { used_percent?: number; total_bytes?: number; available_bytes?: number; process_rss_bytes?: number }
    disk?: { used_percent?: number; total_bytes?: number; free_bytes?: number; path?: string }
  }
  cache?: { http_entries?: number; http_db_bytes?: number; jobs_db_bytes?: number; poster_bytes?: number; poster_files?: number; rss_bytes?: number; rss_files?: number }
  last_sync?: { collector?: number; jobs_last_done_at?: number; sources?: Record<string, number>; collector_observability?: number }
}

const LABELS: Record<string, string> = {
  bangumi: 'Bangumi',
  bangumi_oauth: 'Bangumi OAuth',
  tmdb: 'TMDB',
  mikan: '蜜柑计划',
  anilist: 'AniList',
  pan115: '115',
  panel: '面板',
  github: 'GitHub',
  image: '图片代理',
  notify: 'Telegram',
  mal: 'MyAnimeList',
  other: '其他',
}

function fmtTime(ts?: number | string) {
  if (!ts) return '—'
  const ms = typeof ts === 'number' ? (ts < 1e12 ? ts * 1000 : ts) : new Date(ts.replace(' ', 'T')).getTime()
  if (!Number.isFinite(ms) || ms <= 0) return '—'
  const d = new Date(ms)
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

function fmtAgo(ts?: number | string) {
  if (!ts) return '—'
  let ms: number
  if (typeof ts === 'number') ms = ts < 1e12 ? ts * 1000 : ts
  else ms = new Date(ts.replace(' ', 'T')).getTime()
  if (!Number.isFinite(ms) || ms <= 0) return '—'
  const s = Math.max(0, Math.round((Date.now() - ms) / 1000))
  if (s < 60) return `${s} 秒前`
  if (s < 3600) return `${Math.round(s / 60)} 分钟前`
  if (s < 86400) return `${Math.round(s / 3600)} 小时前`
  return `${Math.round(s / 86400)} 天前`
}

function fmtBytes(n?: number) {
  const v = Number(n || 0)
  if (!v) return '0 B'
  if (v >= 1024 ** 3) return `${(v / 1024 ** 3).toFixed(2)} GB`
  if (v >= 1024 ** 2) return `${(v / 1024 ** 2).toFixed(1)} MB`
  if (v >= 1024) return `${(v / 1024).toFixed(0)} KB`
  return `${v} B`
}

function MetricCard({ label, value, sub, tone = 'text-fg-1' }: { label: string; value: string; sub?: string; tone?: string }) {
  return (
    <div className="rounded-xl bg-surface-2 px-4 py-3.5">
      <div className="text-[11.5px] text-fg-4">{label}</div>
      <div className={`mt-1.5 truncate text-[21px] font-semibold tabular-nums ${tone}`}>{value}</div>
      {sub ? <div className="mt-1 truncate text-[11px] text-fg-4">{sub}</div> : null}
    </div>
  )
}

function CircuitBadge({ state }: { state?: string }) {
  const s = state || 'closed'
  const cls =
    s === 'open'
      ? 'bg-state-err/15 text-state-err'
      : s === 'half_open'
        ? 'bg-state-warn/15 text-state-warn'
        : 'bg-state-ok/12 text-state-ok'
  const text = s === 'open' ? '熔断' : s === 'half_open' ? '半开探测' : '正常'
  return <span className={`inline-flex rounded-md px-1.5 py-0.5 text-[10.5px] ${cls}`}>{text}</span>
}

export default function StatusPage() {
  const [data, setData] = useState<Obs | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [auto, setAuto] = useState(true)
  const loadedAt = useRef(0)

  const load = useCallback(() => {
    api
      .observability()
      .then((r) => {
        setData(r)
        setError('')
        loadedAt.current = Date.now()
      })
      .catch((e: any) => setError(e?.message || '状态读取失败'))
      .finally(() => setLoading(false))
  }, [])

  useEffect(() => {
    load()
  }, [load])

  useEffect(() => {
    if (!auto) return
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') load()
    }, 12000)
    const onVisible = () => {
      if (document.visibilityState === 'visible' && Date.now() - loadedAt.current > 15000) load()
    }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [auto, load])

  const sources = data?.network?.sources || {}
  const sourceKeys = Object.keys(sources)
  const totalReq = sourceKeys.reduce((n, k) => n + Number(sources[k].requests || 0), 0)
  const totalHits = sourceKeys.reduce((n, k) => n + Number(sources[k].cache_hits || 0) + Number(sources[k].cache_negative || 0), 0)
  const totalLookups = sourceKeys.reduce(
    (n, k) => n + Number(sources[k].cache_hits || 0) + Number(sources[k].cache_misses || 0) + Number(sources[k].cache_stale || 0),
    0,
  )
  const hitRate = totalLookups ? Math.round((totalHits / totalLookups) * 1000) / 10 : 0
  const jobs = data?.jobs || {}
  const counts = jobs.counts || {}
  const queueBacklog = Number(counts.pending_queue || 0) + Number(counts.failed_queue || 0)
  const successRate = Math.round(Number(jobs.success_rate || 0) * 1000) / 10
  const sys = data?.system || {}
  const collector = data?.collector || {}
  const runs = jobs.runs || {}
  const lastSync = data?.last_sync || {}

  return (
    <div className="page-shell">
      <header className="page-head">
        <div>
          <h1 className="page-title">运行状态</h1>
          <p className="page-sub">请求治理、缓存、转存队列与资源占用（内部面板）</p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setAuto((v) => !v)}
            className={`btn-ghost btn-sm ${auto ? '!bg-brand-500/15 !text-brand-300' : ''}`}
          >
            {auto ? '自动刷新中' : '自动刷新已暂停'}
          </button>
          <button
            type="button"
            onClick={load}
            className="btn-ghost btn-sm"
          >
            刷新
          </button>
        </div>
      </header>

      {error ? (
        <div className="mb-4 rounded-xl border border-state-err/20 bg-state-err/10 px-3 py-2 text-[12px] text-state-err">
          {error}
        </div>
      ) : null}
      {jobs.paused?.cookie ? (
        <div className="mb-4 rounded-xl border border-state-warn/25 bg-state-warn/10 px-3 py-2 text-[12px] text-state-warn">
          115 CK 已失效，转存与轮询队列已暂停：{jobs.paused.msg || '请重新保存 CK'}
        </div>
      ) : null}

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-3 xl:grid-cols-6">
        <MetricCard label="数据源请求" value={String(totalReq)} sub={`${sourceKeys.length} 个上游来源`} />
        <MetricCard label="缓存命中率" value={totalLookups ? `${hitRate}%` : '—'} sub={totalLookups ? `命中 ${totalHits} / 查询 ${totalLookups}` : '暂无缓存查询'} tone="text-brand-300" />
        <MetricCard label="队列积压" value={String(queueBacklog)} sub={`进行中 ${counts.pending_queue || 0} · 失败队列 ${counts.failed_queue || 0}`} tone={queueBacklog > 0 ? 'text-state-warn' : 'text-state-ok'} />
        <MetricCard label="转存成功率" value={`${successRate}%`} sub={`完成 ${jobs.done || 0} / 共 ${jobs.total || 0}`} tone="text-state-ok" />
        <MetricCard label="CPU / 内存" value={`${Math.round(Number(sys.cpu?.cpu_percent || 0))}% / ${Math.round(Number(sys.memory?.used_percent || 0))}%`} sub={`负载 ${sys.cpu?.load1 ?? 0} · ${sys.cpu?.cpu_count ?? 0} 核`} />
        <MetricCard label="磁盘占用" value={`${sys.disk?.used_percent ?? 0}%`} sub={`剩余 ${fmtBytes(sys.disk?.free_bytes)}`} />
      </div>

      <section className="mt-5 rounded-xl bg-surface-1 p-4 sm:p-5">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-[14.5px] font-semibold text-fg-1">数据源与缓存</h2>
          <span className="text-[11px] text-fg-4">UA：{data?.network?.ua || '—'}</span>
        </div>
        <div className="-mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0">
          <table className="w-full min-w-[820px] border-separate border-spacing-0 text-left text-[12px]">
            <thead>
              <tr className="text-[11px] text-fg-4">
                <th className="pb-2 pr-3 font-medium">来源</th>
                <th className="pb-2 pr-3 font-medium">请求</th>
                <th className="pb-2 pr-3 font-medium">失败</th>
                <th className="pb-2 pr-3 font-medium">缓存命中率</th>
                <th className="pb-2 pr-3 font-medium">429 / 403 / 5xx</th>
                <th className="pb-2 pr-3 font-medium">平均 / P95</th>
                <th className="pb-2 pr-3 font-medium">熔断</th>
                <th className="pb-2 font-medium">最近成功</th>
              </tr>
            </thead>
            <tbody>
              {sourceKeys.length === 0 ? (
                <tr>
                  <td colSpan={8} className="py-6 text-center text-fg-4">{loading ? '读取中…' : '还没有请求记录'}</td>
                </tr>
              ) : (
                sourceKeys
                  .sort((a, b) => Number(sources[b].requests || 0) - Number(sources[a].requests || 0))
                  .map((k) => {
                    const r = sources[k]
                    const hit = Math.round(Number(r.cache_hit_rate || 0) * 1000) / 10
                    const lookups = Number(r.cache_hits || 0) + Number(r.cache_misses || 0) + Number(r.cache_stale || 0)
                    return (
                      <tr key={k} className="border-t border-white/6 text-fg-2">
                        <td className="py-2.5 pr-3 font-medium text-fg-1">{LABELS[k] || k}</td>
                        <td className="py-2.5 pr-3 tabular-nums">
                          {r.requests || 0}
                          <span className="ml-1 text-[10.5px] text-fg-4">重试 {r.retries || 0}</span>
                        </td>
                        <td
                          className={`py-2.5 pr-3 tabular-nums ${Number(r.failed || 0) > 0 ? 'text-state-err' : 'text-fg-3'}`}
                          title={`失败尝试 ${r.failed_attempts || 0} 次 / 共 ${r.attempts || 0} 次尝试`}
                        >{r.failed || 0}</td>
                        <td className="py-2.5 pr-3 tabular-nums">
                          {lookups ? `${hit}%` : '—'}
                          <span className="ml-1 text-[10.5px] text-fg-4">
                            {lookups ? `命中 ${r.cache_hits || 0} · 兜底 ${r.cache_stale || 0}` : '未查询'}
                          </span>
                        </td>
                        <td className="py-2.5 pr-3 tabular-nums">
                          <span className={Number(r.rate_429 || 0) > 0 ? 'text-state-warn' : 'text-fg-3'}>{r.rate_429 || 0}</span>
                          {' / '}
                          <span className={Number(r.rate_403 || 0) > 0 ? 'text-state-err' : 'text-fg-3'}>{r.rate_403 || 0}</span>
                          {' / '}
                          <span className={Number(r.rate_5xx || 0) > 0 ? 'text-state-err' : 'text-fg-3'}>{r.rate_5xx || 0}</span>
                        </td>
                        <td className="py-2.5 pr-3 tabular-nums text-fg-3">
                          {Math.round(Number(r.latency_avg_ms || 0))} / {Math.round(Number(r.latency_p95_ms || 0))} ms
                        </td>
                        <td className="py-2.5 pr-3"><CircuitBadge state={r.circuit?.state} /></td>
                        <td className="py-2.5 text-fg-3" title={r.last_error || ''}>
                          <div className="flex items-center gap-1">
                            <span className="whitespace-nowrap">{fmtAgo(r.last_success_at)}</span>
                            {r.last_error ? (
                              <span className="max-w-[220px] truncate text-[10.5px] text-state-err">
                                异常 · {r.last_error}
                              </span>
                            ) : null}
                          </div>
                        </td>
                      </tr>
                    )
                  })
              )}
            </tbody>
          </table>
        </div>
      </section>

      <div className="mt-5 grid gap-5 lg:grid-cols-2">
        <section className="rounded-xl bg-surface-1 p-4 sm:p-5">
          <h2 className="mb-3 text-[14.5px] font-semibold text-fg-1">转存任务队列</h2>
          <div className="flex flex-wrap gap-2">
            {Object.entries(counts).filter(([k]) => !['pending_queue', 'failed_queue'].includes(k)).map(([k, v]) => (
              <span key={k} className="rounded-lg bg-surface-3 px-2.5 py-1 text-[11.5px] text-fg-2">
                {k} <b className="ml-1 tabular-nums text-fg-1">{v}</b>
              </span>
            ))}
            {Object.keys(counts).length === 0 ? <span className="text-[12px] text-fg-4">暂无任务记录</span> : null}
          </div>
          <div className="mt-4 space-y-2">
            {Object.entries(runs).map(([name, r]) => (
              <div key={name} className="flex items-center justify-between gap-3 rounded-xl bg-surface-2 px-3 py-2 text-[12px]">
                <span className="text-fg-2">{name}</span>
                <span className={`truncate text-right ${r.last_error ? 'text-state-err' : 'text-fg-4'}`}>
                  {r.last_error ? r.last_error : `最近成功 ${fmtAgo(r.last_success || r.last_success_ts)}`}
                </span>
              </div>
            ))}
          </div>
        </section>

        <section className="rounded-xl bg-surface-1 p-4 sm:p-5">
          <h2 className="mb-3 text-[14.5px] font-semibold text-fg-1">采集器与本地缓存</h2>
          <div className="grid grid-cols-2 gap-2 text-[12px]">
            <div className="rounded-xl bg-surface-2 px-3 py-2.5">
              <div className="text-[11px] text-fg-4">采集进度</div>
              <div className="mt-1 font-medium text-fg-1 tabular-nums">{collector.exported ?? '—'} / {collector.scope ?? '—'}</div>
              <div className="mt-0.5 text-[11px] text-fg-4">本次 initial {collector.initial ?? 0} · polled {collector.polled ?? 0} · refreshed {collector.refreshed ?? 0}</div>
            </div>
            <div className="rounded-xl bg-surface-2 px-3 py-2.5">
              <div className="text-[11px] text-fg-4">最近同步</div>
              <div className="mt-1 font-medium text-fg-1">{fmtAgo(lastSync.collector || collector.finished_at)}</div>
              <div className="mt-0.5 text-[11px] text-fg-4">错误 {collector.errors ?? 0} · meta {collector.meta_files ?? 0}</div>
            </div>
            <div className="rounded-xl bg-surface-2 px-3 py-2.5">
              <div className="text-[11px] text-fg-4">HTTP 持久化缓存</div>
              <div className="mt-1 font-medium text-fg-1 tabular-nums">{data?.cache?.http_entries ?? 0} 条</div>
              <div className="mt-0.5 text-[11px] text-fg-4">{fmtBytes(data?.cache?.http_db_bytes)}</div>
            </div>
            <div className="rounded-xl bg-surface-2 px-3 py-2.5">
              <div className="text-[11px] text-fg-4">图片 / 封面缓存</div>
              <div className="mt-1 font-medium text-fg-1 tabular-nums">{data?.cache?.poster_files ?? 0} 张</div>
              <div className="mt-0.5 text-[11px] text-fg-4">{fmtBytes(data?.cache?.poster_bytes)}</div>
            </div>
            <div className="rounded-xl bg-surface-2 px-3 py-2.5">
              <div className="text-[11px] text-fg-4">进程内存</div>
              <div className="mt-1 font-medium text-fg-1 tabular-nums">{fmtBytes(sys.memory?.process_rss_bytes)}</div>
              <div className="mt-0.5 text-[11px] text-fg-4">总内存 {fmtBytes(sys.memory?.total_bytes)}</div>
            </div>
            <div className="rounded-xl bg-surface-2 px-3 py-2.5">
              <div className="text-[11px] text-fg-4">队列数据库</div>
              <div className="mt-1 font-medium text-fg-1 tabular-nums">{fmtBytes(data?.cache?.jobs_db_bytes)}</div>
              <div className="mt-0.5 text-[11px] text-fg-4">最近完成 {fmtAgo(lastSync.jobs_last_done_at)}</div>
            </div>
          </div>
        </section>
      </div>

      <p className="mt-4 text-[11px] text-fg-4">
        更新时间 {data?.generated_at ? fmtTime(data.generated_at) : '—'} · 版本 {data?.version || '—'} · 页面每 12 秒自动刷新（后台标签页暂停）
      </p>
    </div>
  )
}