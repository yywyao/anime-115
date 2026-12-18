import type { ReactNode, SVGProps } from 'react'

export type IconName =
  | 'discover'
  | 'calendar'
  | 'search'
  | 'library'
  | 'rss'
  | 'tasks'
  | 'rules'
  | 'collection'
  | 'status'
  | 'settings'
  | 'logout'
  | 'more'
  | 'play'
  | 'star'
  | 'warning'
  | 'help'
  | 'inbox'
  | 'close'
  | 'chevron-right'
  | 'chevron-down'
  | 'chevron-left'
  | 'chevron-up'
  | 'check'
  | 'plus'
  | 'trash'

interface IconProps extends Omit<SVGProps<SVGSVGElement>, 'name' | 'title'> {
  name: IconName
  size?: number
  title?: string
}

/** Anime115 图标系统：24×24 画布、圆角几何、1.8px 圆头描边；品牌图标不在此处。 */
const GLYPHS: Record<IconName, ReactNode> = {
  discover: (
    <>
      <rect x="3.5" y="5" width="17" height="14" rx="4.5" />
      <path d="M10.2 9.2v5.6l4.8-2.8-4.8-2.8Z" fill="currentColor" stroke="none" />
      <path d="M7.2 8.4v1.2M6.6 9h1.2" />
    </>
  ),
  calendar: (
    <>
      <rect x="3.5" y="5" width="17" height="15" rx="3.5" />
      <path d="M8 3.5v3M16 3.5v3M3.5 9.5h17" />
      <path d="M8 14h2M12 14h1.5" />
      <path d="M15.5 13.4v4l3.2-2-3.2-2Z" fill="currentColor" stroke="none" />
    </>
  ),
  search: (
    <>
      <circle cx="11" cy="11" r="6.5" />
      <path d="m19.8 19.8-4.2-4.2" />
      <path d="M8.2 9.5a3.5 3.5 0 0 1 2.1-1.8" />
    </>
  ),
  library: (
    <>
      <path d="M4.2 6.5A2.5 2.5 0 0 1 6.7 4h12.9v16H6.7a2.5 2.5 0 0 1-2.5-2.5v-11Z" />
      <path d="M8.6 4v16" />
      <path d="M12.2 8.2h4.2M12.2 12h3" />
    </>
  ),
  rss: (
    <>
      <path d="M4.5 11.5a8 8 0 0 1 8 8" />
      <path d="M4.5 5a14.5 14.5 0 0 1 14.5 14.5" />
      <circle cx="5.5" cy="18.5" r="1.5" fill="currentColor" stroke="none" />
    </>
  ),
  tasks: (
    <>
      <rect x="3.5" y="4.5" width="17" height="15" rx="4" />
      <path d="M7.5 9h5M7.5 12.5h4" />
      <path d="M14.6 10.4 18 13.5l-3.4 3.1" />
      <path d="M18 13.5h-4.6" />
    </>
  ),
  rules: (
    <>
      <rect x="4" y="4" width="16" height="16" rx="4" />
      <path d="M8 9h4M8 13h3" />
      <path d="m12.8 15.1 1.6 1.6 3.1-3.7" />
    </>
  ),
  collection: (
    <>
      <path d="M6.5 4h11A1.5 1.5 0 0 1 19 5.5V20l-7-3.8L5 20V5.5A1.5 1.5 0 0 1 6.5 4Z" />
      <path d="M9.5 9.6c0-1.3 1-2.2 2.5-1.4 1.5-.8 2.5.1 2.5 1.4 0 1.8-2.5 3.2-2.5 3.2S9.5 11.4 9.5 9.6Z" />
    </>
  ),
  status: (
    <>
      <rect x="3.5" y="4.5" width="17" height="15" rx="4" />
      <path d="M6.5 12h2.6l1.6-3.4 2.7 6.8 1.7-3.4h2.6" />
    </>
  ),
  settings: (
    <>
      <path d="M5 7h7M16 7h3M5 12h3M12 12h7M5 17h8M17 17h2" />
      <circle cx="14" cy="7" r="2" />
      <circle cx="10" cy="12" r="2" />
      <circle cx="15" cy="17" r="2" />
    </>
  ),
  logout: (
    <>
      <path d="M10 4H6.5A2.5 2.5 0 0 0 4 6.5v11A2.5 2.5 0 0 0 6.5 20H10" />
      <path d="M10 12h9.5M15.5 8l4 4-4 4" />
    </>
  ),
  more: (
    <>
      <circle cx="6" cy="12" r="1.5" fill="currentColor" stroke="none" />
      <circle cx="12" cy="12" r="1.5" fill="currentColor" stroke="none" />
      <circle cx="18" cy="12" r="1.5" fill="currentColor" stroke="none" />
    </>
  ),
  play: <path d="M8.5 6.2v11.6a1 1 0 0 0 1.53.85l9-5.8a1 1 0 0 0 0-1.7l-9-5.8A1 1 0 0 0 8.5 6.2Z" fill="currentColor" stroke="none" />,
  star: (
    <path
      d="M12 3.2l2.72 5.5 6.08.88-4.4 4.3 1.04 6.06L12 17.08 6.56 19.94 7.6 13.88 3.2 9.58l6.08-.88L12 3.2Z"
      fill="currentColor"
      stroke="currentColor"
      strokeWidth="1.2"
    />
  ),
  warning: (
    <>
      <path d="M12 4.5 3.8 18.3a1.7 1.7 0 0 0 1.47 2.5h13.46a1.7 1.7 0 0 0 1.47-2.5L12 4.5Z" />
      <path d="M12 9.5v4.2M12 17h.01" />
    </>
  ),
  help: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M9.6 9.4a2.6 2.6 0 1 1 4 2.2c-.8.5-1.6 1-1.6 2" />
      <path d="M12 16.8h.01" />
    </>
  ),
  inbox: (
    <>
      <path d="M4 13.5 6.2 5.8A2 2 0 0 1 8.1 4.5h7.8a2 2 0 0 1 1.9 1.3L20 13.5v3A2.5 2.5 0 0 1 17.5 19h-11A2.5 2.5 0 0 1 4 16.5v-3Z" />
      <path d="M4 13.5h4.3l1.2 2h5l1.2-2H20" />
    </>
  ),
  close: <path d="M7 7l10 10M17 7 7 17" />,
  'chevron-right': <path d="m9.5 6.5 5.7 5.5-5.7 5.5" />,
  'chevron-down': <path d="m6.5 9.5 5.5 5.7 5.5-5.7" />,
  'chevron-left': <path d="m14.5 6.5-5.7 5.5 5.7 5.5" />,
  'chevron-up': <path d="m6.5 14.5 5.5-5.7 5.5 5.7" />,
  check: <path d="m5 12.5 4.3 4.3L19 7" />,
  plus: <path d="M12 5v14M5 12h14" />,
  trash: (
    <>
      <path d="M4.5 7h15M9.5 7V4.8h5V7M6.5 7l.8 12.2h9.4l.8-12.2" />
      <path d="M10 11v5M14 11v5" />
    </>
  ),
}

export function Icon({ name, size = 22, title, className = '', ...rest }: IconProps) {
  return (
    <svg
      viewBox="0 0 24 24"
      width={size}
      height={size}
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      focusable="false"
      role={title ? 'img' : undefined}
      aria-hidden={title ? undefined : true}
      aria-label={title}
      className={`inline-block shrink-0 transition-[color,opacity,transform] duration-150 ease-out motion-reduce:transition-none ${className}`}
      {...rest}
    >
      {title && <title>{title}</title>}
      {GLYPHS[name]}
    </svg>
  )
}

export default Icon