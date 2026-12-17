import { useEffect, useState } from 'react'
import { NavLink, useLocation, useNavigate } from 'react-router-dom'
import { useAuth } from '../App'

const s = {
  fill: 'none',
  stroke: 'currentColor',
  strokeWidth: 1.7,
  strokeLinecap: 'round' as const,
  strokeLinejoin: 'round' as const,
}

const tabs = [
  {
    to: '/discover',
    label: '发现',
    icon: (
      <svg viewBox="0 0 24 24" {...s} className="h-[22px] w-[22px]">
        <circle cx="12" cy="12" r="9" />
        <path d="m15.5 8.5-2.1 4.9-4.9 2.1 2.1-4.9z" />
      </svg>
    ),
  },
  {
    to: '/search',
    label: '搜索',
    icon: (
      <svg viewBox="0 0 24 24" {...s} className="h-[22px] w-[22px]">
        <circle cx="11" cy="11" r="7" />
        <path d="m20 20-3.6-3.6" />
      </svg>
    ),
  },
  {
    to: '/rss',
    label: 'RSS',
    icon: (
      <svg viewBox="0 0 24 24" {...s} className="h-[22px] w-[22px]">
        <path d="M4 11a9 9 0 0 1 9 9" />
        <path d="M4 4a16 16 0 0 1 16 16" />
        <circle cx="5" cy="19" r="1.6" />
      </svg>
    ),
  },
  {
    to: '/settings',
    label: '设置',
    icon: (
      <svg viewBox="0 0 24 24" {...s} className="h-[22px] w-[22px]">
        <circle cx="12" cy="12" r="3.2" />
        <path d="M12 2v3M12 19v3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M2 12h3M19 12h3M4.9 19.1 7 17M17 7l2.1-2.1" />
      </svg>
    ),
  },
]

const moreItems = [
  {
    to: '/calendar',
    label: '放送日历',
    desc: '按星期查看在播番剧',
    icon: (
      <svg viewBox="0 0 24 24" {...s} className="h-[20px] w-[20px]">
        <rect x="3" y="5" width="18" height="16" rx="2.5" />
        <path d="M8 3v4M16 3v4M3 10h18" />
      </svg>
    ),
  },
  {
    to: '/collection',
    label: '我的收藏',
    desc: 'Bangumi 五状态收藏与评分',
    icon: (
      <svg viewBox="0 0 24 24" {...s} className="h-[20px] w-[20px]">
        <path d="M12 20s-7-4.4-7-10a4 4 0 0 1 7-2.6A4 4 0 0 1 19 10c0 5.6-7 10-7 10z" />
      </svg>
    ),
  },
  {
    to: '/tasks',
    label: '转存任务',
    desc: '转存进度与改名结果',
    icon: (
      <svg viewBox="0 0 24 24" {...s} className="h-[20px] w-[20px]">
        <path d="M4 7h16" />
        <path d="M4 12h16" />
        <path d="M4 17h10" />
      </svg>
    ),
  },
  {
    to: '/rules',
    label: '订阅规则',
    desc: '字幕组优先级与字幕类型',
    icon: (
      <svg viewBox="0 0 24 24" {...s} className="h-[20px] w-[20px]">
        <path d="M4 6h10M4 12h7M4 18h7" />
        <path d="m15 15 2.2 2.2L21 13.5" />
      </svg>
    ),
  },
  {
    to: '/status',
    label: '运行状态',
    desc: '请求、缓存、任务队列与资源',
    icon: (
      <svg viewBox="0 0 24 24" {...s} className="h-[20px] w-[20px]">
        <path d="M3 12h4l2.2-6 4.2 12L16 12h5" />
      </svg>
    ),
  },
]

