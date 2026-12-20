import { useRef } from 'react'
import type { KeyboardEvent as ReactKeyboardEvent, MouseEvent as ReactMouseEvent, PointerEvent as ReactPointerEvent, ReactNode } from 'react'

interface RailProps {
  children: ReactNode
  className?: string
  /** 横向可滚动内容的可访问名称（读屏与键盘用户用） */
  label?: string
}

/** 横向榜单：鼠标拖动 / 触屏原生滑动 / 键盘方向键，不劫持鼠标滚轮，也不放悬浮箭头 */
export default function Rail({ children, className = '', label }: RailProps) {
  const ref = useRef<HTMLDivElement | null>(null)
  const drag = useRef({ down: false, x: 0, left: 0, moved: 0, captured: false })

  function onPointerDown(e: ReactPointerEvent) {
    if (e.pointerType !== 'mouse' || e.button !== 0) return
    const el = ref.current
    if (!el || el.scrollWidth <= el.clientWidth + 4) return
    // 按下时不立即捕获指针：否则 click 会被重定向到 Rail，卡片单击无法进入详情。
    // 等到指针真正移动超过阈值后再捕获，单击保持浏览器原生行为。
    drag.current = { down: true, x: e.clientX, left: el.scrollLeft, moved: 0, captured: false }
  }

  function onPointerMove(e: ReactPointerEvent) {
    if (!drag.current.down) return
    const el = ref.current
    if (!el) return
    const dx = e.clientX - drag.current.x
    if (Math.abs(dx) > 4) {
      if (!drag.current.captured) {
        try {
          el.setPointerCapture(e.pointerId)
          drag.current.captured = true
        } catch {
          /* ignore */
        }
      }
      // 拖动开始后阻止残留的文字选择/原生拖拽行为
      e.preventDefault()
      drag.current.moved = Math.max(drag.current.moved, Math.abs(dx))
      el.scrollLeft = drag.current.left - dx
    }
  }

  function endDrag(e: ReactPointerEvent) {
    if (!drag.current.down) return
    drag.current.down = false
    if (drag.current.captured) {
      drag.current.captured = false
      try {
        ref.current?.releasePointerCapture(e.pointerId)
      } catch {
        /* ignore */
      }
    }
  }

  function onClickCapture(e: ReactMouseEvent) {
    if (drag.current.moved > 6) {
      e.stopPropagation()
      e.preventDefault()
    }
    drag.current.moved = 0
  }

  // 键盘：←/→ 翻一屏，Home/End 到两端
  function onKeyDown(e: ReactKeyboardEvent) {
    const el = ref.current
    if (!el) return
    const step = Math.max(160, Math.round(el.clientWidth * 0.8))
    if (e.key === 'ArrowRight') el.scrollBy({ left: step, behavior: 'smooth' })
    else if (e.key === 'ArrowLeft') el.scrollBy({ left: -step, behavior: 'smooth' })
    else if (e.key === 'Home') el.scrollTo({ left: 0, behavior: 'smooth' })
    else if (e.key === 'End') el.scrollTo({ left: el.scrollWidth, behavior: 'smooth' })
    else return
    e.preventDefault()
  }

  return (
    <div
      ref={ref}
      data-rail
      tabIndex={0}
      role="region"
      aria-label={label}
      onKeyDown={onKeyDown}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={endDrag}
      onPointerCancel={endDrag}
      onLostPointerCapture={() => {
        drag.current.down = false
        drag.current.captured = false
      }}
      onClickCapture={onClickCapture}
      onDragStart={(e) => e.preventDefault()}
      className={`no-scrollbar flex cursor-grab select-none gap-4 overflow-x-auto rounded-lg py-3 active:cursor-grabbing ${className}`}
    >
      {children}
    </div>
  )
}
