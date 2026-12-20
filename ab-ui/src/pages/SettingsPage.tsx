import { useCallback, useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { invalidateCoverCaches } from '../coverCache'
import { useToast } from '../App'
import BangumiCard from '../components/BangumiCard'
import SystemUpdateCard from '../components/SystemUpdateCard'
import FeedbackCard from '../components/FeedbackCard'
import CoverManagerCard from '../components/CoverManagerCard'
import HelpTip from '../components/HelpTip'
import OnboardingCard from '../components/OnboardingCard'
import PosterCacheCard from '../components/PosterCacheCard'
import Icon, { type IconName } from '../components/Icon'
import type { NotifyStatus, PluginStatus } from '../types'

type SettingsTab = 'account' | 'images' | 'subscriptions' | 'system'

const SETTINGS_TABS: { id: SettingsTab; label: string; icon: IconName }[] = [
  { id: 'account', label: '账号与存储', icon: 'settings' },
  { id: 'images', label: '图片与元数据', icon: 'discover' },
  { id: 'subscriptions', label: '订阅与通知', icon: 'collection' },
  { id: 'system', label: '系统与安全', icon: 'status' },
]

function StepList({ status }: { status: PluginStatus }) {
  const steps = status.provision?.steps || []
  if (!steps.length) return null
  return (
    <ul className="mt-3 space-y-1.5">
      {steps.map((s, i) => (
        <li key={i} className="flex items-start gap-2 text-xs">
          <span
            className={`mt-0.5 grid h-4 w-4 shrink-0 place-items-center rounded-full text-[10px] ${
              s.ok ? 'bg-state-ok/20 text-state-ok' : 'bg-surface-4 text-fg-4'
            }`}
            aria-hidden="true"
          >
            {s.ok ? '✓' : '•'}
          </span>
          <span className={s.ok ? 'text-fg-2' : 'text-fg-3'}>
            {s.name}
            {s.message ? <span className="ml-1 text-fg-4">— {s.message}</span> : null}
          </span>
        </li>
      ))}
    </ul>
  )
}

export default function SettingsPage() {
  const toast = useToast()
  const [searchParams, setSearchParams] = useSearchParams()
  const rawTab = searchParams.get('tab')
  const tab: SettingsTab = SETTINGS_TABS.some((t) => t.id === rawTab) ? (rawTab as SettingsTab) : 'account'
  const setTab = (id: SettingsTab) => {
    const next = new URLSearchParams(searchParams)
    next.set('tab', id)
    setSearchParams(next, { replace: true })
  }
  const [status, setStatus] = useState<PluginStatus | null>(null)
  const [ck, setCk] = useState('')
  const [root, setRoot] = useState('anime')
  const [saving, setSaving] = useState(false)
  const [clearing, setClearing] = useState(false)
  const [armClear, setArmClear] = useState(false)
  const [switching, setSwitching] = useState<string | null>(null)
  const [tmdbKey, setTmdbKey] = useState('')
  const [tmdbSet, setTmdbSet] = useState(false)
  const [tmdbSaving, setTmdbSaving] = useState(false)
  const [posterLang, setPosterLang] = useState('none')
  const [backdropLang, setBackdropLang] = useState('none')
  const [prefsSaving, setPrefsSaving] = useState(false)
  const [notify, setNotify] = useState<NotifyStatus | null>(null)
  const [notifyOpen, setNotifyOpen] = useState(false)
  const [ntToken, setNtToken] = useState('')
  const [ntChat, setNtChat] = useState('')
  const [ntBusy, setNtBusy] = useState(false)
  const [ntSending, setNtSending] = useState(false)
  const [notifyPreview, setNotifyPreview] = useState('')
  const [ntEvents, setNtEvents] = useState<string[]>([])
  const [ntQuietStart, setNtQuietStart] = useState('')
  const [ntQuietEnd, setNtQuietEnd] = useState('')
  const [backupText, setBackupText] = useState('')
  const [backupBusy, setBackupBusy] = useState(false)
  const [pwdOld, setPwdOld] = useState('')
  const [pwdNew, setPwdNew] = useState('')
  const [pwdNew2, setPwdNew2] = useState('')
  const [pwdBusy, setPwdBusy] = useState(false)
  const clearTimer = useRef<number | null>(null)

  const load = useCallback(() => {
    api
      .status()
      .then((s) => {
        setStatus(s)
        if (s.root?.path) setRoot(s.root.path)
      })
      .catch(() => {})
    api
      .tmdbStatus()
      .then((r) => {
        setTmdbSet(!!r?.set)
        if (r?.prefs) {
          setPosterLang(r.prefs.poster_lang || 'none')
          setBackdropLang(r.prefs.backdrop_lang || 'none')
        }
      })
      .catch(() => {})
    api.notifyStatus().then((r) => {
      setNotify(r)
      setNtEvents(r.enabled_events || r.events || [])
      setNtQuietStart(r.quiet_start || '')
      setNtQuietEnd(r.quiet_end || '')
    }).catch(() => {})
  }, [])

  async function testNotify() {
    setNtBusy(true)
    try {
      const r = await api.notifyTest()
      setNotifyPreview(r.preview || '')
      toast.push('已生成预览（未实机发送）', 'ok')
    } catch (e: any) {
      toast.push(e?.message || '生成失败', 'err')
    } finally {
      setNtBusy(false)
    }
  }

  async function changePassword() {
    if (!pwdOld) {
      toast.push('请输入原密码', 'err')
      return
    }
    if (pwdNew.length < 4) {
      toast.push('新密码最低 4 位', 'err')
      return
    }
    if (pwdNew !== pwdNew2) {
      toast.push('两次输入的新密码不一致', 'err')
      return
    }
    if (pwdNew === pwdOld) {
      toast.push('新密码不能与原密码相同', 'err')
      return
    }
    setPwdBusy(true)
    try {
      const r = await api.changePassword(pwdOld, pwdNew)
      setPwdOld('')
      setPwdNew('')
      setPwdNew2('')
      const revoked = Number(r?.sessions_revoked || 0)
      toast.push(revoked > 0 ? `密码已修改，其他设备已退出登录（${revoked} 个会话）` : '密码已修改', 'ok')
    } catch (e: any) {
      toast.push(e?.message || '修改密码失败', 'err')
    } finally {
      setPwdBusy(false)
    }
  }

  async function sendTestNotify() {
    setNtSending(true)
    try {
      const r = await api.notifyTestSend()
      if (r.ok) toast.push('测试消息已发送，请查看 Telegram', 'ok')
      else toast.push(r.error || '发送失败', 'err')
    } catch (e: any) {
      toast.push(e?.message || '发送失败', 'err')
    } finally {
      setNtSending(false)
    }
  }

  async function saveNotify(clear: boolean) {
    setNtBusy(true)
    try {
      const r = clear
        ? await api.saveNotifyConfig({ enabled: false, clear: true })
        : await api.saveNotifyConfig({
            enabled: true, token: ntToken.trim(), chat_id: ntChat.trim(),
            events: ntEvents, quiet_start: ntQuietStart, quiet_end: ntQuietEnd,
          })
      setNotify(r)
      if (!clear) {
        setNtEvents(r.enabled_events || ntEvents)
        setNtQuietStart(r.quiet_start || '')
        setNtQuietEnd(r.quiet_end || '')
      }
      if (clear) {
        setNtToken('')
        setNtChat('')
      }
      toast.push(clear ? '已清除通知配置' : '已保存通知配置', 'ok')
    } catch (e: any) {
      toast.push(e?.message || '保存失败', 'err')
    } finally {
      setNtBusy(false)
    }
  }

  async function exportBackup() {
    setBackupBusy(true)
    try {
      const r = await api.exportBackup()
      setBackupText(JSON.stringify(r, null, 2))
      toast.push('已导出业务配置（不含 Cookie 与密钥）', 'ok')
    } catch (e: any) {
      toast.push(e?.message || '导出失败', 'err')
    } finally { setBackupBusy(false) }
  }

  async function importBackup(apply: boolean) {
    setBackupBusy(true)
    try {
      const parsed = JSON.parse(backupText || '{}')
      const data = parsed.data || parsed
      const r = await api.importBackup(data, apply)
      toast.push(apply ? `已恢复：${r.preview.keys.join('、') || '无字段'}` : `校验通过：${r.preview.rules} 条规则 / ${r.preview.subscriptions} 条订阅，确认后再次点击恢复`, 'ok')
      if (apply) load()
    } catch (e: any) {
      toast.push(e?.message || '导入失败，请检查 JSON 格式', 'err')
    } finally { setBackupBusy(false) }
  }

  async function saveTmdbPrefs() {
    setPrefsSaving(true)
    try {
      const r = await api.saveTmdbPrefs(posterLang, backdropLang)
      setPosterLang(r?.prefs?.poster_lang || posterLang)
      setBackdropLang(r?.prefs?.backdrop_lang || backdropLang)
      invalidateCoverCaches()
      toast.push('图片语言偏好已保存，立即生效', 'ok')
    } catch (e: any) {
      toast.push(e?.message || '保存失败', 'err')
    } finally {
      setPrefsSaving(false)
    }
  }

  async function saveTmdb() {
    const key = tmdbKey.trim()
    if (!key) {
      toast.push('请粘贴 TMDB API Key 或读取令牌', 'err')
      return
    }
    setTmdbSaving(true)
    try {
      await api.saveTmdb(key)
      invalidateCoverCaches()
      setTmdbKey('')
      setTmdbSet(true)
      toast.push('TMDB 校验通过，已保存', 'ok')
    } catch (e: any) {
      toast.push(e?.message || 'TMDB 校验失败', 'err')
    } finally {
      setTmdbSaving(false)
    }
  }

  useEffect(() => {
    load()
  }, [load])

  // 配置进行中轮询
  useEffect(() => {
    if (!status?.provision?.running) return
    const t = setInterval(load, 1500)
    return () => clearInterval(t)
  }, [status?.provision?.running, load])

  async function saveCk() {
    if (!ck.trim()) {
      toast.push('请粘贴 115 Cookie', 'err')
      return
    }
    setSaving(true)
    try {
      await api.saveCookie(ck.trim(), root.trim() || 'anime')
      toast.push('CK 已保存，正在自动配置…', 'ok')
      setCk('')
      window.dispatchEvent(new Event('anime115:cookie'))
      load()
    } catch (e: any) {
      toast.push(e?.message || '保存失败', 'err')
    } finally {
      setSaving(false)
    }
  }

  async function clearCk() {
    if (!armClear) {
      setArmClear(true)
      clearTimer.current = window.setTimeout(() => setArmClear(false), 5000)
      return
    }
    if (clearTimer.current) clearTimeout(clearTimer.current)
    setArmClear(false)
    setClearing(true)
    try {
      const r: any = await api.clearCookie()
      toast.push(r?.message || '已清除 CK 与两个面板的 115 存储', 'ok')
      window.dispatchEvent(new Event('anime115:cookie'))
      load()
    } catch (e: any) {
      toast.push(e?.message || '清除失败', 'err')
    } finally {
      setClearing(false)
    }
  }

  async function switchPanel(name: 'alist' | 'openlist') {
    setSwitching(name)
    try {
      await api.setPanel(name)
      toast.push(`已切换到 ${name === 'alist' ? 'AList' : 'OpenList'}`, 'ok')
      load()
    } catch (e: any) {
      toast.push(e?.message || '切换失败', 'err')
    } finally {
      setSwitching(null)
    }
  }

  async function reprovision() {
    try {
      await api.reprovision()
      toast.push('已重新开始自动配置', 'info')
      load()
    } catch (e: any) {
      toast.push(e?.message || '操作失败', 'err')
    }
  }

  async function unmute() {
    try {
      await api.setHint(true)
      toast.push('已重新开启暂停提醒', 'ok')
      load()
    } catch (e: any) {
      toast.push(e?.message || '操作失败', 'err')
    }
  }

  const cookie = status?.cookie
  const active = status?.panel?.name || 'alist'
  const provisionRunning = status?.provision?.running

  return (
    <div className="mx-auto w-full max-w-[1180px] px-5 pb-24 sm:px-8 lg:px-10">
      <header className="page-head">
        <h1 className="page-title">设置</h1>
      </header>

      <div className="grid gap-4 md:grid-cols-[176px_minmax(0,1fr)] md:items-start">
        <nav
          aria-label="设置分类"
          role="tablist"
          className="no-scrollbar -mx-1 flex gap-1.5 overflow-x-auto px-1 pb-1 md:sticky md:top-4 md:mx-0 md:flex-col md:overflow-visible md:px-0 md:pb-0"
        >
          {SETTINGS_TABS.map((t) => {
            const active = tab === t.id
            return (
              <button
                key={t.id}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => setTab(t.id)}
                className={`inline-flex min-h-[40px] shrink-0 items-center gap-2 rounded-full px-3.5 text-[12.5px] font-medium transition-colors md:w-full md:rounded-xl ${
                  active
                    ? 'bg-white text-black'
                    : 'bg-surface-1 text-fg-3 hover:bg-surface-2 hover:text-fg-1'
                }`}
              >
                <Icon name={t.icon} size={16} />
                {t.label}
              </button>
            )
          })}
        </nav>

        <div role="tabpanel" className="min-w-0">
          {tab === 'account' && (
            <>
      <OnboardingCard variant="compact" />
      {/* CK */}
      <section className="card mb-4">
        <div className="mb-4 flex items-center justify-between gap-2">
          <h2 className="section-title">115 账号</h2>
          <HelpTip topic="account115" />
        </div>

        <label className="label" htmlFor="set-ck">
          115 Cookie
        </label>
        <textarea
          id="set-ck"
          className="input min-h-[96px] resize-y font-mono text-xs"
          value={ck}
          onChange={(e) => setCk(e.target.value)}
          placeholder={
            cookie?.set
              ? 'UID=******; CID=******; SEID=******（已保存，粘贴新值覆盖）'
              : 'UID=...; CID=...; SEID=...'
          }
        />

        <div className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-[1fr_auto]">
          <div>
            <label className="label" htmlFor="set-root">
              番剧根目录（可多级，如 anime/番剧）
            </label>
            <input id="set-root" className="input" value={root} onChange={(e) => setRoot(e.target.value)} />
          </div>
          <div className="flex items-end gap-2">
            <button className="btn-primary" disabled={saving || provisionRunning} onClick={saveCk}>
              {saving ? '保存中…' : '保存并自动配置'}
            </button>
            <button
              className={armClear ? 'btn-danger' : 'btn-ghost'}
              disabled={clearing || !cookie?.set}
              onClick={clearCk}
              title="清除 CK，并删除两个面板里的 115 存储"
            >
              {clearing ? '清除中…' : armClear ? '确认清除？' : '清除 CK'}
            </button>
          </div>
        </div>

        {status?.provision && (
          <div className="mt-4 rounded-xl bg-surface-0/60 p-4">
            <div className="flex items-center gap-2 text-xs">
              {provisionRunning ? (
                <>
                  <span
                    className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-brand-500/30 border-t-brand-400"
                    aria-hidden="true"
                  />
                  <span className="text-brand-300">正在配置，请稍候（会自动建目录、挂载存储）…</span>
                </>
              ) : status.provision.ok === true ? (
                <span className="text-state-ok">✓ 配置完成</span>
              ) : status.provision.ok === false ? (
                <span className="text-state-err">配置未完成，可点「重新配置」重试</span>
              ) : (
                <span className="text-fg-3">配置空闲：保存 CK 后会自动执行；如已保存但未自动配置，可点「重新配置」。</span>
              )}
              <button
                className="ml-auto inline-flex min-h-[36px] shrink-0 items-center text-fg-3 underline-offset-2 transition-colors hover:text-fg-1 hover:underline"
                onClick={reprovision}
              >
                重新配置
              </button>
            </div>
            <StepList status={status} />
          </div>
        )}
      </section>

      {/* 面板二选一 */}
      <section className="card mb-4">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-1">
            <h2 className="section-title">存储面板</h2>
            <HelpTip topic="storage" />
          </div>
          {status?.hint === false && (
            <button className="inline-flex min-h-[36px] items-center text-xs text-brand-300 hover:underline" onClick={unmute}>
              重新开启暂停提醒
            </button>
          )}
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          {(['alist', 'openlist'] as const).map((name) => {
            const info = status?.services?.[name]
            const isActive = active === name
            return (
              <button
                key={name}
                onClick={() => switchPanel(name)}
                disabled={switching !== null || provisionRunning}
                aria-pressed={isActive}
                className={`rounded-xl p-4 text-left transition ${
                  isActive ? 'bg-brand-500/10 ring-1 ring-brand-400/40' : 'bg-surface-2 hover:bg-surface-3'
                }`}
              >
                <div className="flex items-center justify-between">
                  <span className="text-sm font-medium text-fg-1">{name === 'alist' ? 'AList' : 'OpenList'}</span>
                  {isActive && (
                    <span className="rounded-md bg-brand-500/25 px-1.5 py-0.5 text-[10px] text-brand-200">
                      使用中
                    </span>
                  )}
                </div>
                <div className="mt-1.5 text-[11px] leading-5 text-fg-3">
                  {switching === name ? '切换中…' : info?.detail || (isActive ? '已连接' : '已停用')}
                </div>
                {info?.storage?.status != null && (
                  <div className="mt-1 text-[11px] text-state-ok">115 挂载：{info.storage.status}</div>
                )}
              </button>
            )
          })}
        </div>
      </section>
            </>
          )}

          {tab === 'images' && (
            <>
      {/* TMDB */}
      <section className="card mb-4">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-1">
            <h2 className="section-title">TMDB</h2>
            <HelpTip topic="tmdb" />
          </div>
          <span className={`text-[11px] ${tmdbSet ? 'text-state-ok' : 'text-fg-4'}`}>
            {tmdbSet ? '已配置' : '未配置'}
          </span>
        </div>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_auto]">
          <div>
            <label className="label" htmlFor="set-tmdb">
              TMDB API Key 或 v4 读取令牌
            </label>
            <input
              id="set-tmdb"
              type="password"
              className="input font-mono text-xs"
              value={tmdbKey}
              onChange={(e) => setTmdbKey(e.target.value)}
              placeholder={tmdbSet ? '已保存，粘贴新值覆盖' : 'API Key（32 位）或 v4 读取令牌'}
              autoComplete="off"
            />
          </div>
          <div className="flex items-end">
            <button className="btn-primary" disabled={tmdbSaving} onClick={saveTmdb}>
              {tmdbSaving ? '验证中…' : '验证并保存'}
            </button>
          </div>
        </div>
        <div className="mt-4 border-t border-line-1 pt-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_1fr_auto] sm:items-end">
            <div>
              <label className="label" htmlFor="set-tmdb-poster-lang">
                竖封面语言
              </label>
              <select
                id="set-tmdb-poster-lang"
                className="input"
                value={posterLang}
                onChange={(e) => setPosterLang(e.target.value)}
              >
                <option value="none">无语言（仅无字图）</option>
                <option value="zh">中文</option>
                <option value="ja">日本語</option>
                <option value="en">English</option>
              </select>
            </div>
            <div>
              <label className="label" htmlFor="set-tmdb-backdrop-lang">
                横图语言
              </label>
              <select
                id="set-tmdb-backdrop-lang"
                className="input"
                value={backdropLang}
                onChange={(e) => setBackdropLang(e.target.value)}
              >
                <option value="none">无语言（仅无字图）</option>
                <option value="zh">中文</option>
                <option value="ja">日本語</option>
                <option value="en">English</option>
              </select>
            </div>
            <button className="btn-secondary min-h-[40px]" disabled={prefsSaving} onClick={saveTmdbPrefs}>
              {prefsSaving ? '保存中…' : '保存图片语言'}
            </button>
          </div>
          <p className="mt-2 text-[11.5px] leading-5 text-fg-3">
            竖封面用于卡片与海报，横图用于详情页顶部与悬浮预览。无语言顺序：无字图 → 日文 → 中文；其他语言缺失后按无字 → 日文 → 中文补齐；同类型同尺寸回退，不裁切。没有 TMDB 图时依次使用 AniList 同类型图与 BGM 封面（横图无同尺寸时用中性占位）。
          </p>
        </div>
      </section>

      <PosterCacheCard />
      <CoverManagerCard posterLang={posterLang} backdropLang={backdropLang} />
            </>
          )}

          {tab === 'subscriptions' && (
            <>
      {/* Telegram 通知 */}
      <section className="card mb-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-1">
            <h2 className="section-title">Telegram 通知</h2>
            <HelpTip topic="notify" />
          </div>
          <span className={`text-[11px] ${notify?.configured ? 'text-state-ok' : 'text-fg-4'}`}>
            {notify?.configured ? '已配置' : '未配置'}
          </span>
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <button className="btn-ghost btn-sm" onClick={testNotify} disabled={ntBusy || ntSending}>
            生成预览
          </button>
          <button
            className="btn-ghost btn-sm"
            onClick={sendTestNotify}
            disabled={ntBusy || ntSending || !notify?.configured}
            title={notify?.configured ? '向当前 Telegram 真实发送一条测试消息' : '请先配置并启用 Telegram 通知'}
          >
            {ntSending ? '发送中…' : '发送测试消息'}
          </button>
          <button
            className="inline-flex min-h-[36px] items-center text-[12px] text-fg-3 transition-colors hover:text-fg-1"
            onClick={() => setNotifyOpen((v) => !v)}
            aria-expanded={notifyOpen}
          >
            {notifyOpen ? '收起通知配置' : '填写 Telegram 配置'}
          </button>
        </div>
        {notifyPreview && (
          <pre className="mt-3 whitespace-pre-wrap rounded-lg bg-surface-0/60 px-3 py-2 text-[11.5px] leading-5 text-fg-3">
            {notifyPreview}
          </pre>
        )}
        {notifyOpen && (
          <div className="mt-3 space-y-2">
            <div>
              <label className="label" htmlFor="set-nt-token">
                Bot Token
              </label>
              <input
                id="set-nt-token"
                className="input !py-2 !text-[12.5px]"
                value={ntToken}
                onChange={(e) => setNtToken(e.target.value)}
                placeholder="123456:ABC-DEF..."
                autoComplete="off"
              />
            </div>
            <div>
              <label className="label" htmlFor="set-nt-chat">
                Chat ID
              </label>
              <input
                id="set-nt-chat"
                className="input !py-2 !text-[12.5px]"
                value={ntChat}
                onChange={(e) => setNtChat(e.target.value)}
                placeholder="-1001234567890"
                autoComplete="off"
              />
            </div>
            <div>
              <label className="label">通知事件</label>
              <div className="flex flex-wrap gap-2">
                {(notify?.events || []).map(ev => {
                  const checked = ntEvents.includes(ev)
                  return (
                    <label key={ev} className="inline-flex items-center gap-1.5 rounded-full bg-surface-2 px-2.5 py-1 text-xs text-fg-2">
                      <input type="checkbox" checked={checked} onChange={e => {
                        setNtEvents(cur => e.target.checked ? Array.from(new Set([...cur, ev])) : cur.filter(x => x !== ev))
                      }} />
                      {notify?.event_titles?.[ev] || ev}
                    </label>
                  )
                })}
              </div>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <div>
                <label className="label" htmlFor="set-nt-quiet-start">静默开始（HH:MM）</label>
                <input id="set-nt-quiet-start" className="input !py-2 !text-[12.5px]" value={ntQuietStart}
                  onChange={e => setNtQuietStart(e.target.value)} placeholder="23:00" />
              </div>
              <div>
                <label className="label" htmlFor="set-nt-quiet-end">静默结束（HH:MM）</label>
                <input id="set-nt-quiet-end" className="input !py-2 !text-[12.5px]" value={ntQuietEnd}
                  onChange={e => setNtQuietEnd(e.target.value)} placeholder="07:00" />
              </div>
            </div>
            <div className="flex gap-2">
              <button className="btn-primary btn-sm" onClick={() => saveNotify(false)} disabled={ntBusy}>
                保存
              </button>
              <button className="btn-ghost btn-sm" onClick={() => saveNotify(true)} disabled={ntBusy}>
                清除通知配置
              </button>
            </div>
          </div>
        )}
      </section>

      <section className="card mb-4" aria-label="业务配置备份恢复">
        <h2 className="section-title mb-3">业务配置备份与恢复</h2>
        <p className="mb-3 text-xs leading-5 text-fg-3">导出订阅、规则、任务记录等业务配置；不包含 Cookie、账号令牌或通知密钥。</p>
        <div className="mb-2 flex flex-wrap gap-2">
          <button className="btn-secondary btn-sm" disabled={backupBusy} onClick={exportBackup}>导出备份</button>
          <button className="btn-secondary btn-sm" disabled={backupBusy || !backupText.trim()} onClick={() => importBackup(false)}>校验导入</button>
          <button className="btn-primary btn-sm" disabled={backupBusy || !backupText.trim()} onClick={() => importBackup(true)}>确认恢复</button>
        </div>
        <label className="sr-only" htmlFor="backup-json">业务配置 JSON</label>
        <textarea id="backup-json" rows={4} value={backupText} onChange={e => setBackupText(e.target.value)}
          placeholder="点击“导出备份”生成，或粘贴备份 JSON 后先校验再恢复" className="input w-full font-mono text-xs" />
      </section>

      {/* Bangumi 绑定 / 用 Bangumi 登录 / 收藏同步 */}
      <BangumiCard />
            </>
          )}

          {tab === 'system' && (
            <>
      {/* 账号安全：凭原密码修改登录密码 */}
      <section className="card mb-4">
        <div className="mb-4 flex items-center justify-between">
          <h2 className="section-title">账号安全</h2>
          <span className="text-[11px] text-fg-4">当前账号保持登录</span>
        </div>
        <form
          className="grid grid-cols-1 gap-3 sm:grid-cols-3"
          onSubmit={(e) => {
            e.preventDefault()
            changePassword()
          }}
        >
          <div>
            <label className="label" htmlFor="set-pwd-old">
              原密码
            </label>
            <input
              id="set-pwd-old"
              type="password"
              className="input"
              value={pwdOld}
              onChange={(e) => setPwdOld(e.target.value)}
              placeholder="请输入当前密码"
              autoComplete="current-password"
            />
          </div>
          <div>
            <label className="label" htmlFor="set-pwd-new">
              新密码
            </label>
            <input
              id="set-pwd-new"
              type="password"
              className="input"
              value={pwdNew}
              onChange={(e) => setPwdNew(e.target.value)}
              placeholder="最低 4 位"
              autoComplete="new-password"
            />
          </div>
          <div>
            <label className="label" htmlFor="set-pwd-confirm">
              确认新密码
            </label>
            <input
              id="set-pwd-confirm"
              type="password"
              className="input"
              value={pwdNew2}
              onChange={(e) => setPwdNew2(e.target.value)}
              placeholder="再次输入新密码"
              autoComplete="new-password"
            />
          </div>
          <div className="sm:col-span-3 flex flex-wrap items-center gap-3">
            <button type="submit" className="btn-primary min-h-[36px]" disabled={pwdBusy}>
              {pwdBusy ? '修改中…' : '修改密码'}
            </button>
            <span className="text-[11.5px] text-fg-3">修改后其他已登录设备会被注销，当前设备保持登录。</span>
          </div>
        </form>
      </section>

      {/* 系统更新 / 日志反馈 */}
      <SystemUpdateCard />
      <FeedbackCard />
            </>
          )}
        </div>
      </div>
    </div>
  )
}
