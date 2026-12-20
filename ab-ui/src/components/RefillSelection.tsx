import { useEffect, useState } from 'react'
import { api } from '../api'
import type { RefillItem, RefillJob, RefillPreview, RefillRequest } from '../types'
import { subtitleLabel } from '../releaseUtils'
import StateBlock from './StateBlock'

const previewJobs = new Map<string, string>()

function wait(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    if (signal.aborted) { reject(new DOMException('Aborted', 'AbortError')); return }
    const timer = window.setTimeout(() => { signal.removeEventListener('abort', onAbort); resolve() }, ms)
    function onAbort() { window.clearTimeout(timer); reject(new DOMException('Aborted', 'AbortError')) }
    signal.addEventListener('abort', onAbort, { once: true })
  })
}

function episodeRanges(values: number[]) {
  const episodes = Array.from(new Set(values)).sort((a, b) => a - b)
  const ranges: string[] = []
  for (let i = 0; i < episodes.length; i++) {
    const first = episodes[i]
    while (episodes[i + 1] === episodes[i] + 1) i++
    ranges.push(first === episodes[i] ? String(first) : `${first}–${episodes[i]}`)
  }
  return ranges.join('、') || '—'
}

// 已删除项和包含已有集数的合集始终由用户单独勾选。
function selectableDefaults(items: RefillItem[]) {
  const taken = new Set<number>()
  const result = new Set<string>()
  for (const item of items) {
    if (result.size >= 30) break
    if (!item.selected || item.restore.length || item.overlap.length || !item.episodes.length) continue
    if (item.episodes.some(ep => taken.has(ep))) continue
    result.add(item.id)
    item.episodes.forEach(ep => taken.add(ep))
  }
  return result
}

