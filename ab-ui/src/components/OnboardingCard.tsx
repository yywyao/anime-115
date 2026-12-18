import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'
import Icon from './Icon'

const DISMISS_KEY = 'anime115:onboarding:dismissed:v1'
const SESSION_HIDE_KEY = 'anime115:onboarding:hidden:v1'
export const ONBOARDING_RESET_EVENT = 'anime115:onboarding-reset'

function readFlag(storage: Storage, key: string): boolean {
  try {
    return storage.getItem(key) === '1'
  } catch {
    return false
  }
}

function writeFlag(storage: Storage, key: string) {
  try {
    storage.setItem(key, '1')
  } catch {
    // 无痕模式等场景禁用存储时，至少在当前页面生命周期内隐藏
  }
}

export function resetOnboarding() {
  try {
    localStorage.removeItem(DISMISS_KEY)
  } catch {
    // ignore
  }
  try {
    sessionStorage.removeItem(SESSION_HIDE_KEY)
  } catch {
    // ignore
  }
  window.dispatchEvent(new Event(ONBOARDING_RESET_EVENT))
}

function StepRow({
  index,
  title,
  required,
  done,
  children,
  actions,
}: {
  index: number
  title: string
  required?: boolean
  done?: boolean
  children: ReactNode
  actions?: ReactNode
}) {
  return (
    <div className="rounded-xl bg-surface-0/50 p-3">
      <div className="flex items-start gap-2.5">
        <span
          className={`mt-0.5 grid h-5 w-5 shrink-0 place-items-center rounded-full text-[10.5px] font-medium ${
            done ? 'bg-state-ok/20 text-state-ok' : 'bg-surface-3 text-fg-3'
          }`}
          aria-hidden="true"
        >
          {done ? <Icon name="check" size={12} /> : index}
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[12.5px] font-medium text-fg-1">{title}</span>
            <span className="rounded bg-surface-3 px-1.5 py-0.5 text-[10px] text-fg-3">
              {required ? '必需' : '可选'}
            </span>
          </div>
          <div className="mt-1 text-[11.5px] leading-5 text-fg-3">{children}</div>
          {actions && <div className="mt-2 flex flex-wrap items-center gap-2">{actions}</div>}
        </div>
      </div>
    </div>
  )
}

