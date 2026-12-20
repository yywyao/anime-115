import { useState } from 'react'
import { NavLink } from 'react-router-dom'
import { useAuth } from '../App'
import Icon, { type IconName } from './Icon'
import HelpGuideModal from './HelpGuideModal'

const nav: { to: string; label: string; icon: IconName }[] = [
  { to: '/discover', label: '发现', icon: 'discover' },
  { to: '/calendar', label: '放送日历', icon: 'calendar' },
  { to: '/search', label: '搜索', icon: 'search' },
  { to: '/rss', label: '订阅管理', icon: 'rss' },
  { to: '/tasks', label: '转存任务', icon: 'tasks' },
  { to: '/rules', label: '订阅规则', icon: 'rules' },
  { to: '/collection', label: '收藏', icon: 'collection' },
  { to: '/status', label: '运行状态', icon: 'status' },
  { to: '/settings', label: '设置', icon: 'settings' },
]

function Tip({ text }: { text: string }) {
  return (
    <span className="pointer-events-none absolute left-full z-50 ml-3 whitespace-nowrap rounded-md bg-[#161616] px-2.5 py-1.5 text-[11px] text-fg-2 opacity-0 shadow-popup transition-opacity duration-150 group-hover:opacity-100">
      {text}
    </span>
  )
}

export default function Sidebar() {
  const { logout } = useAuth()
  const [guideOpen, setGuideOpen] = useState(false)
  return (
    <aside className="desktop-nav flex h-full w-[68px] shrink-0 flex-col items-center bg-transparent py-3">
      <a
        href="#/discover"
        className="mb-6 block h-10 w-10 shrink-0 overflow-hidden rounded-[11px] transition-transform duration-200 ease-expo hover:scale-[1.04]"
        title="Anime115"
      >
        <img src="./logo-a-192.png" alt="Anime115" className="h-full w-full object-cover" />
      </a>

      <nav aria-label="主导航" className="flex flex-1 flex-col items-center gap-1.5">
        {nav.map((n) => (
          <NavLink
            key={n.to}
            to={n.to}
            title={n.label}
            className={({ isActive }) =>
              `group relative grid h-11 w-11 place-items-center rounded-[10px] transition-all duration-200 ease-out active:scale-[.96] ${
                isActive ? 'bg-surface-4 scale-[1.03] text-white' : 'text-fg-3 hover:bg-surface-2 hover:text-white'
              }`
            }
          >
            <Icon name={n.icon} size={22} />
            <Tip text={n.label} />
          </NavLink>
        ))}
      </nav>

      <div className="flex flex-col items-center gap-1.5">
        <button
          type="button"
          onClick={() => setGuideOpen(true)}
          aria-label="使用指南"
          title="使用指南"
          className="group relative grid h-11 w-11 place-items-center rounded-[10px] text-fg-3 transition-colors duration-150 hover:bg-surface-2 hover:text-white"
        >
          <Icon name="help" size={21} />
          <Tip text="使用指南" />
        </button>
        <button
          onClick={logout}
          title="退出登录"
          className="group relative grid h-11 w-11 place-items-center rounded-[10px] text-fg-3 transition-colors duration-150 hover:text-red-300"
        >
          <Icon name="logout" size={21} />
          <Tip text="退出登录" />
        </button>
      </div>
      <HelpGuideModal open={guideOpen} onClose={() => setGuideOpen(false)} />
    </aside>
  )
}
