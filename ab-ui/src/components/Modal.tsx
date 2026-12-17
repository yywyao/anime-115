import { useEffect, useRef } from 'react'
import { createPortal } from 'react-dom'

const FOCUSABLE =
  'a[href],button:not([disabled]),input:not([disabled]),textarea:not([disabled]),select:not([disabled]),[tabindex]:not([tabindex="-1"])'

export default function Modal({
  open,
  onClose,
  title,
  children,
  footer,
  width = 'max-w-lg',
}: {
  open: boolean
  onClose: () => void
  title?: React.ReactNode
  children: React.ReactNode
  footer?: React.ReactNode
  width?: string
}) {
  const panelRef = useRef<HTMLDivElement>(null)
  const restoreRef = useRef<HTMLElement | null>(null)

  // Escape 关闭 + 焦点陷阱 + 关闭后把焦点还给触发元素
  useEffect(() => {
    if (!open) return
    restoreRef.current = document.activeElement as HTMLElement | null

    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation()
        onClose()
        return
      }
      if (e.key !== 'Tab') return
      const panel = panelRef.current
      if (!panel) return
      const nodes = Array.from(panel.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
        (n) => n.offsetParent !== null,
      )
      if (!nodes.length) return
      const first = nodes[0]
      const last = nodes[nodes.length - 1]
      const active = document.activeElement as HTMLElement | null
      if (e.shiftKey && (active === first || !panel.contains(active))) {
        e.preventDefault()
        last.focus()
      } else if (!e.shiftKey && active === last) {
        e.preventDefault()
        first.focus()
      }
    }
    window.addEventListener('keydown', onKey)
    // 打开时把焦点移进弹窗（优先第一个可聚焦元素）
    const t = window.setTimeout(() => {
      const panel = panelRef.current
      const first = panel?.querySelector<HTMLElement>(FOCUSABLE)
      first?.focus()
    }, 0)

    return () => {
      window.removeEventListener('keydown', onKey)
      window.clearTimeout(t)
      restoreRef.current?.focus?.()
    }
  }, [open, onClose])

  if (!open) return null

  // 挂到 body：避免被详情页等带 z-index 的祖先限住层级，压在侧栏 / 底部导航之上
  return createPortal(
    <div
      className="fixed inset-0 z-modal grid place-items-center bg-black/65 p-4 backdrop-blur-sm animate-fade-in max-sm:place-items-end max-sm:p-0"
      onMouseDown={(e) => e.target === e.currentTarget && onClose()}
    >
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-label={typeof title === 'string' ? title : undefined}
        className={`sheet w-full ${width} max-h-[88vh] overflow-y-auto rounded-2xl bg-[#141414] shadow-popup animate-scale-in`}
      >
        {title && (
          <div className="sticky top-0 z-10 flex items-center justify-between bg-[#141414]/95 px-6 pb-2 pt-5 backdrop-blur">
            <div className="min-w-0 text-base font-semibold text-fg-1">{title}</div>
            <button
              onClick={onClose}
              className="grid h-8 w-8 shrink-0 place-items-center rounded-lg text-fg-3 transition hover:bg-surface-4 hover:text-fg-1"
              aria-label="关闭"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" className="h-[18px] w-[18px]">
                <path d="M18 6 6 18M6 6l12 12" />
              </svg>
            </button>
          </div>
        )}
        <div className="px-6 py-5">{children}</div>
        {footer && (
          <div className="sticky bottom-0 flex justify-end gap-2 bg-[#141414]/95 px-6 pb-5 pt-2 backdrop-blur">
            {footer}
          </div>
        )}
      </div>
    </div>,
    document.body,
  )
}
