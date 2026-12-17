import { useCallback, useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { useToast } from '../App'
import type { TaskItem, TasksResponse } from '../types'
import ConfirmDialog from '../components/ConfirmDialog'
import StateBlock from '../components/StateBlock'

const STATE_META: Record<string, { text: string; cls: string }> = {
  submitted: { text: '已提交', cls: 'text-state-info' },
  downloading: { text: '下载中', cls: 'text-state-info' },
  renamed: { text: '改名中', cls: 'text-brand-300' },
  done: { text: '已完成', cls: 'text-state-ok' },
  rename_failed: { text: '改名失败', cls: 'text-state-err' },
  failed: { text: '失败', cls: 'text-state-err' },
  canceled: { text: '已取消', cls: 'text-fg-4' },
  unknown: { text: '未知', cls: 'text-state-warn' },
}

const FAILED = ['failed', 'rename_failed', 'unknown', 'canceled']

const COLS = 'md:grid-cols-[minmax(0,1fr)_72px_84px_92px_104px_84px]'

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

function stateText(state?: string) {
  return (state && STATE_META[state]?.text) || state || '处理中'
}

function Status({ state }: { state?: string }) {
  const meta = (state && STATE_META[state]) || { text: state || '处理中', cls: 'text-fg-3' }
  return <span className={`text-[11.5px] ${meta.cls}`}>{meta.text}</span>
}

export default function TasksPage() {
  const toast = useToast()
  const [data, setData] = useState<TasksResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [stateFilter, setStateFilter] = useState<'all' | 'pending' | 'done' | 'failed' | 'paused'>('all')
  const [groupFilter, setGroupFilter] = useState('')
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set())
  const [busy, setBusy] = useState('')
  const [dropTarget, setDropTarget] = useState<TaskItem | null>(null)

  const load = useCallback(() => {
    api
      .tasks()
      .then((r) => {
        setData(r)
        setLoading(false)
      })
      .catch(() => setLoading(false))
  }, [])

  useEffect(() => {
    load()
    const t = setInterval(load, 6000)
    return () => clearInterval(t)
  }, [load])

  const items = data?.items || []
  const groups = data?.groups || []

  const filtered = useMemo(() => {
    return items.filter((i) => {
      if (groupFilter && i.group !== groupFilter) return false
      if (stateFilter === 'all') return true
      if (stateFilter === 'pending') return i.kind === 'pending'
      if (stateFilter === 'done') return i.state === 'done'
      if (stateFilter === 'failed') return FAILED.includes(i.state || '')
      if (stateFilter === 'paused') return i.paused_other
      return true
    })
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
    if (!t.tid) return
    setBusy(t.tid)
    try {
      const r: any = await api.reorganize(t.tid)
      const ok = (r?.done || []).filter((x: any) => x.ok)
      toast.push(ok.length ? '已改名' : '任务还没完成，稍后再试', ok.length ? 'ok' : 'info')
      load()
    } catch (e: any) {
      toast.push(e?.message || '改名失败', 'err')
    } finally {
      setBusy('')
    }
  }

  async function dropOne() {
    const t = dropTarget
    if (!t?.tid) return
    setBusy(t.tid)
    try {
      await api.dropTask(t.tid)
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
    if (!t.tid) return
    setBusy(t.tid)
    try {
      const r = await api.retryTask(t.tid)
      toast.push(r?.message || '已重新提交', 'ok')
      load()
    } catch (e: any) {
      toast.push(e?.message || '重试失败', 'err')
    } finally {
      setBusy('')
    }
  }

  const isFailed = (t: TaskItem) => FAILED.includes(t.state || '')

  return (
    <div className="page-shell">
      <header className="page-head">
        <h1 className="page-title">转存任务</h1>
        <div className="flex items-center gap-2">
          {groupFilter && (
            <button
              onClick={() => setGroupFilter('')}
              className="rounded-full bg-surface-3 px-2.5 py-1 text-[11px] text-fg-3 transition-colors hover:bg-surface-4 hover:text-fg-1"
            >
              {groupFilter} ×
            </button>
          )}
          <button onClick={load} className="row-action">
            刷新
          </button>
        </div>
      </header>

      <div className="no-scrollbar flex items-center gap-1 overflow-x-auto pb-1">
        {([
          ['all', '全部'],
          ['pending', '进行中'],
          ['done', '已完成'],
          ['failed', '失败'],
          ['paused', '暂停'],
        ] as const).map(([k, label]) => (
          <button
            key={k}
            onClick={() => setStateFilter(k)}
            aria-pressed={stateFilter === k}
            className={stateFilter === k ? 'filter-chip-on' : 'filter-chip'}
          >
            {label}
          </button>
        ))}
      </div>

      {loading && !data ? (
        <StateBlock kind="loading" title="正在读取任务…" />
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
              const head = groups.find((g) => g.series === series)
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
                    <svg
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="2"
                      strokeLinecap="round"
                      className={`h-3.5 w-3.5 shrink-0 text-fg-4 transition-transform ${isCollapsed ? '-rotate-90' : ''}`}
                      aria-hidden="true"
                    >
                      <path d="m6 9 6 6 6-6" />
                    </svg>
                    <span className="min-w-0 flex-1 truncate text-[13px] font-medium text-fg-1">{series}</span>
                    <span className="shrink-0 text-[11px] text-fg-4">
                      {head?.latest_episode ? `最新 E${head.latest_episode}` : ''}
                      {head?.latest_at ? ` · ${rel(head.latest_at)}` : ''}
                    </span>
                  </button>

                  {!isCollapsed && (
                    <div className="flex flex-col">
                      {list.map((t, idx) => (
                        <div
                          key={t.tid || `${t.key}-${idx}`}
                          className={`grid grid-cols-1 items-center gap-1 px-3 py-2.5 transition-colors hover:bg-surface-2 md:gap-3 ${COLS}`}
                        >
                          <div className="min-w-0">
                            <div
                              className={`truncate text-[12.5px] ${t.state === 'done' ? 'text-fg-1' : 'text-fg-2'}`}
                              title={t.title}
                            >
                              {t.display_name || t.title}
                            </div>
                            {/* 移动端：元信息折成一行，操作另起一行并始终在屏幕内 */}
                            <div className="mt-0.5 truncate text-[11px] text-fg-3 md:hidden">
                              {[t.group, stateText(t.state), fmtSize(t.size), t.at?.slice(5, 16)]
                                .filter(Boolean)
                                .join(' · ')}
                            </div>
                          </div>

                          <div className="hidden md:block">
                            <Status state={t.state} />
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
                          <div className="flex shrink-0 items-center justify-end gap-0.5">
                            {isFailed(t) ? (
                              <button
                                onClick={() => retryOne(t)}
                                disabled={busy === t.tid}
                                className="rounded px-1.5 py-1 text-[11px] text-brand-300 transition-colors hover:bg-brand-500/15 hover:text-brand-200 disabled:opacity-40"
                              >
                                {busy === t.tid ? '…' : '重试'}
                              </button>
                            ) : (
                              <button
                                onClick={() => renameOne(t)}
                                disabled={busy === t.tid}
                                className="rounded px-1 py-1 text-[11px] text-fg-3 transition-colors hover:bg-surface-3 hover:text-fg-1 disabled:opacity-40"
                              >
                                改名
                              </button>
                            )}
                            <button
                              onClick={() => setDropTarget(t)}
                              disabled={busy === t.tid}
                              className="rounded px-1 py-1 text-[11px] text-fg-3 transition-colors hover:bg-surface-3 hover:text-red-300"
                            >
                              移除
                            </button>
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
        title="从队列移除这条任务？"
        desc="115 上已下载的文件不会删除。"
        confirmText="移除"
        busy={!!busy && busy === dropTarget?.tid}
        onConfirm={dropOne}
        onCancel={() => setDropTarget(null)}
      />
    </div>
  )
}
