import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'
import type { RefillJob, RefillRequest, ReleaseItem, TransferResponse } from '../types'
import { releaseSpan, releaseVersionFilter, subtitleLabel, versionFilterLabel } from '../releaseUtils'
import { rowStatus, submissionError, subscriptionSaved, transferSummary } from '../transferFeedback'
import RefillSelection from './RefillSelection'
import Icon from './Icon'

export type ReleaseChoice =
  | { mode: 'refill'; query: RefillRequest }
  | { mode: 'transfer' | 'subscribe'; season: number; row: ReleaseItem; limit: number }

interface Result {
  transfer?: TransferResponse
  subscription?: string
  error?: string
  stale?: boolean
}

function Receipt({ result, onBack, onClose, reload, refill }: {
  result: Result
  onBack: () => void
  onClose: () => void
  reload: () => void
  refill: boolean
}) {
  const { transfer, subscription, stale, error } = result
  const [summary, tone] = transfer ? transferSummary(transfer) : [error || '未收到明确结果，请先核对任务记录。', 'err']
  return (
    <section className="mx-auto flex min-h-0 w-full max-w-2xl flex-col">
      <div className="min-h-0 overflow-y-auto overscroll-contain px-5 py-6 md:px-8">
        <div role="status" className="space-y-2">
          {subscription && <h3 className="text-base font-semibold text-white">{subscription}</h3>}
          <div className={`flex items-center gap-2 break-words text-sm font-medium ${tone === 'ok' ? 'text-state-ok' : tone === 'err' ? 'text-state-err' : 'text-state-warn'}`}>
            <Icon name={tone === 'ok' ? 'check' : 'warning'} className="shrink-0" size={18} />
            <strong className="min-w-0">{summary}</strong>
          </div>
        </div>
        {transfer?.message && transfer.message !== summary && <p className="mt-3 break-all text-[13px] text-fg-2">{transfer.message}</p>}
        {transfer?.folder && <p className="mt-3 break-all text-xs text-fg-3">{transfer.folder}</p>}
        <div className="mt-5 divide-y divide-line-1 empty:hidden">
          {transfer?.results?.map((row, i) => {
            const label = rowStatus(row)
            const color = label === '待核对' ? 'text-state-warn' : !row.ok ? 'text-state-err' : row.duplicate ? 'text-fg-3' : 'text-state-ok'
            return (
              <div key={i} className="py-3">
                <div className="flex items-start gap-3">
                  <span className="min-w-0 flex-1 break-all text-[13px] text-fg-1">{row.title || '资源 ' + (i + 1)}</span>
                  <span className={`shrink-0 text-xs ${color}`}>{label}</span>
                </div>
                {row.message && <p className="mt-1 break-all text-xs leading-5 text-fg-3">{row.message}</p>}
              </div>
            )
          })}
        </div>
        {transfer && <p className="mt-3 text-xs leading-5 text-fg-3">
          {transfer.uncertain ? '请先核对网盘状态，避免重复提交。'
            : (Array.isArray(transfer.results) || transfer.message) ? '可在任务页查看进度或重试失败项。'
              : '请先到任务页确认实际状态，避免重复提交。'}
        </p>}
      </div>
      <div className="flex flex-wrap justify-end gap-2 border-t border-line-1 p-4 pb-[max(1rem,env(safe-area-inset-bottom))]">
        <button className="btn-secondary min-h-10" onClick={onBack}>返回片源</button>
        {refill && !stale && transfer && <button className="btn-secondary min-h-10" onClick={reload}>重新核对</button>}
        {stale ? <button className="btn-primary min-h-10" onClick={reload}>重新预览</button>
          : <Link className="btn-primary min-h-10" to="/tasks" onClick={onClose}>查看任务</Link>}
      </div>
    </section>
  )
}

