import { useCallback, useEffect, useState } from 'react'
import { api, posterSrc } from '../api'
import { invalidateCollectionsCache } from '../collectionCache'
import { useToast } from '../App'
import HelpTip from './HelpTip'
import type { BangumiAccount, BangumiAction, BangumiAutoMode } from '../types'

type ActionKey = 'wish' | 'doing' | 'done' | 'on_hold' | 'dropped'

const ACTION_ROWS: { key: ActionKey; type: number; label: string }[] = [
  { key: 'wish', type: 1, label: '想看' },
  { key: 'doing', type: 3, label: '在看' },
  { key: 'done', type: 2, label: '看过' },
  { key: 'on_hold', type: 4, label: '搁置' },
  { key: 'dropped', type: 5, label: '抛弃' },
]

const ACTION_LABELS: Record<BangumiAction, string> = {
  none: '不处理',
  scope: '加入追番范围',
  subscribe: '自动追番',
  pause: '暂停订阅',
  stop: '停止追新',
  drop: '弃番',
}

const ACTION_HINTS: Record<BangumiAction, string> = {
  none: '只同步收藏，不做任何订阅动作',
  scope: '加入采集器追番范围（由采集器抓取元数据与剧集）',
  subscribe: '按全局订阅规则自动选源建订阅并尝试转存（已有订阅则恢复）',
  pause: '暂停已有订阅，保留配置，之后可恢复',
  stop: '停止追新，保留订阅记录',
  drop: '停止追新，并移出采集器追番范围',
}

const TYPE_LABEL: Record<number, string> = { 1: '想看', 2: '看过', 3: '在看', 4: '搁置', 5: '抛弃' }

const MODE_OPTIONS: { value: BangumiAutoMode; label: string; hint: string }[] = [
  { value: 'sync_only', label: '只同步', hint: '只双向同步收藏与评分，不自动调整订阅' },
  { value: 'auto_transfer', label: '自动转存', hint: '收藏变化时按下面的动作自动追番 / 弃番' },
  { value: 'scheduled', label: '定时开启', hint: '到设定时间之后才自动执行，且只处理生效之后的状态变化' },
]

const BIND_HREF = '/api/v1/auth/bangumi/start?mode=bind&next=%2F%23%2Fsettings'

const BGM_ERRORS: Record<string, string> = {
  not_configured: '当前部署未内置 Bangumi 应用凭据，暂无法绑定',
  login_required: '请先登录后再绑定 Bangumi',
  bad_state: '授权状态已失效，请重试',
  no_code: 'Bangumi 未返回授权码，请重试',
  oauth_failed: 'Bangumi 授权失败，请稍后重试或联系部署管理员',
  denied: '已取消 Bangumi 授权',
}

function hydrate(acct: BangumiAccount) {
  return {
    mode: acct.settings.auto_mode,
    autoSince: (acct.settings.auto_since || '').replace(' ', 'T').slice(0, 16),
    baseline: !!acct.settings.baseline_apply,
    actions: { ...acct.settings.actions },
  }
}

