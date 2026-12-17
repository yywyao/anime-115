import type { ReactNode } from 'react'

type Kind = 'loading' | 'empty' | 'error'

interface StateBlockProps {
  kind: Kind
  title?: ReactNode
  desc?: ReactNode
  /** 主操作（重试 / 去设置 / 新建等） */
  action?: ReactNode
  /** 次操作（返回等） */
  secondary?: ReactNode
  className?: string
}

/** 全站统一的加载 / 空 / 错误态：同一套间距、字号与操作位 */
export default function StateBlock({ kind, title, desc, action, secondary, className = '' }: StateBlockProps) {
  return (
    <div className={`state-block ${className}`} role={kind === 'error' ? 'alert' : 'status'} aria-live="polite">
      {kind === 'loading' && (
        <div
          className="h-7 w-7 animate-spin rounded-full border-2 border-brand-500/30 border-t-brand-400"
          aria-hidden="true"
        />
      )}
      {kind === 'empty' && (
        <svg
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.5"
          strokeLinecap="round"
          strokeLinejoin="round"
          className="h-8 w-8 text-fg-4"
          aria-hidden="true"
        >
          <rect x="3" y="4" width="18" height="16" rx="2.5" />
          <path d="M3 10h18M8 15h5" />
        </svg>
      )}
      {kind === 'error' && (
        <svg
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.5"
          strokeLinecap="round"
          strokeLinejoin="round"
          className="h-8 w-8 text-state-warn/80"
          aria-hidden="true"
        >
          <path d="M12 9v4M12 17h.01" />
          <path d="M10.3 3.9 2.6 17a2 2 0 0 0 1.7 3h15.4a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z" />
        </svg>
      )}
      {title && <div className="state-title">{title}</div>}
      {desc && <div className="state-desc">{desc}</div>}
      {(action || secondary) && (
        <div className="mt-1 flex flex-wrap items-center justify-center gap-2">
          {action}
          {secondary}
        </div>
      )}
    </div>
  )
}
