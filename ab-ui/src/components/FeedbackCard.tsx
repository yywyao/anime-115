import { useState } from 'react'
import { api } from '../api'
import { useToast } from '../App'
import Modal from './Modal'
import { recentBrowserErrors } from '../errorLog'
import type { FeedbackReport } from '../types'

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
  const [report, setReport] = useState<FeedbackReport | null>(null)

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
      const r = await api.createFeedback({
        category,
        title: title.trim(),
        description: description.trim(),
        steps: steps.trim(),
        expected: expected.trim(),
        contact: contact.trim(),
        page_url: window.location.href,
        user_agent: navigator.userAgent,
        browser_errors: recentBrowserErrors(),
      })
      setReport(r)
      toast.push('已生成脱敏诊断报告', 'ok')
    } catch (e: any) {
      toast.push(e?.message || '生成反馈失败', 'err')
    } finally {
      setBusy(false)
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

  function downloadReport() {
    if (!report) return
    const blob = new Blob([report.full_markdown], { type: 'text/markdown;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    const stamp = new Date().toISOString().replace(/\W/g, '').slice(0, 12)
    a.href = url
    a.download = `anime115-feedback-${stamp}.md`
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(url)
    toast.push('已下载诊断报告', 'ok')
  }

  return (
    <section className="card mb-4" data-testid="feedback-card">
      <div className="mb-2 flex items-center justify-between gap-3">
        <h2 className="section-title">帮助与反馈</h2>
        <span className="text-[11px] text-fg-4">GitHub Issues</span>
      </div>
      <p className="text-[12px] leading-5 text-fg-3">
        遇到问题或有功能建议？生成一份自动脱敏的诊断报告，打开 GitHub 预填 Issue 页面确认提交；不会上传密码、Cookie、Token 等敏感信息。
      </p>
      <div className="mt-3 flex flex-wrap gap-2">
        <button
          className="btn-secondary btn-sm"
          onClick={() => {
            reset()
            setOpen(true)
          }}
        >
          反馈问题 / 提建议
        </button>
      </div>

      <Modal
        open={open}
        onClose={() => !busy && setOpen(false)}
        title="反馈到 GitHub"
        width="max-w-2xl"
        footer={
          <>
            <button className="btn-ghost" onClick={() => setOpen(false)} disabled={busy}>
              关闭
            </button>
            <button className="btn-primary" onClick={generate} disabled={busy}>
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
                {report.truncated && <span className="text-[11px] text-brand-300">Issue 链接内容较长已截断，完整报告请复制/下载</span>}
              </div>
              <pre
                data-testid="feedback-preview"
                className="max-h-64 overflow-y-auto whitespace-pre-wrap break-words rounded-xl bg-surface-0/70 p-3 text-[11.5px] leading-5 text-fg-3"
              >
                {report.issue_body}
              </pre>
              <div className="mt-3 flex flex-wrap gap-2">
                <a
                  href={report.issue_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="btn-primary btn-sm"
                  data-testid="feedback-github-link"
                >
                  打开 GitHub 提交 Issue
                </a>
                <button className="btn-secondary btn-sm" onClick={copyReport}>复制完整报告</button>
                <button className="btn-ghost btn-sm" onClick={downloadReport}>下载诊断报告</button>
              </div>
              <p className="mt-2 text-[11px] leading-5 text-fg-4">
                将打开 GitHub 新 Issue 页面并预填标题和正文，登录你的 GitHub 账号后点击提交即可。报告已隐藏密码、Cookie、Token、邮箱、域名、IP 和服务器路径。
              </p>
            </div>
          )}
        </div>
      </Modal>
    </section>
  )
}