export default function RefillSelection({ query, busy, onSubmit, onBack }: {
  query: RefillRequest
  busy: boolean
  onSubmit: (token: string, ids: string[]) => void
  onBack: () => void
}) {
  const [preview, setPreview] = useState<RefillPreview | null>(null)
  const [ids, setIds] = useState<Set<string>>(new Set())
  const [attempt, setAttempt] = useState(0)
  const [error, setError] = useState('')
  const [jobState, setJobState] = useState<'queued' | 'running'>('queued')

  useEffect(() => {
    const controller = new AbortController()
    const jobKey = JSON.stringify(query)
    setPreview(null)
    setError('')
    setJobState('queued')
    async function run() {
      try {
        let job: RefillJob | null = null
        const existing = previewJobs.get(jobKey)
        if (existing) {
          try {
            job = await api.refillJob(existing, controller.signal)
            setJobState(job.state === 'running' ? 'running' : 'queued')
          } catch (e) {
            if (controller.signal.aborted) return
            previewJobs.delete(jobKey)
          }
        }
        if (!job) {
          job = await api.previewRefill(query, controller.signal)
          previewJobs.set(jobKey, job.id)
          setJobState(job.state === 'running' ? 'running' : 'queued')
        }
        while (!controller.signal.aborted && job.state !== 'done' && job.state !== 'failed') {
          await wait(650, controller.signal)
          job = await api.refillJob(job.id, controller.signal)
          if (job.state === 'running') setJobState('running')
        }
        if (controller.signal.aborted) return
        previewJobs.delete(jobKey)
        if (job.state === 'failed') throw new Error(job.error || '无法核对网盘')
        const result = job.result as RefillPreview | undefined
        if (!result?.ok || !Array.isArray(result.items)) throw new Error('未能读取预览')
        setIds(selectableDefaults(result.items))
        setPreview(result)
      } catch (e: any) {
        if (!controller.signal.aborted && e?.name !== 'AbortError') {
          previewJobs.delete(jobKey)
          setError(e?.message || '读取目录失败')
        }
      }
    }
    run()
    return () => controller.abort()
  }, [query, attempt])

  if (error) return (
    <StateBlock kind="error" title="无法核对网盘" desc={error}
      action={<button className="btn-primary" onClick={() => setAttempt(n => n + 1)}>重新预览</button>}
      secondary={<button className="btn-secondary" onClick={onBack}>返回片源</button>} />
  )
  if (!preview) return <StateBlock kind="loading"
    title={jobState === 'running' ? '正在后台核对网盘和任务…' : '已加入后台队列，等待核对…'}
    desc="可以返回或切换其他页面，后台任务会继续；完成后重新打开即可查看。" />

  const selected = preview.items.filter(item => ids.has(item.id))
  const episodes = new Set(selected.flatMap(item => item.episodes))
  const covered = preview.missing.filter(ep => episodes.has(ep)).length
  const overlaps = new Set(selected.flatMap(item => item.overlap))
  const restores = new Set(selected.flatMap(item => item.restore))
  const filters = [query.group, query.resolution, subtitleLabel(query.subtitle)].filter(Boolean).join(' · ')
  const rows = [
    ['网盘已有', preview.present, 'text-state-ok'],
    ['正在处理', preview.pending, 'text-state-info'],
    ['确认缺少', preview.missing, 'text-brand-200'],
    ['暂无片源', preview.unavailable, 'text-state-warn'],
  ] as const
  return (
    <>
      <div className="grid min-h-0 flex-1 grid-cols-1 content-start overflow-y-auto overscroll-contain md:grid-cols-[minmax(244px,32%)_minmax(0,1fr)] md:grid-rows-1 md:overflow-hidden">
        <div className="min-w-0 border-b border-line-1 px-4 py-4 md:overflow-y-auto md:border-b-0 md:border-r md:p-5">
          <h3 className="text-base font-semibold text-white">第 {preview.season} 季 · {preview.total ? `共 ${preview.total} 集` : '总集数待确认'}</h3>
          <p className="mt-1 break-all text-xs leading-5 text-fg-3">{preview.folder || '目录待确认'}</p>
          {preview.total && preview.total <= 60 ? (
            <div className="mt-4 grid grid-cols-6 gap-1.5 tabular-nums" aria-label="各集状态">
              {Array.from({ length: preview.total }, (_, i) => {
                const ep = i + 1
                const status = preview.present.includes(ep) ? ['已有', 'bg-state-ok/10 text-state-ok']
                  : preview.pending.includes(ep) ? ['处理中', 'bg-state-info/10 text-state-info']
                  : preview.unavailable.includes(ep) ? ['暂无片源', 'bg-state-warn/10 text-state-warn']
                  : preview.missing.includes(ep) ? ['缺少', 'bg-brand-500/20 text-brand-200']
                  : ['待确认', 'bg-surface-3 text-fg-3']
                return <span key={ep} title={`第 ${ep} 集 · ${status[0]}`}
                  className={`rounded-md py-1.5 text-center text-xs font-medium ${status[1]} ${episodes.has(ep) ? 'ring-1 ring-inset ring-brand-300' : ''}`}>
                  <span className="sr-only">{status[0]} </span>{String(ep).padStart(2, '0')}
                </span>
              })}
            </div>
          ) : null}
          <dl className="mt-4 space-y-2">
            {rows.map(([label, values, color]) => (
              <div className="flex gap-3 text-[13px]" key={label}>
                <dt className="shrink-0 text-fg-3">{label}</dt>
                <dd className={`min-w-0 flex-1 break-words text-right tabular-nums ${color}`}>{episodeRanges(values)}</dd>
              </div>
            ))}
          </dl>
          {!!(preview.unknown.length || preview.warnings.length) && (
            <div role="status" className="mt-4 space-y-1 break-all rounded-xl bg-state-warn/10 p-3 text-xs leading-5 text-state-warn">
              {preview.warnings.map((w,i) => <p key={i}>{w}</p>)}
              {!!preview.unknown.length && <details>
                <summary className="cursor-pointer">待确认 · {preview.unknown.length} 项</summary>
                {preview.unknown.map((v, i) => <p className="mt-1 break-all" key={i}>{v}</p>)}
              </details>}
            </div>
          )}
        </div>
        <div className="min-w-0 px-4 py-4 md:overflow-y-auto md:p-5">
          <div className="mb-3 flex items-center gap-2">
            <div className="min-w-0 flex-1">
              <h3 className="text-sm font-medium text-white">可选资源 · {preview.items.length} 条</h3>
              <p className="mt-1 break-all text-xs text-fg-3">{filters || '全部片源'} · 核对整季，不创建订阅</p>
            </div>
            {!!preview.items.length && <button disabled={busy} className="row-action shrink-0" onClick={() => setIds(ids.size ? new Set() : selectableDefaults(preview.items))}>
              {ids.size ? '清空选择' : '恢复推荐'}
            </button>}
          </div>
          {preview.items.length === 0 && <StateBlock kind="empty"
            title={preview.missing.length ? '暂无可补齐的资源' : '没有可提交的资源'}
            desc={preview.missing.length ? '返回片源，调整筛选后再核对。' : '请查看本季的核对结果。'} />}
          <div className="space-y-2">
            {preview.items.map(item => {
              const checked = ids.has(item.id)
              const conflict = !checked && item.episodes.some(ep => episodes.has(ep))
              const disabled = busy || !item.episodes.length || (!checked && ids.size >= 30) || conflict
              return (
                <label key={item.id} className={`flex gap-3 rounded-xl px-3 py-3 transition-colors ${checked ? 'bg-brand-500/15 ring-1 ring-inset ring-brand-400/50' : 'bg-surface-2'} ${disabled ? 'cursor-not-allowed opacity-60' : 'cursor-pointer hover:bg-surface-4'}`}>
                  <input type="checkbox" className="mt-0.5 h-5 w-5 shrink-0 accent-brand-400" checked={checked} disabled={disabled}
                    onChange={() => {
                      const next = new Set(ids)
                      if (checked) next.delete(item.id)
                      else next.add(item.id)
                      setIds(next)
                    }} />
                  <span className="min-w-0 space-y-1">
                    <span className="block break-words text-[13px] font-medium text-white">
                      第 {episodeRanges(item.episodes)} 集
                      <span className="ml-2 text-xs font-normal text-brand-200">
                        {[item.group, item.resolution, item.size ? `${(item.size / 1024 ** 3).toFixed(2)} GB` : ''].filter(Boolean).join(' · ')}
                      </span>
                    </span>
                    <span className="block break-all text-xs leading-5 text-fg-2">{item.title}</span>
                    {!!item.restore.length && <span className="block text-xs leading-5 text-state-warn">第 {episodeRanges(item.restore)} 集曾完成，现在未找到。勾选后将重新提交。</span>}
                    {!!item.overlap.length && <span className="block text-xs leading-5 text-state-warn">整包转存，与第 {episodeRanges(item.overlap)} 集重叠。</span>}
                    {conflict && <span className="block text-xs text-fg-2">与已选资源重叠，先取消对应选择。</span>}
                  </span>
                </label>
              )
            })}
          </div>
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2 border-t border-line-2 bg-[#141417] p-4 pb-[max(1rem,env(safe-area-inset-bottom))] md:px-5">
        <div aria-live="polite" className="min-w-0 flex-auto text-xs leading-5 text-fg-2">
          <p>选中 <b className="text-white">{ids.size}</b> 条 · 覆盖 {covered} 集{preview.items.length > 30 && ' · 每批最多 30 条'}</p>
          {!!(overlaps.size || restores.size) && <p className="text-state-warn">含 {overlaps.size} 集重叠、{restores.size} 集补回</p>}
        </div>
        <button disabled={busy} className="btn-secondary btn-sm min-h-10" onClick={onBack}>返回片源</button>
        <button disabled={busy || !ids.size || !preview.token || ids.size > 30} className="btn-primary min-h-10" onClick={() => onSubmit(preview.token, [...ids])}>
          {busy ? '提交中…' : `提交 ${ids.size} 条`}
        </button>
      </div>
    </>
  )
}
