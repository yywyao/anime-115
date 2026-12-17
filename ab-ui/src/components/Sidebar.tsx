import { NavLink } from 'react-router-dom'
import { useAuth } from '../App'

const s = {
  fill: 'none',
  stroke: 'currentColor',
  strokeWidth: 1.6,
  strokeLinecap: 'round' as const,
  strokeLinejoin: 'round' as const,
}

const Icon = {
  search: (
    <svg viewBox="0 0 24 24" {...s} className="h-[22px] w-[22px]">
      <circle cx="11" cy="11" r="7" />
      <path d="m20 20-3.6-3.6" />
    </svg>
  ),
  discover: (
    <svg viewBox="0 0 24 24" {...s} className="h-[22px] w-[22px]">
      <circle cx="12" cy="12" r="9" />
      <path d="m15.5 8.5-2.1 4.9-4.9 2.1 2.1-4.9z" />
    </svg>
  ),
  calendar: (
    <svg viewBox="0 0 24 24" {...s} className="h-[22px] w-[22px]">
      <rect x="3" y="5" width="18" height="16" rx="2.5" />
      <path d="M8 3v4M16 3v4M3 10h18" />
      <path d="M8 14h2M14 14h2M8 17.5h2M14 17.5h2" />
    </svg>
  ),
  library: (
    <svg viewBox="0 0 24 24" {...s} className="h-[22px] w-[22px]">
      <path d="M4 6.5A2.5 2.5 0 0 1 6.5 4H20v16H6.5A2.5 2.5 0 0 1 4 17.5z" />
      <path d="M8 4v16" />
      <path d="M12 8h5" />
    </svg>
  ),
  rss: (
    <svg viewBox="0 0 24 24" {...s} className="h-[22px] w-[22px]">
      <path d="M4 11a9 9 0 0 1 9 9" />
      <path d="M4 4a16 16 0 0 1 16 16" />
      <circle cx="5" cy="19" r="1.6" />
    </svg>
  ),
  tasks: (
    <svg viewBox="0 0 24 24" {...s} className="h-[22px] w-[22px]">
      <path d="M4 7h16" />
      <path d="M4 12h16" />
      <path d="M4 17h10" />
    </svg>
  ),
  settings: (
    <svg viewBox="0 0 24 24" {...s} className="h-[22px] w-[22px]">
      <circle cx="12" cy="12" r="3.2" />
      <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.6h.09A1.65 1.65 0 0 0 10.6 3.09V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
    </svg>
  ),
  rules: (
    <svg viewBox="0 0 24 24" {...s} className="h-[22px] w-[22px]">
      <path d="M4 6h10M4 12h7M4 18h7" />
      <path d="m15 15 2.2 2.2L21 13.5" />
      <path d="M16.5 5.5 18 4l1.5 1.5L18 7z" />
    </svg>
  ),
  status: (
    <svg viewBox="0 0 24 24" {...s} className="h-[22px] w-[22px]">
      <path d="M3 12h4l2.2-6 4.2 12L16 12h5" />
    </svg>
  ),
  collection: (
    <svg viewBox="0 0 24 24" {...s} className="h-[22px] w-[22px]">
      <path d="M12 20s-7-4.4-7-10a4 4 0 0 1 7-2.6A4 4 0 0 1 19 10c0 5.6-7 10-7 10z" />
    </svg>
  ),
  logout: (
    <svg viewBox="0 0 24 24" {...s} className="h-[21px] w-[21px]">
      <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
      <path d="m16 16 4-4-4-4" />
      <path d="M20 12H9" />
    </svg>
  ),
}

const nav = [
  { to: '/discover', label: '发现', icon: Icon.discover },
  { to: '/calendar', label: '放送日历', icon: Icon.calendar },
  { to: '/search', label: '搜索', icon: Icon.search },
  { to: '/rss', label: 'RSS 管理', icon: Icon.rss },
  { to: '/tasks', label: '转存任务', icon: Icon.tasks },
  { to: '/rules', label: '订阅规则', icon: Icon.rules },
  { to: '/collection', label: '收藏', icon: Icon.collection },
  { to: '/status', label: '运行状态', icon: Icon.status },
  { to: '/settings', label: '设置', icon: Icon.settings },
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
  return (
    <aside className="flex h-full w-[68px] shrink-0 flex-col items-center bg-transparent py-3">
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
            {n.icon}
            <Tip text={n.label} />
          </NavLink>
        ))}
      </nav>

      <div className="flex flex-col items-center gap-1.5">
        <button
          onClick={logout}
          title="退出登录"
          className="group relative grid h-11 w-11 place-items-center rounded-[10px] text-fg-3 transition-colors duration-150 hover:text-red-300"
        >
          {Icon.logout}
          <Tip text="退出登录" />
        </button>
      </div>
    </aside>
  )
}