export default function OnboardingCard({
  variant = 'full',
  fallback = null,
  onReload,
}: {
  variant?: 'full' | 'compact'
  fallback?: ReactNode
  onReload?: () => void
}) {
  const [loaded, setLoaded] = useState(false)
  const [cookieSet, setCookieSet] = useState(false)
  const [rootPath, setRootPath] = useState('')
  const [tmdbSet, setTmdbSet] = useState(false)
  const [hidden, setHidden] = useState(
    () => readFlag(localStorage, DISMISS_KEY) || readFlag(sessionStorage, SESSION_HIDE_KEY),
  )

  const load = useCallback(async () => {
    try {
      const [st, tmdb] = await Promise.all([
        api.status().catch(() => null),
        api.tmdbStatus().catch(() => null),
      ])
      if (st) {
        setCookieSet(!!st.cookie?.set)
        setRootPath(typeof st.root?.path === 'string' ? st.root.path : '')
      }
      if (tmdb) setTmdbSet(!!tmdb.set)
      if (st || tmdb) setLoaded(true)
    } catch {
      // 状态读取失败时保持静默，不把未经确认的配置状态展示给用户
    }
  }, [])

  useEffect(() => {
    if (hidden) return
    load()
  }, [hidden, load])

  useEffect(() => {
    const onReset = () => {
      setHidden(false)
      load()
    }
    window.addEventListener(ONBOARDING_RESET_EVENT, onReset)
    return () => window.removeEventListener(ONBOARDING_RESET_EVENT, onReset)
  }, [load])

  const hide = (permanent: boolean) => {
    if (permanent) writeFlag(localStorage, DISMISS_KEY)
    else writeFlag(sessionStorage, SESSION_HIDE_KEY)
    setHidden(true)
  }

  if (hidden || !loaded) return <>{fallback}</>

  const requiredDone = cookieSet && !!rootPath
  if (variant === 'compact' && requiredDone) return null

  return (
    <section
      className={`card ${variant === 'compact' ? 'mb-4 !p-4 sm:!p-5' : 'my-6'}`}
      data-testid="onboarding-card"
      aria-label="首次使用引导"
    >
      <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
        <div className="flex items-start gap-2.5">
          <span className="mt-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-full bg-brand-500/20 text-brand-200">
            <Icon name="help" size={15} />
          </span>
          <div>
            <h2 className="section-title">首次使用引导</h2>
            <p className="mt-0.5 text-[11.5px] leading-5 text-fg-3">
              先完成必需项即可开始使用；带「可选」的步骤可以以后再配置。
            </p>
          </div>
        </div>
        <span
          className={`rounded-full px-2 py-0.5 text-[11px] ${
            requiredDone ? 'bg-state-ok/15 text-state-ok' : 'bg-state-warn/10 text-state-warn'
          }`}
        >
          {requiredDone ? '必需项已完成' : '待完成必需配置'}
        </span>
      </div>

      <div className="space-y-2">
        <StepRow
          index={1}
          title="115 账号与番剧根目录"
          required
          done={requiredDone}
          actions={
            !requiredDone ? (
              <Link to="/settings?tab=account" className="btn-primary btn-sm min-h-[36px]">
                去配置
              </Link>
            ) : (
              <Link to="/settings?tab=account" className="btn-ghost btn-sm min-h-[36px]">
                查看设置
              </Link>
            )
          }
        >
          <span>保存 115 Cookie 和番剧保存目录（例如 anime 或 anime/番剧）。</span>
          <span className="mt-1.5 flex flex-wrap gap-1.5">
            <span
              className={`rounded-full px-2 py-0.5 text-[10.5px] ${
                cookieSet ? 'bg-state-ok/15 text-state-ok' : 'bg-surface-2 text-fg-4'
              }`}
            >
              Cookie {cookieSet ? '已保存' : '未配置'}
            </span>
            <span
              className={`rounded-full px-2 py-0.5 text-[10.5px] ${
                rootPath ? 'bg-state-ok/15 text-state-ok' : 'bg-surface-2 text-fg-4'
              }`}
            >
              根目录 {rootPath || '未设置'}
            </span>
          </span>
        </StepRow>

        <StepRow
          index={2}
          title="TMDB API Key"
          done={tmdbSet}
          actions={
            !tmdbSet ? (
              <Link to="/settings?tab=images" className="btn-secondary btn-sm min-h-[36px]">
                去配置
              </Link>
            ) : (
              <Link to="/settings?tab=images" className="btn-ghost btn-sm min-h-[36px]">
                查看设置
              </Link>
            )
          }
        >
          配置后可获取多语言竖封面与无字横图；不配置也可以使用，缺失时回退 AniList / BGM。
        </StepRow>

        <StepRow
          index={3}
          title="添加 RSS 或订阅作品"
          actions={
            <Link to="/rss" className="btn-secondary btn-sm min-h-[36px]">
              RSS 管理
            </Link>
          }
        >
          在发现页选择喜欢的番剧订阅，或到 RSS 管理粘贴 Mikan RSS 地址。
        </StepRow>
      </div>

      <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-line-1 pt-3">
        <div className="flex flex-wrap items-center gap-2">
          {onReload && (
            <button type="button" className="btn-secondary btn-sm min-h-[36px]" onClick={onReload}>
              重新加载发现页
            </button>
          )}
          <span className="text-[11px] leading-5 text-fg-4">
            采集器首轮抓取通常需要几分钟；完成后这里会出现番剧。
          </span>
        </div>
        <div className="flex items-center gap-1">
          <button type="button" className="btn-ghost btn-sm min-h-[36px]" onClick={() => hide(false)}>
            暂时隐藏
          </button>
          <button type="button" className="btn-ghost btn-sm min-h-[36px]" onClick={() => hide(true)}>
            不再提示
          </button>
        </div>
      </div>
    </section>
  )
}