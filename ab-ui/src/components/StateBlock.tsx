import type { ReactNode } from 'react'
import Icon from './Icon'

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
      {kind === 'empty' && <Icon name="inbox" size={32} className="text-fg-4" />}
      {kind === 'error' && <Icon name="warning" size={32} className="text-state-warn/80" />}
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