/** 手机端悬浮胶囊 Dock（发现 / 搜索 / RSS / 设置 / 更多）；更多只保留任务、规则与退出 */
export default function MobileTabBar() {
  const [open, setOpen] = useState(false)
  const loc = useLocation()
  const nav = useNavigate()
  const { logout } = useAuth()
  const moreActive = ['/calendar', '/tasks', '/rules', '/collection', '/status'].includes(loc.pathname)

  useEffect(() => {
    setOpen(false)
  }, [loc.pathname])

  return (
    <>
      <nav
        aria-label="主导航"
        className="fixed inset-x-0 bottom-[calc(0.75rem+env(safe-area-inset-bottom))] z-dock flex justify-center px-4 md:hidden"
      >
        {/* 毛玻璃背景层：必须作为 nav 的直接子节点并置 z-index:-1，
            挂在胶囊内部时 backdrop-filter 实测不渲染（内容会清晰穿透，标签不可读）。
            底色取 55% 而非 25%：blur 不生效的浏览器里 25% 会被亮色文字完全压住，标签读不出来 */}
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-x-4 inset-y-0 z-[-1] mx-auto max-w-[420px] rounded-[26px] bg-black/55 backdrop-blur-2xl"
        />
        <div className="flex w-full max-w-[420px] items-center justify-around rounded-[26px] px-2 py-2 shadow-popup ring-1 ring-white/10">
          {tabs.map((t) => (
            <NavLink
              key={t.to}
              to={t.to}
              className={({ isActive }) =>
                `flex min-h-[44px] min-w-0 flex-1 flex-col items-center justify-center gap-1 rounded-2xl py-1.5 transition-colors duration-150 active:scale-[.96] ${
                  isActive ? 'text-brand-300' : 'text-fg-3'
                }`
              }
            >
              {t.icon}
              <span className="text-[10.5px] leading-3">{t.label}</span>
            </NavLink>
          ))}
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            className={`flex min-h-[44px] min-w-0 flex-1 flex-col items-center justify-center gap-1 rounded-2xl py-1.5 transition-colors duration-150 active:scale-[.96] ${
              moreActive || open ? 'text-brand-300' : 'text-fg-3'
            }`}
            aria-label="更多"
          >
            <svg viewBox="0 0 24 24" {...s} className="h-[22px] w-[22px]">
              <circle cx="5.5" cy="12" r="1.4" fill="currentColor" stroke="none" />
              <circle cx="12" cy="12" r="1.4" fill="currentColor" stroke="none" />
              <circle cx="18.5" cy="12" r="1.4" fill="currentColor" stroke="none" />
            </svg>
            <span className="text-[10.5px] leading-3">更多</span>
          </button>
        </div>
      </nav>

      {open && (
        <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/60 md:hidden" onClick={() => setOpen(false)}>
          <div
            className="w-full max-w-[480px] rounded-t-3xl bg-[#141414] px-4 pb-[calc(1rem+env(safe-area-inset-bottom)+4rem)] pt-3 shadow-popup"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="mx-auto mb-3 h-1 w-10 rounded-full bg-surface-4" />
            <div className="flex flex-col gap-1">
              {moreItems.map((it) => (
                <button
                  key={it.to}
                  type="button"
                  onClick={() => {
                    setOpen(false)
                    nav(it.to)
                  }}
                  className="flex w-full items-center gap-3 rounded-xl px-3 py-3 text-left transition-colors active:bg-surface-3"
                >
                  <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-surface-3 text-fg-2">
                    {it.icon}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block text-[14px] font-medium text-white">{it.label}</span>
                    <span className="mt-0.5 block truncate text-[11.5px] text-fg-4">{it.desc}</span>
                  </span>
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" className="h-4 w-4 shrink-0 text-fg-4">
                    <path d="m9 6 6 6-6 6" />
                  </svg>
                </button>
              ))}
              <button
                type="button"
                onClick={() => {
                  setOpen(false)
                  logout()
                }}
                className="mt-1 flex w-full items-center justify-center gap-2 rounded-xl px-3 py-3 text-[13.5px] text-red-300/85 transition-colors active:bg-surface-3"
              >
                退出登录
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  )
}