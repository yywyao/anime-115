import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { useToast } from '../App'
import ConfirmDialog from './ConfirmDialog'
import HelpTip from './HelpTip'
import type { UpdateStatus } from '../types'

function fmtAge(ts?: number) {
  if (!ts) return ''
  const diff = Math.max(0, Date.now() / 1000 - ts)
  if (diff < 60) return '刚刚'
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`
  return `${Math.floor(diff / 86400)} 天前`
}

function fmtUntil(ts?: number) {
  if (!ts) return ''
  const diff = Math.max(0, ts - Date.now() / 1000)
  if (diff < 60) return '不到 1 分钟'
  if (diff < 3600) return `${Math.ceil(diff / 60)} 分钟`
  return `${Math.ceil(diff / 3600)} 小时`
}

export default function SystemUpdateCard() {
  const toast = useToast()
  const [st, setSt] = useState<UpdateStatus | null>(null)
  const [checking, setChecking] = useState(false)
  const [savingPref, setSavingPref] = useState(false)
  const [confirm, setConfirm] = useState<'update' | 'rollback' | null>(null)
  const [confirmBusy, setConfirmBusy] = useState(false)
  const timerRef = useRef<number | null>(null)

  const load = useCallback(async () => {
    try {
      const data = await api.systemUpdate()
      setSt(data)
    } catch {
      /* 静默，下次重试 */
    }
  }, [])

  useEffect(() => {
    load()
  }, [load])

  useEffect(() => {
    if (!st?.busy) return
    timerRef.current = window.setInterval(load, 2000)
    return () => {
      if (timerRef.current) window.clearInterval(timerRef.current)
    }
  }, [st?.busy, load])

  async function check() {
    setChecking(true)
    try {
      const r = await api.checkUpdate()
      setSt(r)
      if (r.last_error) {
        toast.push(`GitHub 暂不可达：${r.last_error}`, 'err')
      } else if (r.has_update) {
        toast.push(`发现新版本 v${r.latest}`, 'ok')
      } else {
        toast.push('当前已是最新版本', 'ok')
      }
    } catch (e: any) {
      toast.push(e?.message || '检查更新失败', 'err')
    } finally {
      setChecking(false)
    }
  }

  async function toggleAuto() {
    if (!st || savingPref) return
    setSavingPref(true)
    try {
      const r = await api.saveUpdatePrefs(!st.auto_update)
      setSt(r)
      toast.push(r.auto_update ? '已开启自动更新' : '已关闭自动更新', 'ok')
    } catch (e: any) {
      toast.push(e?.message || '保存失败', 'err')
    } finally {
      setSavingPref(false)
    }
  }

  async function runConfirm() {
    if (!confirm || !st) return
    setConfirmBusy(true)
    try {
      const r = confirm === 'update' ? await api.applyUpdate(st.latest || undefined) : await api.rollbackUpdate()
      setSt(r)
      toast.push(confirm === 'update' ? '已提交更新请求，等待宿主机助手执行' : '已提交回退请求，等待宿主机助手执行', 'info')
      setConfirm(null)
    } catch (e: any) {
      toast.push(e?.message || '提交失败', 'err')
    } finally {
      setConfirmBusy(false)
    }
  }

  const busy = !!st?.busy
  const helper = !!st?.helper_installed
  const stateText: Record<string, string> = {
    idle: '',
    pending: '等待宿主机更新助手处理…',
    running: '正在更新，请稍候…',
    updating: '正在构建并切换版本…',
    rolling_back: '正在回退版本…',
    success: st?.message || '操作已完成',
    error: st?.message || '操作失败',
  }
  const stateCls =
    st?.state === 'error' ? 'text-state-err' : st?.state === 'success' ? 'text-state-ok' : 'text-brand-300'

  return (
    <section className="card mb-4" data-testid="system-update-card">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-1">
          <h2 className="section-title">系统更新</h2>
          <HelpTip topic="systemUpdate" />
        </div>
        <span className="rounded-md bg-surface-3 px-2 py-1 font-mono text-[11px] text-fg-2">
          v{st?.current || '4.4.5'} · 本地版 01
        </span>
      </div>

      <p className="mb-3 text-sm leading-6 text-fg-2">
        当前使用定制版本。可以检查上游更新，直接安装或开启自动更新会覆盖本地改动。
      </p>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[12px] text-fg-3">
        <span className={helper ? 'text-state-ok' : 'text-fg-4'}>
          {helper ? '● 宿主机更新助手已连接' : '○ 未检测到宿主机更新助手（仅可检查更新）'}
        </span>
        {st?.checked_at ? <span>上次成功检查：{fmtAge(st.checked_at)}</span> : null}
        {st?.stale && st.latest ? <span className="text-amber-300">（结果可能已过期）</span> : null}
      </div>

      {st?.last_error ? (
        <div
          data-testid="update-check-error"
          className="mt-3 rounded-xl border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-[11.5px] leading-5 text-amber-200"
        >
          <div className="font-medium">GitHub 当前不可用：{st.last_error}</div>
          <div className="mt-1 text-amber-200/80">
            这通常是网络限制或匿名 API 限流，不影响搜索、详情、收藏等核心功能。
            {st.next_retry_at ? `将在约 ${fmtUntil(st.next_retry_at)}后自动重试。` : ''}
            {st.latest ? ' 下方仍保留上次成功检查到的版本信息。' : ' 可稍后点击“检查更新”重试，或在环境中配置镜像/代理与 GitHub Token。'}
          </div>
        </div>
      ) : null}

      {st?.latest ? (
        <div className="mt-3 rounded-xl bg-surface-0/60 p-3">
          <div className="flex flex-wrap items-center gap-2 text-[13px]">
            <span className="font-medium text-fg-1">最新版本 v{st.latest}</span>
            {st.has_update ? (
              <span className="rounded-md bg-brand-500/20 px-1.5 py-0.5 text-[11px] text-brand-200">有可用更新</span>
            ) : (
              <span className="text-[11px] text-state-ok">已是最新</span>
            )}
            <a
              href={st.release_url}
              target="_blank"
              rel="noopener noreferrer"
              className="ml-auto inline-flex min-h-[32px] items-center text-[11.5px] text-fg-3 underline-offset-2 hover:text-fg-1 hover:underline"
            >
              查看 Release
            </a>
          </div>
          {st.release_notes ? (
            <details className="mt-2 text-[11.5px] text-fg-3">
              <summary className="cursor-pointer select-none hover:text-fg-1">更新说明</summary>
              <pre className="mt-2 max-h-40 overflow-y-auto whitespace-pre-wrap rounded-lg bg-surface-2 p-2 font-sans leading-5">
                {st.release_notes}
              </pre>
            </details>
          ) : null}
        </div>
      ) : (
        <p className="mt-3 text-[12px] text-fg-3">点击「检查更新」从 GitHub 获取最新版本信息。</p>
      )}

      {st?.state && st.state !== 'idle' ? (
        <div className={`mt-3 flex items-start gap-2 text-[12px] ${stateCls}`}>
          {busy ? (
            <span className="mt-0.5 h-3.5 w-3.5 shrink-0 animate-spin rounded-full border-2 border-brand-500/30 border-t-brand-400" aria-hidden="true" />
          ) : null}
          <span>{stateText[st.state] || st.message}</span>
        </div>
      ) : null}

      {st?.log_tail && (st.state === 'error' || st.state === 'success') ? (
        <details className="mt-2 text-[11px] text-fg-4">
          <summary className="cursor-pointer select-none hover:text-fg-2">执行日志摘要</summary>
          <pre className="mt-1 max-h-32 overflow-y-auto whitespace-pre-wrap rounded-lg bg-surface-0/70 p-2 font-mono leading-4">
            {st.log_tail}
          </pre>
        </details>
      ) : null}

      <div className="mt-3 flex flex-wrap items-center gap-2">
        <button className="btn-secondary btn-sm" onClick={check} disabled={checking || busy}>
          {checking ? '检查中…' : '检查更新'}
        </button>
        <button
          className="btn-primary btn-sm"
          onClick={() => setConfirm('update')}
          disabled={!st?.has_update || busy || !helper}
          title={!helper ? '安装宿主机更新助手后可一键更新' : !st?.has_update ? '当前没有可用更新' : ''}
        >
          {busy && st?.action === 'update' ? '更新中…' : '立即更新'}
        </button>
        <button
          className="btn-ghost btn-sm"
          onClick={() => setConfirm('rollback')}
          disabled={!st?.previous_version || busy || !helper}
          title={!st?.previous_version ? '暂无可回退的上一版本' : `回退到 v${st.previous_version}`}
        >
          回退上一版本{st?.previous_version ? ` (v${st.previous_version})` : ''}
        </button>
      </div>

      <div className="mt-3 flex items-center justify-between gap-3 border-t border-line-1 pt-3">
        <div>
          <div className="text-[12.5px] text-fg-2">自动更新</div>
          <div className="mt-0.5 text-[11px] leading-5 text-fg-4">每日检查一次，有新版本时自动升级；失败会自动回滚。默认关闭。</div>
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={!!st?.auto_update}
          aria-label="自动更新"
          disabled={savingPref || !st}
          onClick={toggleAuto}
          className={`relative inline-flex h-8 w-12 shrink-0 items-center rounded-full transition-colors ${
            st?.auto_update ? 'bg-brand-500' : 'bg-surface-4'
          } disabled:opacity-50`}
        >
          <span
            className={`absolute left-0 top-1 h-6 w-6 rounded-full bg-white shadow transition-transform ${
              st?.auto_update ? 'translate-x-[20px]' : 'translate-x-1'
            }`}
          />
        </button>
      </div>

      <ConfirmDialog
        open={confirm !== null}
        title={confirm === 'rollback' ? '回退到上一版本？' : `更新到 v${st?.latest || ''}？`}
        desc={
          confirm === 'rollback'
            ? `将恢复 v${st?.previous_version || ''} 的服务端与前端文件，并重启 Web 服务；期间页面会短暂不可用。`
            : '将从 GitHub Release 下载并部署新版本，自动备份当前版本；若健康检查失败会自动回滚。'
        }
        confirmText={confirm === 'rollback' ? '确认回退' : '确认更新'}
        danger={confirm === 'rollback'}
        busy={confirmBusy}
        onCancel={() => !confirmBusy && setConfirm(null)}
        onConfirm={runConfirm}
      />
    </section>
  )
}
