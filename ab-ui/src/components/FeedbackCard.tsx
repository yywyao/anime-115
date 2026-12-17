import { useEffect, useState } from 'react'
import { api } from '../api'
import { useToast } from '../App'
import Modal from './Modal'
import { recentBrowserErrors } from '../errorLog'
import type { FeedbackConfig, FeedbackReport, FeedbackReportMeta } from '../types'

function buildPayload(category: string, title: string, description: string, steps: string, expected: string, contact: string) {
  return {
    category,
    title: title.trim(),
    description: description.trim(),
    steps: steps.trim(),
    expected: expected.trim(),
    contact: contact.trim(),
    page_url: window.location.href,
    user_agent: navigator.userAgent,
    browser_errors: recentBrowserErrors(),
  }
}

export default function FeedbackCard() {
  const toast = useToast()
  const [open, setOpen] = useState(false)
  const [category, setCategory] = useState('bug')
  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const [steps, setSteps] = useState('')
  const [expected, setExpected] = useState('')
  const [contact, setContact] = useState('')
  const [busy, setBusy] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [report, setReport] = useState<FeedbackReport | null>(null)
  const [cfg, setCfg] = useState<FeedbackConfig | null>(null)
  const [reports, setReports] = useState<FeedbackReportMeta[]>([])
  const [token, setToken] = useState('')
  const [cfgOpen, setCfgOpen] = useState(false)
  const [reportsOpen, setReportsOpen] = useState(false)
  const [savingCfg, setSavingCfg] = useState(false)

  async function refreshMeta() {
    try {
      const [c, r] = await Promise.all([api.feedbackConfig(), api.feedbackReports()])
      setCfg(c)
      setReports(r.items || [])
    } catch {
      /* 设置页初始化失败不阻塞反馈 */
    }
  }

  useEffect(() => {
    refreshMeta()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  function reset() {
    setCategory('bug')
    setTitle('')
    setDescription('')
    setSteps('')
    setExpected('')
    setContact('')
    setReport(null)
  }

  async function generate() {
    if (!title.trim() && !description.trim()) {
      toast.push('请至少填写标题或问题描述', 'err')
      return
    }
    setBusy(true)
    try {
      const payload = buildPayload(category, title, description, steps, expected, contact)
      const r = await api.createFeedback(payload)
      setReport(r)
      refreshMeta()
      toast.push('已生成脱敏诊断报告并保存到本地', 'ok')
    } catch (e: any) {
      toast.push(e?.message || '生成反馈失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  async function submitToGithub() {
    if (!title.trim() && !description.trim()) {
      toast.push('请至少填写标题或问题描述', 'err')
      return
    }
    setSubmitting(true)
    try {
      const payload = buildPayload(category, title, description, steps, expected, contact)
      const r = await api.submitFeedback(payload)
      setReport(r)
      refreshMeta()
      if (r.submitted) toast.push(r.message || '已创建 GitHub Issue', 'ok')
      else if (r.reason === 'not_configured') toast.push('未配置 GitHub Token，已保存本地诊断报告', 'err')
      else toast.push(r.message || '提交失败，已保存本地报告', 'err')
    } catch (e: any) {
      toast.push(e?.message || '提交反馈失败', 'err')
    } finally {
      setSubmitting(false)
    }
  }

  async function copyReport() {
    if (!report) return
    try {
      await navigator.clipboard.writeText(report.full_markdown)
      toast.push('已复制完整报告', 'ok')
    } catch {
      toast.push('复制失败，请使用下载报告', 'err')
    }
  }

  function downloadText(text: string, filename: string) {
    const blob = new Blob([text], { type: 'text/markdown;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(url)
  }

  function downloadReport() {
    if (!report) return
    const stamp = new Date().toISOString().replace(/\W/g, '').slice(0, 12)
    downloadText(report.full_markdown, `anime115-feedback-${stamp}.md`)
    toast.push('已下载诊断报告', 'ok')
  }

  async function downloadSaved(id: string) {
    try {
      const data = await api.feedbackReport(id)
      downloadText(data.markdown || '', `anime115-feedback-${id}.md`)
      toast.push('已下载诊断报告', 'ok')
    } catch (e: any) {
      toast.push(e?.message || '读取诊断报告失败', 'err')
    }
  }

  async function saveConfig(clear = false) {
    if (!clear && !token.trim()) {
      toast.push('请填写 GitHub Token', 'err')
      return
    }
    setSavingCfg(true)
    try {
      const res = await api.saveFeedbackConfig(clear ? '' : token.trim(), clear)
      setCfg(res)
      if (!clear) setToken('')
      toast.push(res.message || (clear ? '已清除 GitHub Token' : '已保存'), res.verified === false && !clear ? 'err' : 'ok')
    } catch (e: any) {
      toast.push(e?.message || '保存 GitHub 配置失败', 'err')
    } finally {
      setSavingCfg(false)
    }
  }

  return (
    <section className="card mb-4" data-testid="feedback-card">
      <div className="mb-2 flex items-center justify-between gap-3">
        <h2 className="section-title">帮助与反馈</h2>
        <span className="text-[11px] text-fg-4">GitHub Issues</span>
      </div>
      <p className="text-[12px] leading-5 text-fg-3">
        遇到问题或有功能建议？生成一份自动脱敏的诊断报告：可配置 GitHub Token 直接创建 Issue，或在未配置时复制/下载报告、打开 GitHub 预填页面手动提交。报告会包含服务端最近错误、最近失败 API 和采集器错误摘要，不会上传密码、Cookie、Token 等敏感信息。
      </p>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <button
          className="btn-secondary btn-sm"
          onClick={() => {
            reset()
            setOpen(true)
            refreshMeta()
          }}
        >
          反馈问题 / 提建议
        </button>
        <button className="btn-ghost btn-sm" type="button" onClick={() => setCfgOpen((v) => !v)}>
          GitHub 提交设置{cfg?.configured ? `（已配置${cfg.token_hint}）` : '（未配置）'}
        </button>
        <button className="btn-ghost btn-sm" type="button" onClick={() => { setReportsOpen((v) => !v); refreshMeta() }}>
          最近诊断报告{reports.length ? ` (${reports.length})` : ''}
        </button>
      </div>

      {cfgOpen && (
        <div className="mt-3 rounded-xl border border-line-1 bg-surface-0/50 p-3" data-testid="feedback-config">
          <div className="text-[12px] font-medium text-fg-1">GitHub Token（可选）</div>
          <p className="mt-1 text-[11px] leading-5 text-fg-4">
            使用拥有本仓库 Issues 读写权限的 Fine-grained PAT 后，点击“直接提交到 GitHub”会由服务端创建 Issue。Token 只保存在服务端配置中，不会返回到页面或写入报告；未填写时仍可下载报告或打开预填页面手动提交。
          </p>
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <input
              id="fb-github-token"
              type="password"
              autoComplete="off"
              className="input min-w-[200px] flex-1"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              placeholder={cfg?.configured ? `已配置 ${cfg.token_hint}，输入新 Token 可替换` : 'github_pat_… 或 ghp_…'}
            />
            <button className="btn-primary btn-sm min-h-[36px]" type="button" disabled={savingCfg} onClick={() => saveConfig(false)}>
              {savingCfg ? '保存中…' : '保存并校验'}
            </button>
            {cfg?.configured && cfg.source === 'settings' && (
              <button className="btn-ghost btn-sm min-h-[36px]" type="button" disabled={savingCfg} onClick={() => saveConfig(true)}>
                清除 Token
              </button>
            )}
          </div>
        </div>
      )}

      {reportsOpen && (
        <div className="mt-3 rounded-xl border border-line-1 bg-surface-0/50 p-3" data-testid="feedback-reports">
          <div className="mb-2 text-[12px] font-medium text-fg-1">最近保存的诊断报告（仅本机管理员可见）</div>
          {reports.length === 0 ? (
            <p className="text-[11px] text-fg-4">暂无报告，生成反馈后会自动保存到服务端 state/feedback 目录。</p>
          ) : (
            <ul className="space-y-1.5">
              {reports.slice(0, 8).map((r) => (
                <li key={r.id} className="flex flex-wrap items-center justify-between gap-2 text-[11.5px] text-fg-3">
                  <span className="min-w-0 truncate">{r.generated_at || r.id} · {r.title}{r.submitted ? ' · 已提交' : ''}</span>
                  <button className="btn-ghost btn-sm min-h-[32px]" type="button" onClick={() => downloadSaved(r.id)}>下载</button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      <Modal
        open={open}
        onClose={() => !busy && !submitting && setOpen(false)}
        title="反馈到 GitHub"
        width="max-w-2xl"
        footer={
          <>
            <button className="btn-ghost" onClick={() => setOpen(false)} disabled={busy || submitting}>
              关闭
            </button>
            <button className="btn-primary" onClick={generate} disabled={busy || submitting}>
              {busy ? '生成中…' : report ? '重新生成预览' : '生成脱敏报告'}
            </button>
          </>
        }
      >
        <div className="space-y-3">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-[160px_1fr]">
            <div>
              <label className="label" htmlFor="fb-category">类型</label>
              <select id="fb-category" className="input" value={category} onChange={(e) => setCategory(e.target.value)}>
                <option value="bug">问题反馈</option>
                <option value="feature">功能建议</option>
                <option value="other">其他</option>
              </select>
            </div>
            <div>
              <label className="label" htmlFor="fb-title">标题</label>
              <input
                id="fb-title"
                className="input"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="例如：搜索加载较慢"
                maxLength={120}
              />
            </div>
          </div>
          <div>
            <label className="label" htmlFor="fb-desc">问题描述（必填）</label>
            <textarea
              id="fb-desc"
              className="input min-h-[88px] resize-y"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="发生了什么？在哪个页面？"
            />
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label className="label" htmlFor="fb-steps">复现步骤（可选）</label>
              <textarea
                id="fb-steps"
                className="input min-h-[64px] resize-y"
                value={steps}
                onChange={(e) => setSteps(e.target.value)}
                placeholder="1. 打开…&#10;2. 点击…"
              />
            </div>
            <div>
              <label className="label" htmlFor="fb-expected">期望结果（可选）</label>
              <textarea
                id="fb-expected"
                className="input min-h-[64px] resize-y"
                value={expected}
                onChange={(e) => setExpected(e.target.value)}
                placeholder="希望看到什么结果"
              />
            </div>
          </div>
          <div>
            <label className="label" htmlFor="fb-contact">联系方式（可选，会公开在 Issue 中）</label>
            <input
              id="fb-contact"
              className="input"
              value={contact}
              onChange={(e) => setContact(e.target.value)}
              placeholder="建议留空，或在提交前确认脱敏结果"
              maxLength={160}
            />
          </div>

          {report && (
            <div className="border-t border-line-1 pt-3">
              <div className="mb-2 flex flex-wrap items-center gap-2">
                <span className="text-[12px] font-medium text-fg-1">预览（已自动脱敏）</span>
                {report.saved && <span className="text-[11px] text-fg-4">已保存{report.report_id ? `：${report.report_id}` : ''}</span>}
                {report.truncated && <span className="text-[11px] text-brand-300">Issue 链接内容较长已截断，完整报告请复制/下载</span>}
              </div>
              {report.message && (
                <div
                  data-testid="feedback-submit-status"
                  className={`mb-2 rounded-xl border px-3 py-2 text-[12px] leading-5 ${
                    report.submitted ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300' : 'border-amber-500/30 bg-amber-500/10 text-amber-200'
                  }`}
                >
                  {report.message}
                  {report.submitted && report.issue_url_created && (
                    <>
                      {' '}
                      <a className="underline" href={report.issue_url_created} target="_blank" rel="noopener noreferrer">
                        查看 Issue{report.issue_number ? ` #${report.issue_number}` : ''}
                      </a>
                    </>
                  )}
                </div>
              )}
              <pre
                data-testid="feedback-preview"
                className="max-h-64 overflow-y-auto whitespace-pre-wrap break-words rounded-xl bg-surface-0/70 p-3 text-[11.5px] leading-5 text-fg-3"
              >
                {report.issue_body}
              </pre>
              <div className="mt-3 flex flex-wrap gap-2">
                <button
                  type="button"
                  className="btn-primary btn-sm"
                  onClick={submitToGithub}
                  disabled={busy || submitting || !!report.submitted}
                >
                  {submitting ? '提交中…' : report.submitted ? '已提交到 GitHub' : '直接提交到 GitHub'}
                </button>
                <a
                  href={report.issue_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="btn-secondary btn-sm"
                  data-testid="feedback-github-link"
                >
                  打开 GitHub 预填页面
                </a>
                <button className="btn-secondary btn-sm" onClick={copyReport}>复制完整报告</button>
                <button className="btn-ghost btn-sm" onClick={downloadReport}>下载诊断报告</button>
              </div>
              <p className="mt-2 text-[11px] leading-5 text-fg-4">
                未配置 GitHub Token 时不会自动创建 Issue：可打开预填页面并在 GitHub 登录后点击提交，或下载报告交给维护者。已脱敏隐藏密码、Cookie、Token、邮箱、域名、IP 和服务器路径。
              </p>
            </div>
          )}
        </div>
      </Modal>
    </section>
  )
}