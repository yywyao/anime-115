import { useLayoutEffect, useRef, type RefObject } from 'react'
import { useLocation, useNavigationType } from 'react-router-dom'

interface Position {
  top: number
  rails: number[]
  card?: string
}

// One entry per history location. Keep navigation state in memory, never persist account data.
export function useViewPosition(main: RefObject<HTMLElement>, authed: boolean) {
  const { key, pathname } = useLocation()
  const action = useNavigationType()
  const positions = useRef(new Map<string, Position>())
  useLayoutEffect(() => {
    if (!authed) {
      positions.current.clear()
      return
    }
    const root = main.current
    if (!root) return
    const rails = () => Array.from(root.querySelectorAll<HTMLElement>('[data-rail]'))
    const saved = action === 'POP' ? positions.current.get(key) : undefined
    let card: string | undefined
    const capture = (event: Event) => {
      const target = event.target as HTMLElement
      card = target.closest<HTMLElement>('[data-card]')?.dataset.card
    }
    root.addEventListener('focusin', capture)
    root.addEventListener('click', capture, true)
    if (action !== 'REPLACE') root.scrollTop = 0
    let raf = 0
    const stop = () => {
      observer.disconnect()
      window.clearTimeout(timer)
      if (raf) window.cancelAnimationFrame(raf)
      root.removeEventListener('wheel', stop)
      root.removeEventListener('touchstart', stop)
      root.removeEventListener('keydown', stop)
    }
    const restore = () => {
      if (!saved) return
      const target = saved.card && root.querySelector<HTMLElement>('[data-card="' + saved.card + '"] [role=button]')
      if (saved.card && !target) return
      if (root.scrollHeight - root.clientHeight < saved.top - 1) return
      rails().forEach((el, i) => { el.scrollLeft = saved.rails[i] || 0 })
      root.scrollTop = saved.top
      if (target) target.focus({ preventScroll: true })
      stop()
    }
    const scheduleRestore = () => {
      if (raf) return
      raf = window.requestAnimationFrame(() => { raf = 0; restore() })
    }
    const observer = new MutationObserver(scheduleRestore)
    const timer = window.setTimeout(stop, 4000)
    if (saved) {
      observer.observe(root, {childList:true, subtree:true})
      root.addEventListener('wheel', stop, {passive:true})
      root.addEventListener('touchstart', stop, {passive:true})
      root.addEventListener('keydown', stop)
      scheduleRestore()
    }
    // Record scroll before React removes the old page, including browser back and touch navigation.
    let top = root.scrollTop
    let offsets = rails().map(el => el.scrollLeft)
    const remember = (event: Event) => {
      if (event.target === root) top = root.scrollTop
      if ((event.target as HTMLElement).hasAttribute('data-rail')) offsets = rails().map(el => el.scrollLeft)
    }
    root.addEventListener('scroll', remember, true)
    return () => {
      stop()
      root.removeEventListener('scroll', remember, true)
      root.removeEventListener('focusin', capture)
      root.removeEventListener('click', capture, true)
      if (!['/discover','/search','/calendar','/rss','/tasks','/collection'].includes(pathname)) return
      const map = positions.current
      map.set(key, {top, rails:offsets, card})
      if (map.size > 32) map.delete(map.keys().next().value)
    }
  }, [key, pathname, action, authed, main])
}
