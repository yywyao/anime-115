import { useEffect, useRef, useState } from 'react'
import { NavLink, useLocation, useNavigate } from 'react-router-dom'
import { useAuth } from '../App'
import Icon, { type IconName } from './Icon'
import HelpGuideModal from './HelpGuideModal'

const tabs: { to: string; label: string; icon: IconName }[] = [
  { to: '/discover', label: '发现', icon: 'discover' },
  { to: '/search', label: '搜索', icon: 'search' },
  { to: '/rss', label: '订阅', icon: 'rss' },
  { to: '/tasks', label: '任务', icon: 'tasks' },
]

const moreItems: { to: string; label: string; icon: IconName }[] = [
  { to: '/calendar', label: '放送日历', icon: 'calendar' },
  { to: '/collection', label: '我的收藏', icon: 'collection' },
  { to: '/rules', label: '订阅规则', icon: 'rules' },
  { to: '/status', label: '运行状态', icon: 'status' },
  { to: '/settings', label: '设置', icon: 'settings' },
]

/** 手机端悬浮胶囊 Dock（发现 / 搜索 / RSS / 设置 / 更多）；更多保留日历、收藏、任务与规则 */
export default function MobileTabBar() {
  const [open, setOpen] = useState(false)
  const [guideOpen, setGuideOpen] = useState(false)
  const loc = useLocation()
  const nav = useNavigate()
  const { logout } = useAuth()
  const moreActive = moreItems.some(item => item.to === loc.pathname)
  const sheet = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = sheet.current
    if (!open || !dialog) return
    dialog.showModal()
    const mq = window.matchMedia('(min-width: 768px)')
    const close = () => setOpen(false)
    mq.addEventListener('change', close)
    return () => {
      mq.removeEventListener('change', close)
      dialog.close()
    }
  }, [open])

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
                  isActive ? 'bg-white/10 text-white' : 'text-fg-3'
                }`
              }
            >
              <Icon name={t.icon} size={22} />
              <span className="text-[10.5px] leading-3">{t.label}</span>
            </NavLink>
          ))}
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            className={`flex min-h-[44px] min-w-0 flex-1 flex-col items-center justify-center gap-1 rounded-2xl py-1.5 transition-colors duration-150 active:scale-[.96] ${
              moreActive || open ? 'bg-white/10 text-white' : 'text-fg-3'
            }`}
            aria-label="更多"
            aria-haspopup="dialog"
            aria-expanded={open}
          >
            <Icon name="more" size={22} />
            <span className="text-[10.5px] leading-3">更多</span>
          </button>
        </div>
      </nav>

      {open && (
        <dialog ref={sheet} aria-label="更多功能" onCancel={() => setOpen(false)}
          className="m-0 mt-auto w-full max-w-none bg-transparent text-fg-1 backdrop:bg-black/60" onClick={() => setOpen(false)}>
          <div
            className="mx-auto max-h-[85dvh] w-full max-w-[480px] overflow-y-auto rounded-t-3xl bg-[#141414] px-4 pb-[calc(1rem+env(safe-area-inset-bottom))] pt-3 shadow-popup"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="mx-auto mb-3 h-1 w-10 rounded-full bg-surface-4" />
            <div className="flex items-center justify-between px-3">
              <h2 className="section-title">更多功能</h2>
              <button aria-label="关闭" className="grid h-11 w-11 place-items-center" onClick={() => setOpen(false)}><Icon name="close" size={20}/></button>
            </div>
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
                    <Icon name={it.icon} size={20} />
                  </span>
                  <span className="min-w-0 flex-1 truncate text-[14px] font-medium text-white">{it.label}</span>
                  <Icon name="chevron-right" size={16} className="text-fg-4" />
                </button>
              ))}
              <button
                type="button"
                onClick={() => {
                  setOpen(false)
                  setGuideOpen(true)
                }}
                className="flex w-full items-center gap-3 rounded-xl px-3 py-3 text-left transition-colors active:bg-surface-3"
              >
                <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-surface-3 text-fg-2">
                  <Icon name="help" size={20} />
                </span>
                <span className="min-w-0 flex-1 truncate text-[14px] font-medium text-white">使用指南</span>
                <Icon name="chevron-right" size={16} className="text-fg-4" />
              </button>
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
        </dialog>
      )}
      <HelpGuideModal open={guideOpen} onClose={() => setGuideOpen(false)} />
    </>
  )
}
