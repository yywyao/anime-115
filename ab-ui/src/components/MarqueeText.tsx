import { useEffect, useRef, useState } from 'react'

/** 单行过长时自动循环横向滚动（手机片名完整展示）；不溢出则普通截断 */
export default function MarqueeText({ text, className = '' }: { text: string; className?: string }) {
  const wrapRef = useRef<HTMLDivElement>(null)
  const spanRef = useRef<HTMLSpanElement>(null)
  const [overflow, setOverflow] = useState(false)
  const [hover, setHover] = useState(false)

  useEffect(() => {
    const check = () => {
      const w = wrapRef.current
      const s = spanRef.current
      if (!w || !s) return
      setOverflow(s.scrollWidth > w.clientWidth + 2)
    }
    check()
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(check) : null
    if (ro && wrapRef.current) ro.observe(wrapRef.current)
    window.addEventListener('resize', check)
    return () => {
      ro?.disconnect()
      window.removeEventListener('resize', check)
    }
  }, [text])

  return (
    <div
      ref={wrapRef}
      className={`relative min-w-0 overflow-hidden ${className}`}
      title={text}
      onMouseEnter={() => setHover(true)}
      onMouseLeave={() => setHover(false)}
    >
      <div
        className={`${overflow ? 'marquee-track' : 'inline-block max-w-full truncate align-bottom'} whitespace-nowrap`}
        style={overflow ? { animationPlayState: hover ? 'paused' : 'running' } : undefined}
      >
        <span ref={spanRef} className={overflow ? 'inline-block pr-12' : ''}>
          {text}
        </span>
        {overflow && (
          <span aria-hidden="true" className="inline-block pr-12">
            {text}
          </span>
        )}
      </div>
    </div>
  )
}