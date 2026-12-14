import { SeaLink } from '@/components/shared/sea-link'
import { useLayoutEffect, useState } from 'react'
import { LuBookmark, LuCalendarDays, LuHouse, LuSearch } from 'react-icons/lu'
import { mobileDestination, mobileViewport, rememberMobileTab } from './mobile-tabs'
import './mobile-dock.css'

const items = [
    { href: '/home', label: '首页', Icon: LuHouse },
    { href: '/search', label: '搜索', Icon: LuSearch },
    { href: '/calendar', label: '日历', Icon: LuCalendarDays },
    { href: '/collections', label: '收藏', Icon: LuBookmark },
]

export function MobileDock({ path, search }: { path: string; search: string }) {
    useLayoutEffect(() => {
        const mobile = window.matchMedia('(max-width: 1023px)')
        const remember = () => rememberMobileTab(path, search)
        remember()
        mobile.addEventListener('change', remember)
        return () => mobile.removeEventListener('change', remember)
    }, [path, search])
    const [keyboardOpen, setKeyboardOpen] = useState(false)
    const [pressed, setPressed] = useState<string | null>(null)
    useLayoutEffect(() => {
        const viewport = window.visualViewport
        if (!viewport) return
        const update = () => {
            const editing = document.activeElement?.matches('input:not([readonly]), textarea:not([readonly]), [contenteditable="true"]')
            // Ignore small toolbar changes and pinch zoom.
            setKeyboardOpen(Boolean(editing && mobileViewport() && viewport.scale === 1 && window.innerHeight - viewport.height > 120))
        }
        update()
        viewport.addEventListener('resize', update)
        document.addEventListener('focusin', update)
        document.addEventListener('focusout', update)
        return () => {
            viewport.removeEventListener('resize', update)
            document.removeEventListener('focusin', update)
            document.removeEventListener('focusout', update)
        }
    }, [])
    if (keyboardOpen) return null
    const selected = items.findIndex(item => item.href === path)
    return <nav aria-label="移动主导航" data-mobile-dock className="fixed z-40 lg:hidden">
        <div className="mobile-dock-track">
            {selected >= 0 && <span aria-hidden="true" className="mobile-dock-marker"
                style={{ transform: `translateX(${selected * 100}%)` }} />}
            {items.map(({ href, label, Icon }) => {
                const current = path === href
                return <SeaLink key={href} href={current ? href + search : mobileDestination(href)} aria-current={current ? 'page' : undefined}
                    data-pressed={pressed === href || undefined}
                    onPointerDown={event => { if (event.isPrimary && event.button === 0) setPressed(href) }}
                    onPointerUp={() => setPressed(null)}
                    onPointerCancel={() => setPressed(null)}
                    onPointerLeave={() => setPressed(null)}
                    onClick={event => {
                        if (!current || event.button || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
                        event.preventDefault()
                        window.scrollTo({ top: 0, behavior: 'instant' })
                    }}
                    aria-label={label} className="mobile-dock-tab">
                    <Icon aria-hidden="true" strokeWidth={1.9} />
                    <span>{label}</span>
                </SeaLink>
            })}
        </div>
    </nav>
}