export default function ReleaseAction({ choice, bgm, title, poster, onClose, onBack, onSaved, busy, setBusy, onCompact }: {
  choice: ReleaseChoice
  bgm: number
  title: string
  poster?: string
  onClose: () => void
  onBack: () => void
  onSaved: (row: ReleaseItem) => void
  busy: boolean
  setBusy: (value: boolean) => void
  onCompact: (value: boolean) => void
}) {
  const [result, setResult] = useState<Result | null>(null)
  const [bgJob, setBgJob] = useState<{ job: RefillJob; mode: 'refill' | 'transfer' | 'subscribe' } | null>(null)
  function showResult(value: Result | null) {
    onCompact(!!value)
    setResult(value)
  }
  function isJob(value: any): value is RefillJob {
    return !!value && typeof value === 'object' && typeof value.id === 'string'
      && typeof value.kind === 'string' && typeof value.state === 'string' && !Array.isArray(value.results)
  }
  function applyTransfer(response: TransferResponse | RefillJob) {
    if (isJob(response)) {
      finishJob(response, 'transfer')
      return
    }
    setBgJob(null)
    showResult({ transfer: response as TransferResponse })
  }
  function applySubscribe(response: any) {
    if (isJob(response)) {
      finishJob(response, 'subscribe')
      return
    }
    const ok = subscriptionSaved(response)
    if (ok && choice.mode === 'subscribe') onSaved(choice.row)
    showResult({
      transfer: response?.transfer,
      subscription: !ok ? '订阅未保存' : response?.ended ? '订阅已保存 · 已完结' : '订阅已保存',
    })
  }
  function finishJob(job: RefillJob, mode: 'refill' | 'transfer' | 'subscribe') {
    if (job.state === 'done') {
      setBgJob(null)
      if (mode === 'subscribe') {
        const saved = (job.result || {}) as any
        const ok = subscriptionSaved(saved)
        if (ok && choice.mode === 'subscribe') onSaved(choice.row)
        showResult({
          transfer: saved.transfer,
          subscription: !ok ? '订阅未保存' : saved.ended ? '订阅已保存 · 已完结' : '订阅已保存',
        })
      } else {
        showResult({ transfer: job.result as TransferResponse })
      }
    } else if (job.state === 'failed' || job.state === 'canceled') {
      setBgJob(null)
      showResult({ error: job.error || (mode === 'refill' ? '提交失败' : '提交失败'), stale: mode === 'refill' && job.code === 'recheck' })
    } else {
      setBgJob({ job, mode })
    }
  }
  useEffect(() => {
    if (!bgJob) return
    let stopped = false
    const controller = new AbortController()
    const { job: pendingJob, mode } = bgJob
    async function poll() {
      try {
        let job = await api.refillJob(pendingJob.id, controller.signal)
        while (!stopped && job.state !== 'done' && job.state !== 'failed' && job.state !== 'canceled') {
          await new Promise(resolve => window.setTimeout(resolve, 650))
          if (stopped) return
          job = await api.refillJob(pendingJob.id, controller.signal)
        }
        if (stopped) return
        finishJob(job, mode)
      } catch (e: any) {
        if (!stopped && !controller.signal.aborted) {
          setBgJob(null)
          showResult({ error: submissionError(e), stale: false })
        }
      }
    }
    poll()
    return () => { stopped = true; controller.abort() }
  }, [bgJob])
  const locked = useRef(false)

  async function submit(token?: string, ids?: string[]) {
    if (locked.current) return
    locked.current = true
    setBusy(true)
    try {
      if (choice.mode === 'refill') {
        if (!token || !ids?.length) return
        const job = await api.submitRefill({ ...choice.query, token, ids })
        finishJob(job, 'refill')
      } else {
        const { row, season, limit } = choice
        if (choice.mode === 'transfer') {
          const response = await api.transfer({
            title, season, torrent_url: row.torrent, source_title: row.title,
          })
          applyTransfer(response)
        } else {
          const vf = releaseVersionFilter(row)
          const response = await api.subscribe115({
            title, season, rss_url: row.rss_url, limit, poster, group: row.group,
            resolution: row.resolution, subtitle_tags: vf.tags, subtitle_effect: vf.effect, bgm,
          })
          applySubscribe(response)
        }
      }
    } catch (error: any) {
      showResult({ error: submissionError(error), stale: choice.mode === 'refill' && error?.status === 409 })
    } finally {
      setBusy(false)
      locked.current = false
    }
  }

  if (bgJob) return (
    <section className="mx-auto flex min-h-0 w-full max-w-xl flex-col">
      <div className="min-h-0 overflow-y-auto overscroll-contain px-5 py-8 sm:px-7">
        <div role="status" className="flex items-center gap-2 text-sm font-medium text-state-info">
          <Icon name="tasks" className="shrink-0" size={18} />
          <strong>已转入后台处理</strong>
        </div>
        <p className="mt-3 break-words text-[13px] leading-6 text-fg-2">
          后台会重新核对目录并在安全确认后提交转存。你可以返回片源、关闭窗口或切换其他页面，不会阻塞当前操作；完成后再查看结果即可。
        </p>
      </div>
      <div className="flex flex-wrap justify-end gap-2 border-t border-line-1 p-4 pb-[max(1rem,env(safe-area-inset-bottom))]">
        <button className="btn-secondary min-h-10" onClick={onBack}>返回片源</button>
        <button className="btn-primary min-h-10" onClick={onClose}>关闭窗口</button>
      </div>
    </section>
  )
  if (result) return <Receipt result={result} onBack={onBack} onClose={onClose} reload={() => showResult(null)} refill={choice.mode === 'refill'} />
  if (choice.mode === 'refill') {
    return <RefillSelection query={choice.query} busy={busy} onBack={onBack} onSubmit={submit} />
  }

  const { row, season, limit } = choice
  const subscribing = choice.mode === 'subscribe'
  const span = releaseSpan(row)
  const vf = releaseVersionFilter(row)
  const versionText = versionFilterLabel(vf.tags, vf.effect)
  return (
    <section className="mx-auto flex min-h-0 w-full max-w-xl flex-col">
      <div className="min-h-0 overflow-y-auto overscroll-contain px-5 py-6 sm:px-7 sm:py-8">
        <Icon name={subscribing ? 'rss' : 'tasks'} className="mb-4 text-brand-300" size={32} />
        <h3 className="text-xl font-semibold text-white">{subscribing ? '订阅此版本' : '仅转存这条资源'}</h3>
        <p className="mt-2 break-words text-sm leading-6 text-fg-2">{title} · 第 {season} 季</p>
        <div className="my-5 rounded-xl bg-surface-2 p-4">
          <p className="break-words text-sm font-medium text-white">
            {[row.group || '全部字幕组', row.resolution || '全部分辨率', subscribing ? versionText : (versionFilterLabel(vf.tags, vf.effect) || subtitleLabel(row.subtitle))].filter(Boolean).join(' · ')}
          </p>
          {!subscribing && <p className="mt-2 break-all text-[13px] leading-6 text-fg-2">{row.title}</p>}
          <p className="mt-2 text-sm font-medium text-brand-200">
            {subscribing ? `将保存筛选：字幕组 · 分辨率 · ${versionText}；后续只追该版本新集，首轮最多提交 ${limit} 条匹配资源` : [span.label, '不创建订阅'].filter(Boolean).join(' · ')}
          </p>
        </div>
        <p className="text-[13px] leading-6 text-fg-2">
          {subscribing ? '后续按订阅规则检查更新。订阅会保留当前字幕组、分辨率和字幕版本，不会混入其它版本；已完结番剧可另用「补齐预览」查找缺集。'
            : span.isBatch ? '这是一条合集资源，将提交完整合集，可能包含已有集数。' : '将向 115 提交这条资源。若源文件包含多集，会一并转存。'}
        </p>
      </div>
      <div className="flex justify-end gap-3 border-t border-line-1 p-4 pb-[max(1rem,env(safe-area-inset-bottom))]">
        <button className="btn-secondary min-h-11" onClick={onBack} disabled={busy}>返回片源</button>
        <button className="btn-primary min-h-11" onClick={() => submit()} disabled={busy}>
          {busy ? '提交中…' : subscribing ? '确认订阅' : '确认转存'}
        </button>
      </div>
    </section>
  )
}
