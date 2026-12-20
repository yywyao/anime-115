import { useCallback, useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { useToast } from '../App'
import type { BackgroundJob, TaskItem, TasksResponse } from '../types'
import ConfirmDialog from '../components/ConfirmDialog'
import StateBlock from '../components/StateBlock'
import Icon from '../components/Icon'
import HelpTip from '../components/HelpTip'

import { isUnconfirmed, submissionError, TASK_STATES } from '../transferFeedback'

const FAILED = ['failed', 'rename_failed', 'canceled']

const COLS = 'md:grid-cols-[minmax(0,1fr)_80px_80px_90px_90px_146px]'

function fmtSize(bytes?: number) {
  const n = Number(bytes || 0)
  if (!n) return '—'
  const gb = n / 1024 ** 3
  if (gb >= 1) return `${gb.toFixed(2)} GB`
  const mb = n / 1024 ** 2
  return `${mb.toFixed(0)} MB`
}

function rel(iso?: string) {
  if (!iso) return '—'
  const t = new Date(iso.replace(' ', 'T')).getTime()
  if (Number.isNaN(t)) return iso
  const s = Math.max(0, Math.round((Date.now() - t) / 1000))
  if (s < 60) return `${s} 秒前`
  if (s < 3600) return `${Math.round(s / 60)} 分钟前`
  if (s < 86400) return `${Math.round(s / 3600)} 小时前`
  return `${Math.round(s / 86400)} 天前`
}

function Status({ item }: { item: TaskItem }) {
  const meta = item.paused_other ? { text: '已暂停', cls: 'text-fg-3' }
    : TASK_STATES[item.state || ''] || { text: '处理中', cls: 'text-fg-3' }
  return <span className={`text-xs font-medium ${meta.cls}`}>{meta.text}</span>
}

const FILTERS = [
  ['all', '全部'],
  ['pending', '进行中'],
  ['failed', '失败'],
  ['uncertain', '待核对'],
  ['done', '已完成'],
  ['paused', '暂停'],
] as const

type Filter = typeof FILTERS[number][0]

function category(t: TaskItem): Filter {
  if (t.paused_other) return 'paused'
  if (t.state === 'done') return 'done'
  if (t.state === 'uncertain' || t.state === 'unknown') return 'uncertain'
  if (FAILED.includes(t.state || '')) return 'failed'
  return 'pending'
}

export default function TasksPage() {
  const toast = useToast()
  const [data, setData] = useState<TasksResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [stateFilter, setStateFilter] = useState<Filter>('all')
  const [loadError, setLoadError] = useState('')
  const [groupFilter, setGroupFilter] = useState('')
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set())
  const [busy, setBusy] = useState('')
  const [dropTarget, setDropTarget] = useState<TaskItem | null>(null)
  const [jobs, setJobs] = useState<BackgroundJob[]>([])
  const [jobBusy, setJobBusy] = useState('')

  const load = useCallback(() => {
    api
      .tasks()
      .then((r) => {
        setData(r)
        setLoadError('')
        setLoading(false)
      })
      .catch(e => {
        setLoading(false)
        setLoadError(e?.message || '读取失败，请稍后重试')
      })
    api.listJobs({ limit: 20 }).then(r => setJobs(r.items || [])).catch(() => {})
  }, [])

  useEffect(() => {
    load()
    const visible = () => { if (!document.hidden) load() }
    const t = setInterval(visible, 6000)
    document.addEventListener('visibilitychange', visible)
    return () => {
      clearInterval(t)
      document.removeEventListener('visibilitychange', visible)
    }
  }, [load])

  const items = data?.items || []
  const groups = useMemo(() => new Map(data?.groups?.map(g => [g.series, g])), [data])

  const { counts, filtered } = useMemo(() => {
    const counts: Record<Filter, number> = { all: 0, pending: 0, uncertain: 0, done: 0, failed: 0, paused: 0 }
    const filtered = items.filter(i => {
      if (groupFilter && i.group !== groupFilter) return false
      const key = category(i)
      counts.all++
      counts[key]++
      return stateFilter === 'all' || stateFilter === key
    })
    return { counts, filtered }
  }, [items, stateFilter, groupFilter])

  const bySeries = useMemo(() => {
    const map = new Map<string, TaskItem[]>()
    for (const i of filtered) {
      const k = i.series || i.title
      if (!map.has(k)) map.set(k, [])
      map.get(k)!.push(i)
    }
    return map
  }, [filtered])

  async function renameOne(t: TaskItem) {
    if (busy || !t.tid || t.paused_other || t.state !== 'done') return
    setBusy(t.tid)
    try {
      const r: any = await api.reorganize(t.tid)
      const result = r?.results?.[0]
      toast.push(result?.message || (result?.ok ? '已整理' : '暂时无法整理'), result?.ok ? 'ok' : 'err')
      load()
    } catch (e: any) {
      toast.push(e?.message || '改名失败', 'err')
    } finally {
      setBusy('')
    }
  }

  async function dropOne() {
    const t = dropTarget
    if (busy || !t?.tid || isUnconfirmed(t.state) || t.paused_other) return
    setBusy(t.tid)
    try {
      const result = await api.dropTask(t.tid)
      if (result?.ok === false) throw new Error(result.message || '移除失败')
      toast.push('已移除', 'ok')
      setDropTarget(null)
      load()
    } catch (e: any) {
      toast.push(e?.message || '移除失败', 'err')
    } finally {
      setBusy('')
    }
  }

  async function retryOne(t: TaskItem) {
    if (busy || !t.tid || !canRetry(t)) return
    setBusy(t.tid)
    try {
      const r = await api.retryTask(t.tid)
      toast.push(r?.message || (r?.ok ? '已重新提交' : '重试失败'), r?.ok ? 'ok' : 'err')
      load()
    } catch (e: any) {
      toast.push(submissionError(e), 'err')
      load()
    } finally {
      setBusy('')
    }
  }

  const canRetry = (t: TaskItem) => category(t) === 'failed' && !!t.tid && t.retryable !== false

  async function cancelBg(job: BackgroundJob) {
    if (jobBusy) return
    setJobBusy(job.id)
    try {
      await api.cancelJob(job.id)
      toast.push('后台任务已取消', 'ok')
      load()
    } catch (e: any) {
      toast.push(e?.message || '取消失败', 'err')
    } finally { setJobBusy('') }
  }

  async function retryBg(job: BackgroundJob) {
    if (jobBusy) return
    setJobBusy(job.id)
    try {
      await api.retryJob(job.id)
      toast.push('已重新加入后台队列', 'ok')
      load()
    } catch (e: any) {
      toast.push(e?.message || '重试失败', 'err')
    } finally { setJobBusy('') }
  }

  const JOB_KINDS: Record<string, string> = {
    refill_preview: '补齐预览', refill_submit: '补齐提交', subscription_check: '订阅检查',
    subscribe: '首次订阅', transfer: '单条转存',
  }
  const JOB_STATES: Record<string, string> = {
    queued: '排队中', running: '运行中', done: '已完成', failed: '失败', canceled: '已取消',
  }

  return (
    <div className="page-shell">
      <header className="page-head">
        <div className="flex items-center gap-1">
          <h1 className="page-title">转存任务</h1>
          <HelpTip topic="tasks" />
        </div>
        <div className="flex items-center gap-2">
          {groupFilter && (
            <button
              onClick={() => setGroupFilter('')}
              className="rounded-full bg-surface-3 px-2.5 py-1 text-[11px] text-fg-3 transition-colors hover:bg-surface-4 hover:text-fg-1"
            >
              {groupFilter} ×
            </button>
          )}
          <button onClick={load} className="row-action min-h-10">
            刷新
          </button>
        </div>
      </header>

      <div className="flex flex-wrap items-center gap-1.5 pb-1">
        {FILTERS.map(([k, label]) => (
          <button
            key={k}
            onClick={() => setStateFilter(k)}
            aria-pressed={stateFilter === k}
            className={stateFilter === k ? 'filter-chip-on' : 'filter-chip'}
          >
            {label}
            {!!counts[k] && <span className="ml-1.5 text-xs tabular-nums opacity-80">{counts[k]}</span>}
          </button>
        ))}
      </div>
      {jobs.length > 0 && (
        <section className="card mb-4 !p-4" aria-label="后台任务">
          <div className="mb-2 flex items-center justify-between">
            <h2 className="section-title">后台任务</h2>
            <span className="text-xs text-fg-3">共 {jobs.length} 条</span>
          </div>
          <div className="divide-y divide-line-1">
            {jobs.slice(0, 8).map(job => (
              <div key={job.id} className="flex flex-wrap items-center gap-2 py-2.5 text-[13px]">
                <span className="font-medium text-fg-1">{JOB_KINDS[job.kind] || job.kind}</span>
                <span className="text-xs text-fg-3">{JOB_STATES[job.state] || job.state}</span>
                {job.error && <span className="min-w-0 flex-1 break-words text-xs text-state-warn">{job.error}</span>}
                <span className="ml-auto text-xs text-fg-3">{rel(new Date(job.created_at * 1000).toISOString())}</span>
                {job.state === 'queued' && (
                  <button className="row-action min-h-9" disabled={!!jobBusy} onClick={() => cancelBg(job)}>取消</button>
                )}
                {job.state === 'failed' && ['refill_preview', 'subscription_check'].includes(job.kind) && (
                  <button className="row-action min-h-9" disabled={!!jobBusy} onClick={() => retryBg(job)}>重试</button>
                )}
              </div>
            ))}
          </div>
        </section>
      )}
      {!!data && loadError && <p role="alert" className="mt-3 text-sm text-state-warn">刷新失败，以下为上次结果。{loadError}</p>}
      {!!data && data.counts?.all > items.length && <p className="mt-3 text-xs text-fg-3">仅展示最近 {items.length} 条记录</p>}

      {loading && !data ? (
        <StateBlock kind="loading" title="正在读取任务…" />
      ) : !data && loadError ? (
        <StateBlock kind="error" title="无法读取任务" desc={loadError} action={<button className="btn-secondary" onClick={load}>重试</button>} />
      ) : filtered.length === 0 ? (
        <StateBlock
          kind="empty"
          title="暂无任务"
          desc={groupFilter || stateFilter !== 'all' ? '当前筛选条件下没有任务，换个筛选或清空筛选再试。' : '还没有转存任务，去发现页订阅一部番剧试试。'}
          action={
            groupFilter || stateFilter !== 'all' ? (
              <button
                className="btn-secondary btn-sm"
                onClick={() => {
                  setGroupFilter('')
                  setStateFilter('all')
                }}
              >
                清空筛选
              </button>
            ) : undefined
          }
        />
      ) : (
        <div className="mt-4 md:overflow-x-auto">
          {/* 桌面端保留表格（窄屏时横向滚动）；移动端去掉最小宽度，行自动折成卡片，操作按钮始终在屏幕内 */}
          <div className="md:min-w-[760px]">
          {/* 表头只在桌面显示；移动端用卡片式行 */}
          <div
            className={`hidden items-center gap-3 rounded-md bg-surface-1 px-3 py-2 text-[11px] text-fg-4 md:grid ${COLS}`}
            aria-hidden="true"
          >
            <span>名称</span>
            <span>状态</span>
            <span className="text-right">大小</span>
            <span>时间</span>
            <span>字幕组</span>
            <span className="text-right">操作</span>
          </div>

          <div className="mt-2 flex flex-col gap-2">
            {Array.from(bySeries.entries()).map(([series, list]) => {
              const head = groups.get(series)
              const isCollapsed = collapsed.has(series)
              return (
                <section key={series} className="overflow-hidden rounded-lg bg-surface-1">
                  <button
                    onClick={() => {
                      const next = new Set(collapsed)
                      if (isCollapsed) next.delete(series)
                      else next.add(series)
                      setCollapsed(next)
                    }}
                    aria-expanded={!isCollapsed}
                    className="flex w-full items-center gap-3 px-3 py-2.5 text-left transition-colors hover:bg-surface-2"
                  >
                    <Icon
                      name="chevron-down"
                      size={14}
                      className={`text-fg-4 ${isCollapsed ? '-rotate-90' : ''}`}
                    />
                    <span className="min-w-0 flex-1 truncate text-sm font-semibold text-fg-1">{series}</span>
                    <span className="shrink-0 text-[11px] text-fg-4">
                      {head?.latest_episode ? `最新 E${head.latest_episode}` : ''}
                      {head?.latest_at ? ` · ${rel(head.latest_at)}` : ''}
                    </span>
                  </button>

                  {!isCollapsed && (
                    <div className="flex flex-col divide-y divide-line-1">
                      {list.map((t, idx) => (
                        <div
                          key={t.tid || `${t.key}-${idx}`}
                          className={`grid grid-cols-1 items-center gap-1 px-3 py-2.5 transition-colors hover:bg-surface-2 md:gap-3 ${COLS}`}
                        >
                          <div className="min-w-0">
                            <div
                              className={`line-clamp-2 break-all text-[13px] ${t.state === 'done' ? 'text-fg-1' : 'text-fg-2'}`}
                              title={t.title}
                            >
                              {t.display_name || t.title}
                            </div>
                            <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-fg-3 md:hidden">
                              <Status item={t} />
                              <span className="min-w-0 truncate">{[t.group, fmtSize(t.size), t.at?.slice(5, 16)].filter(Boolean).join(' · ')}</span>
                            </div>
                            {category(t) === 'pending' && typeof t.progress === 'number' && t.progress > 0 && (
                              <div className="mt-1 flex items-center gap-2 text-xs tabular-nums text-brand-200">
                                <span role="progressbar" aria-label="转存进度" aria-valuenow={Math.min(t.progress,100)}
                                  className="h-1.5 w-28 overflow-hidden rounded-full bg-surface-4">
                                  <span className="block h-full rounded-full bg-brand-400" style={{ width: Math.min(t.progress,100)+'%' }} />
                                </span>
                                {Math.min(100, Math.round(t.progress))}%
                              </div>
                            )}
                            {t.paused_other ? (
                              <p className="mt-1 text-xs leading-5 text-fg-3">请切换到 {t.panel_label || t.panel || '原面板'} 继续处理。</p>
                            ) : category(t) === 'uncertain' ? (
                              <p className="mt-1 break-all text-xs leading-5 text-state-warn">{t.message || '尚未收到确定结果。'} 请先核对网盘，避免重复提交。</p>
                            ) : category(t) === 'failed' ? (
                              <p className="mt-1 break-all text-xs leading-5 text-state-err">{t.message || t.state_text || TASK_STATES[t.state || '']?.text}</p>
                            ) : null}
                          </div>

                          <div className="hidden md:block">
                            <Status item={t} />
                          </div>
                          <div className="hidden text-right text-[11.5px] tabular-nums text-fg-3 md:block">
                            {fmtSize(t.size)}
                          </div>
                          <div className="hidden text-[11px] text-fg-3 md:block">{t.at?.slice(5, 16) || '—'}</div>
                          <button
                            onClick={() => setGroupFilter(groupFilter === t.group ? '' : t.group || '')}
                            className="hidden truncate text-left text-[11px] text-fg-3 hover:text-fg-1 md:block"
                            title={t.group || ''}
                          >
                            {t.group || '—'}
                          </button>
                          <div className="flex shrink-0 items-center justify-end gap-1">
                            {canRetry(t) ? (
                              <button className="row-action min-h-10 text-brand-300" disabled={!!busy} onClick={() => retryOne(t)}>
                                {busy === t.tid ? '处理中' : t.state === 'rename_failed' ? '重试整理' : '重试'}
                              </button>
                            ) : t.state === 'done' && t.tid && !t.paused_other ? (
                              <button className="row-action min-h-10" disabled={!!busy} onClick={() => renameOne(t)}>整理</button>
                            ) : null}
                            {t.tid && !isUnconfirmed(t.state) && !t.paused_other && (
                              <button className="row-action-danger min-h-10" disabled={!!busy} onClick={() => setDropTarget(t)}>移除</button>
                            )}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </section>
              )
            })}
          </div>
          </div>
        </div>
      )}

      <ConfirmDialog
        open={!!dropTarget}
        title={dropTarget?.kind === 'pending' ? '取消并移除这条任务？' : '移除这条任务记录？'}
        desc="115 上已下载的文件不会删除。"
        confirmText="移除"
        busy={!!busy && busy === dropTarget?.tid}
        onConfirm={dropOne}
        onCancel={() => { if (!busy) setDropTarget(null) }}
      />
    </div>
  )
}
