import { useEffect, useState } from 'react'
import { useAuth, useToast } from '../App'
import { api } from '../api'

export default function LoginPage() {
  const { login } = useAuth()
  const toast = useToast()
  const [mode, setMode] = useState<'login' | 'setup'>('login')
  const [checked, setChecked] = useState(false)
  const [username, setUsername] = useState('admin')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [busy, setBusy] = useState(false)
  const [bgmLogin, setBgmLogin] = useState(false)

  useEffect(() => {
    let alive = true
    api
      .setupPublicStatus()
      .then((s) => {
        if (!alive) return
        if (s.need_setup) {
          setMode('setup')
          setUsername('')
        }
      })
      .finally(() => {
        if (alive) setChecked(true)
      })
    api.bangumiPublicStatus().then((s) => {
      if (alive) setBgmLogin(!!s.login_enabled)
    })
    // Bangumi OAuth 回到首页时带回的 ?bgm_error=xxx：提示后清理地址栏
    const params = new URLSearchParams(window.location.search)
    const err = params.get('bgm_error')
    if (err) {
      const msgs: Record<string, string> = {
        not_configured: 'Bangumi 登录尚未配置',
        not_bound: '尚未绑定 Bangumi 账号，暂时无法用 Bangumi 登录',
        login_required: '请先登录后再绑定 Bangumi',
        bad_state: 'Bangumi 授权状态已失效，请重试',
        no_code: 'Bangumi 未返回授权码，请重试',
        oauth_failed: 'Bangumi 授权失败，请重试',
        denied: '已取消 Bangumi 授权',
      }
      toast.push(msgs[err] || `Bangumi 授权失败（${err}）`, 'err')
      params.delete('bgm_error')
      const qs = params.toString()
      window.history.replaceState(null, '', window.location.pathname + (qs ? `?${qs}` : '') + window.location.hash)
    }
    return () => {
      alive = false
    }
  }, [])

  function validateSetup(): string {
    const u = username.trim()
    if (u.length < 4) return '用户名最低 4 位'
    if (u.length > 64) return '用户名最长 64 位'
    if (password.length < 4) return '密码最低 4 位'
    if (password.length > 128) return '密码最长 128 位'
    if (!password.trim()) return '密码不能全为空白'
    if (password !== confirm) return '两次输入的密码不一致'
    return ''
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault()
    if (busy) return
    if (mode === 'setup') {
      const err = validateSetup()
      if (err) {
        toast.push(err, 'err')
        return
      }
      setBusy(true)
      try {
        const u = username.trim()
        await api.setupPublicComplete(u, password)
        await login(u, password)
      } catch (err: any) {
        toast.push(err?.message || '初始化失败', 'err')
      } finally {
        setBusy(false)
      }
      return
    }
    if (!username.trim() || !password) return
    setBusy(true)
    try {
      await login(username.trim(), password)
    } catch (err: any) {
      toast.push(err?.message || '登录失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  if (!checked) {
    return (
      <div className="h-full grid place-items-center">
        <div className="h-7 w-7 animate-spin rounded-full border-2 border-brand-500/30 border-t-brand-400" />
      </div>
    )
  }

  return (
    <div className="grid h-full place-items-center px-4">
      <form
        onSubmit={submit}
        className="w-[min(92vw,400px)] rounded-3xl bg-[#141414] p-8 shadow-card animate-slide-up"
      >
        <div className="mb-7 flex flex-col items-center text-center">
          <img src="./logo-a-192.png" alt="Anime115" className="mb-4 h-16 w-16 rounded-2xl shadow-glow" />
          <h1 className="text-xl font-bold tracking-tight text-white">{mode === 'setup' ? '初始化账户' : 'Anime115'}</h1>
        </div>

        <label className="label">用户名</label>
        <input
          className="input mb-4"
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          autoComplete="username"
          placeholder="最低 4 位"
        />

        <label className="label">密码</label>
        <input
          className="input"
          type="password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          autoComplete={mode === 'setup' ? 'new-password' : 'current-password'}
          placeholder="最低 4 位"
        />

        {mode === 'setup' && (
          <>
            <label className="label mt-4">确认密码</label>
            <input
              className="input"
              type="password"
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
              autoComplete="new-password"
              placeholder="再输入一次"
            />
          </>
        )}

        <button className="btn-primary mt-6 w-full py-2.5" disabled={busy}>
          {busy ? (mode === 'setup' ? '正在初始化…' : '登录中…') : mode === 'setup' ? '完成初始化并登录' : '登录'}
        </button>

        {mode === 'login' && bgmLogin && (
          <>
            <div className="my-4 flex items-center gap-3 text-xs text-white/35">
              <span className="h-px flex-1 bg-white/10" />
              或
              <span className="h-px flex-1 bg-white/10" />
            </div>
            <a
              href="/api/v1/auth/bangumi/start?mode=login&next=%2F"
              className="btn-ghost flex w-full items-center justify-center gap-2 py-2.5"
            >
              <img src="./ratings/bgm.png" alt="" className="h-5 w-5 rounded" />
              使用 Bangumi 登录
            </a>
          </>
        )}
      </form>
    </div>
  )
}