export default function BangumiCard() {
  const toast = useToast()
  const [acct, setAcct] = useState<BangumiAccount | null>(null)
  const [loading, setLoading] = useState(true)
  const [avatarErr, setAvatarErr] = useState(false)

  const [mode, setMode] = useState<BangumiAutoMode>('sync_only')
  const [autoSince, setAutoSince] = useState('')
  const [baseline, setBaseline] = useState(false)
  const [actions, setActions] = useState<Record<ActionKey, BangumiAction>>({
    wish: 'scope',
    doing: 'subscribe',
    done: 'stop',
    on_hold: 'pause',
    dropped: 'drop',
  })
  const [setBusy, setSetBusy] = useState(false)
  const [syncBusy, setSyncBusy] = useState(false)
  const [armRebind, setArmRebind] = useState(false)
  const [armUnbind, setArmUnbind] = useState(false)

  const applyAccount = useCallback((next: BangumiAccount) => {
    setAcct(next)
    const h = hydrate(next)
    setMode(h.mode)
    setAutoSince(h.autoSince)
    setBaseline(h.baseline)
    setActions(h.actions)
  }, [])

  const refresh = useCallback(async () => {
    try {
      const data = await api.bangumiAccount()
      applyAccount(data)
    } catch (err: any) {
      toast.push(err?.message || '加载 Bangumi 配置失败', 'err')
    } finally {
      setLoading(false)
    }
  }, [applyAccount, toast])

  useEffect(() => {
    refresh()
    // OAuth 回跳提示：/#/settings?bgm=bound 或 ?bgm_error=xxx
    const hash = window.location.hash || ''
    const qIndex = hash.indexOf('?')
    if (qIndex >= 0) {
      const params = new URLSearchParams(hash.slice(qIndex + 1))
      const bound = params.get('bgm')
      const err = params.get('bgm_error')
      if (bound === 'bound') toast.push('Bangumi 账号绑定成功', 'ok')
      else if (bound === 'unbound') toast.push('已解除 Bangumi 绑定', 'ok')
      if (err) toast.push(BGM_ERRORS[err] || `Bangumi 授权失败（${err}）`, 'err')
      if (bound || err) {
        window.history.replaceState(null, '', window.location.pathname + window.location.search + '#/settings')
      }
    }
  }, [refresh, toast])

  useEffect(() => {
    setAvatarErr(false)
  }, [acct?.user?.avatar])

  async function saveSettings() {
    if (setBusy) return
    if (mode === 'scheduled' && !autoSince) {
      toast.push('定时开启需要填写生效时间', 'err')
      return
    }
    setSetBusy(true)
    try {
      const payload: Parameters<typeof api.bangumiSaveSettings>[0] = {
        auto_mode: mode,
        baseline_apply: baseline,
        actions,
      }
      if (mode === 'scheduled' || autoSince) payload.auto_since = autoSince || null
      const res = await api.bangumiSaveSettings(payload)
      applyAccount(res.account)
      toast.push('自动化设置已保存', 'ok')
    } catch (err: any) {
      toast.push(err?.message || '保存失败', 'err')
    } finally {
      setSetBusy(false)
    }
  }

  async function syncNow() {
    if (syncBusy || !acct?.bound) return
    setSyncBusy(true)
    try {
      const res = await api.bangumiSync()
      invalidateCollectionsCache()
      if (res.ok) {
        if (res.account) applyAccount(res.account)
        else await refresh()
        const ratePart = res.rate_changed ? `（其中评分变化 ${res.rate_changed} 条）` : ''
        toast.push(
          `同步完成：拉取 ${res.pulled ?? 0} 条，变化 ${res.changed ?? 0} 条${ratePart}，推送 ${res.pushed_now ?? 0} 条`,
          'ok',
        )
      } else {
        toast.push((res as any).message || '同步失败', 'err')
        await refresh()
      }
    } catch (err: any) {
      toast.push(err?.message || '同步失败', 'err')
    } finally {
      setSyncBusy(false)
    }
  }

  async function unbind() {
    if (!armUnbind) {
      setArmUnbind(true)
      return
    }
    setArmUnbind(false)
    try {
      const res = await api.bangumiUnbind()
      invalidateCollectionsCache()
      applyAccount(res.account)
      toast.push('已解除 Bangumi 绑定', 'ok')
    } catch (err: any) {
      toast.push(err?.message || '解除绑定失败', 'err')
    }
  }

  if (loading) {
    return (
      <section className="card mb-4" aria-busy="true">
        <div className="mb-4 flex items-center justify-between">
          <h2 className="section-title">Bangumi</h2>
          <span className="text-[11px] text-fg-4">加载中…</span>
        </div>
        <div className="h-20 animate-pulse rounded-xl bg-surface-0/60" />
      </section>
    )
  }

  if (!acct) {
    return (
      <section className="card mb-4">
        <div className="mb-3 flex items-center justify-between">
          <h2 className="section-title">Bangumi</h2>
        </div>
        <div className="flex items-center gap-3 text-xs text-fg-3">
          <span>Bangumi 配置加载失败。</span>
          <button className="btn-ghost btn-sm" onClick={() => refresh()}>
            重试
          </button>
        </div>
      </section>
    )
  }

  const configured = acct.configured
  const bound = acct.bound
  const s = acct.settings || { auto_mode: 'sync_only', auto_since: null, baseline_apply: false, actions: {} } as any
  const token = acct.token || { expires_at: '', needs_reauth: false, reauth_reason: '' }
  const sync = acct.sync || { last_pull_at: null, last_push_at: null, last_error: '', outbox: 0, pulled_total: 0 }
  const pendingItems =
    acct.pending_follow_items && acct.pending_follow_items.length > 0
      ? acct.pending_follow_items
      : (acct.pending_follow || []).map((bgm) => ({ bgm, title: `#${bgm}`, since: '', reason: '等待元数据就绪后自动订阅' }))
  const modeHint = MODE_OPTIONS.find((m) => m.value === mode)?.hint || ''
  const avatarSrc = acct.user?.avatar && !avatarErr ? posterSrc(acct.user.avatar, 120) : ''

  return (
    <section className="card mb-4">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1">
          <h2 className="section-title">Bangumi</h2>
          <HelpTip topic="bangumi" />
        </div>
        <span className={`text-[11px] ${bound ? 'text-state-ok' : configured ? 'text-brand-300' : 'text-fg-4'}`}>
          {bound ? '已绑定' : configured ? '已配置，未绑定' : '未配置'}
        </span>
      </div>

      {/* 1. 账号绑定（OAuth 应用凭据由部署侧环境变量提供，界面不再展示/编辑） */}
      <div className="rounded-xl bg-surface-0/60 p-3.5">
        {!configured ? (
          <p className="text-xs leading-5 text-fg-3">
            当前部署未内置 Bangumi 应用凭据，暂时无法绑定或使用 Bangumi 登录。请联系部署管理员在服务端配置环境变量后重启服务。
          </p>
        ) : !bound ? (
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="text-xs leading-5 text-fg-3">
              尚未绑定。点击右侧按钮跳转到 Bangumi 授权，授权后自动回到本页。
            </div>
            <a href={BIND_HREF} className="btn-primary btn-sm min-h-[36px] whitespace-nowrap">
              绑定 Bangumi 账号
            </a>
          </div>
        ) : (
          <div>
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
              <div className="flex min-w-0 flex-1 items-center gap-3">
                {avatarSrc ? (
                  <img
                    src={avatarSrc}
                    alt=""
                    className="h-10 w-10 shrink-0 rounded-full bg-surface-2 object-cover"
                    referrerPolicy="no-referrer"
                    onError={() => setAvatarErr(true)}
                  />
                ) : (
                  <div className="grid h-10 w-10 shrink-0 place-items-center rounded-full bg-brand-500/20 text-sm font-semibold text-brand-200">
                    {(acct.user?.nickname || acct.user?.username || 'B').slice(0, 1).toUpperCase()}
                  </div>
                )}
                <div className="min-w-0 flex-1">
                  <div className="truncate text-sm font-medium text-fg-1">
                    {acct.user?.nickname || acct.user?.username}
                    <span className="ml-2 text-xs font-normal text-fg-3">@{acct.user?.username}</span>
                  </div>
                  <div className="mt-0.5 break-words text-[11px] leading-5 text-fg-3">
                    {acct.user?.bound_at ? `绑定于 ${acct.user.bound_at}` : '已绑定'}
                    {token?.expires_at ? ` · 令牌有效期至 ${token.expires_at}` : ''}
                  </div>
                </div>
              </div>
              <div className="flex shrink-0 flex-wrap gap-2 sm:justify-end">
                <a
                  href={BIND_HREF}
                  className={`${armRebind ? 'btn-danger btn-sm' : 'btn-ghost btn-sm'} min-h-[36px] whitespace-nowrap`}
                  onClick={(e) => {
                    if (!armRebind) {
                      e.preventDefault()
                      setArmRebind(true)
                      window.setTimeout(() => setArmRebind(false), 4000)
                    }
                  }}
                >
                  {armRebind ? '确认覆盖绑定？' : '重新绑定'}
                </a>
                <button
                  type="button"
                  className={`${armUnbind ? 'btn-danger btn-sm' : 'btn-ghost btn-sm'} min-h-[36px] whitespace-nowrap`}
                  onClick={unbind}
                  onBlur={() => setArmUnbind(false)}
                >
                  {armUnbind ? '确认解除绑定？' : '解除绑定'}
                </button>
              </div>
            </div>
            {token?.needs_reauth && (
              <div className="mt-2 rounded-lg bg-red-500/10 px-3 py-2 text-xs text-state-err">
                授权已失效{token.reauth_reason ? `（${token.reauth_reason}）` : ''}，请点击「重新绑定」重新授权后才会继续同步。
              </div>
            )}
          </div>
        )}
      </div>

      {/* 2. 自动化设置（绑定后可用） */}
      {configured && (
        <div className="mt-3 rounded-xl bg-surface-0/60 p-3.5">
          <div className="mb-2 text-xs font-medium text-fg-2">自动化模式</div>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-3" role="radiogroup" aria-label="Bangumi 自动化模式">
            {MODE_OPTIONS.map((opt) => {
              const active = mode === opt.value
              return (
                <button
                  key={opt.value}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  onClick={() => setMode(opt.value)}
                  className={`min-h-[36px] rounded-lg px-3 py-2 text-left text-xs transition ${
                    active ? 'bg-brand-500/15 text-brand-200 ring-1 ring-brand-400/40' : 'bg-surface-2 text-fg-3 hover:bg-surface-3'
                  }`}
                >
                  {opt.label}
                </button>
              )
            })}
          </div>
          <p className="mt-2 text-[11px] leading-5 text-fg-3">
            {modeHint}
            {mode === 'scheduled' && s.activated_at && (
              <span className="text-state-ok"> · 已于 {s.activated_at} 生效</span>
            )}
            {mode === 'scheduled' && !s.activated_at && s.auto_since && (
              <span className="text-brand-300"> · 将在 {s.auto_since} 之后生效</span>
            )}
          </p>

          {mode === 'scheduled' && (
            <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-[220px_auto]">
              <div>
                <label className="label" htmlFor="bgm-since">
                  生效时间（之后发生的变化才会自动处理）
                </label>
                <input
                  id="bgm-since"
                  type="datetime-local"
                  className="input text-xs"
                  value={autoSince}
                  onChange={(e) => setAutoSince(e.target.value)}
                />
              </div>
              {s.auto_since && (
                <div className="self-end pb-2 text-[11px] text-fg-3">当前生效时间：{s.auto_since}</div>
              )}
            </div>
          )}

          <div className="mt-4 mb-2 text-xs font-medium text-fg-2">五种收藏状态对应的动作</div>
          <div className="space-y-2">
            {ACTION_ROWS.map((row) => {
              const cur = actions[row.key] || 'none'
              return (
                <div key={row.key}>
                  <div className="flex items-center gap-2">
                    <span className="w-10 shrink-0 text-xs text-fg-2">{row.label}</span>
                    <select
                      className="input min-h-[36px] !py-2 text-xs"
                      aria-label={`${row.label}时执行的动作`}
                      value={cur}
                      onChange={(e) => setActions((a) => ({ ...a, [row.key]: e.target.value as BangumiAction }))}
                    >
                      {(Object.keys(ACTION_LABELS) as BangumiAction[]).map((k) => (
                        <option key={k} value={k}>
                          {ACTION_LABELS[k]}
                        </option>
                      ))}
                    </select>
                  </div>
                  <p className="mt-1 pl-12 text-[11px] text-fg-4">{ACTION_HINTS[cur]}</p>
                </div>
              )
            })}
          </div>

          <label className="mt-3 flex items-start gap-2 text-xs text-fg-3">
            <input
              type="checkbox"
              className="mt-0.5 accent-brand-400"
              checked={baseline}
              onChange={(e) => setBaseline(e.target.checked)}
            />
            <span>首次同步时，对 Bangumi 上已有的全部收藏也执行一次上面的动作（默认只作为基线，不动作）</span>
          </label>

          <div className="mt-4 flex flex-wrap items-center gap-2">
            <button type="button" className="btn-primary btn-sm min-h-[36px]" disabled={setBusy || !bound} onClick={saveSettings}>
              {setBusy ? '保存中…' : '保存自动化设置'}
            </button>
            <button
              type="button"
              className="btn-ghost btn-sm min-h-[36px]"
              disabled={syncBusy || !bound || token?.needs_reauth}
              onClick={syncNow}
            >
              {syncBusy ? '同步中…' : '立即同步'}
            </button>
            {!bound && <span className="text-[11px] text-fg-4">绑定 Bangumi 账号后才能保存并生效</span>}
          </div>
        </div>
      )}

      {/* 3. 同步状态与日志 */}
      {bound && (
        <div className="mt-3 rounded-xl bg-surface-0/60 p-3.5">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-1">
            <span className="text-xs font-medium text-fg-2">同步状态</span>
            {sync.last_error ? (
              <span className="break-words text-[11px] text-state-err">最近错误：{sync.last_error}</span>
            ) : (
              <span className="text-[11px] text-fg-4">在线轮询：每 5 分钟拉取一次 Bangumi 收藏</span>
            )}
          </div>
          <div className="grid grid-cols-2 gap-2 text-[11px] text-fg-3 sm:grid-cols-4">
            <div className="rounded-lg bg-surface-2 px-2.5 py-2">上次拉取<br /><span className="text-fg-2">{sync.last_pull_at || '尚未'}</span></div>
            <div className="rounded-lg bg-surface-2 px-2.5 py-2">上次推送<br /><span className="text-fg-2">{sync.last_push_at || '尚未'}</span></div>
            <div className="rounded-lg bg-surface-2 px-2.5 py-2">待推送<br /><span className="text-fg-2">{sync.outbox} 条</span></div>
            <div className="rounded-lg bg-surface-2 px-2.5 py-2">累计拉取<br /><span className="text-fg-2">{sync.pulled_total ?? 0} 条</span></div>
          </div>
          {pendingItems.length > 0 && (
            <div className="mt-2 rounded-lg bg-surface-2 px-2.5 py-2 text-[11px] text-fg-3">
              <div className="mb-1 font-medium text-fg-2">待自动追番（{pendingItems.length}）</div>
              <ul className="space-y-1">
                {pendingItems.map((it) => (
                  <li key={it.bgm} className="break-words">
                    {it.title}
                    <span className="text-fg-4">
                      {' '}· #{it.bgm}
                      {it.since ? ` · 始于 ${it.since}` : ''} · {it.reason}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {acct.actions_log.length > 0 && (
            <details className="mt-3">
              <summary className="cursor-pointer text-[11px] text-fg-3 transition-colors hover:text-fg-1">
                最近自动动作（{acct.actions_log.length}）
              </summary>
              <ul className="mt-2 max-h-52 space-y-1.5 overflow-y-auto pr-1 text-[11px]">
                {acct.actions_log.map((log, i) => (
                  <li key={`${log.at}-${log.bgm}-${i}`} className="flex items-start gap-2 rounded-lg bg-surface-2 px-2.5 py-1.5">
                    <span className={log.ok ? 'text-state-ok' : 'text-state-err'}>{log.ok ? '✓' : '✕'}</span>
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-fg-2">
                        {log.title || `#${log.bgm}`}
                        <span className="ml-1.5 text-fg-4">
                          {log.from ? TYPE_LABEL[log.from] || log.from : '—'} → {TYPE_LABEL[log.to] || log.to}
                        </span>
                      </div>
                      <div className="break-words text-fg-4">
                        {log.at} · {ACTION_LABELS[log.action as BangumiAction] || log.action}
                        {log.trigger === 'baseline' ? '（基线）' : log.trigger === 'bgm' ? '（Bangumi）' : ''}
                        {log.message ? ` · ${log.message}` : ''}
                        {!log.ok && log.action === 'subscribe' && (
                          <a href="#/rules" className="ml-1.5 whitespace-nowrap text-brand-300 underline underline-offset-2">
                            去配置订阅规则
                          </a>
                        )}
                      </div>
                    </div>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      )}
    </section>
  )
}