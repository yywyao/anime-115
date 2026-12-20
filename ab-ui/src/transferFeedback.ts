import type { CheckResult, SubscribeResponse, TransferResponse, TransferResult } from './types'

type Tone = 'ok' | 'info' | 'err'

export function isUnconfirmed(state?: string) {
  return state === 'unknown' || state === 'uncertain' || state === 'submitting'
}

export const TASK_STATES: Record<string, { text: string; cls: string }> = {
  submitting: { text: '提交中', cls: 'text-state-info' },
  submitted: { text: '已提交', cls: 'text-state-info' },
  running: { text: '转存中', cls: 'text-state-info' },
  downloading: { text: '下载中', cls: 'text-state-info' },
  organizing: { text: '整理中', cls: 'text-brand-300' },
  renamed: { text: '已改名', cls: 'text-brand-300' },
  done: { text: '已完成', cls: 'text-state-ok' },
  rename_failed: { text: '整理失败', cls: 'text-state-err' },
  failed: { text: '失败', cls: 'text-state-err' },
  canceled: { text: '已取消', cls: 'text-fg-3' },
  unknown: { text: '待核对', cls: 'text-state-warn' },
  uncertain: { text: '待核对', cls: 'text-state-warn' },
}

export function rowStatus(row: TransferResult) {
  if (isUnconfirmed(row.state)) return '待核对'
  if (!row.ok) return row.state === 'rename_failed' ? '整理失败' : '提交失败'
  if (row.duplicate) return '已跳过重复项'
  return row.state === 'done' ? '已完成' : '已提交'
}

export function transferSummary(response: TransferResponse): [string, Tone] {
  const rows = response.results || []
  const submitted = response.submitted ?? rows.filter(r => r.ok && !r.duplicate && !isUnconfirmed(r.state)).length
  const failed = response.failed ?? rows.filter(r => !r.ok && !isUnconfirmed(r.state)).length
  const uncertain = response.uncertain ?? rows.filter(r => isUnconfirmed(r.state)).length
  const duplicates = response.duplicates ?? rows.filter(r => r.duplicate && r.ok && !isUnconfirmed(r.state)).length
  const summary = [
    submitted && `已提交 ${submitted} 条`,
    failed && `失败 ${failed} 条`,
    uncertain && `待核对 ${uncertain} 条`,
    duplicates && `重复 ${duplicates} 条`,
  ].filter(Boolean).join(' · ')
  const error = failed || (!response.ok && !uncertain)
  const incomplete = !summary && !response.message && !Array.isArray(response.results)
    && response.submitted == null && response.failed == null && response.uncertain == null && response.duplicates == null
  // 不把无法识别的响应（例如旧接口契约不一致）直接渲染成“提交失败”，避免误导用户重复提交。
  if (incomplete) return ['未收到明确结果，请先查看任务记录', 'info']
  const text = summary || response.message || (error ? '提交失败' : '没有新增任务')
  return [text, error ? 'err' : uncertain || !submitted ? 'info' : 'ok']
}

export function subscriptionSaved(r: SubscribeResponse) {
  return !r.subscription?.removed && (r.saved ?? Boolean(r.subscription?.id))
}

export function checkSummary(r: CheckResult): [string, Tone] {
  const rows = r.items || []
  const failed = r.failed ?? rows.reduce((sum, item) => sum + (item.failed || 0), 0)
  const duplicates = r.duplicates ?? rows.reduce((sum, item) => sum + (item.duplicates || 0), 0)
  const uncertain = r.uncertain ?? rows.reduce((sum, item) => sum + (item.uncertain || 0), 0)
  const error = rows.find(item => item.error)?.error
  const desc = [
    r.submitted && `已提交 ${r.submitted} 条`,
    failed && `失败 ${failed} 条`,
    uncertain && `待核对 ${uncertain} 条`,
    duplicates && `重复 ${duplicates} 条`,
    error,
  ].filter(Boolean).join(' · ')
  if (error || failed || !r.ok) return [desc || '检查失败', 'err']
  return [desc || '暂无新集', r.submitted && !uncertain ? 'ok' : 'info']
}

export function submissionError(err: unknown) {
  const status = (err as { status?: number })?.status
  if (status && status >= 400 && status < 500 && status !== 408) {
    return err instanceof Error ? err.message : '提交失败'
  }
  return '未收到明确结果，请先核对任务记录，避免重复提交。'
}
