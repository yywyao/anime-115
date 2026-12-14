const tabPaths = ['/home', '/search', '/calendar', '/collections']
const previousPaths = new Map<string, string>()

export function mobileViewport() {
    return typeof window !== 'undefined' && window.matchMedia('(max-width: 1023px)').matches
}

export function mobileTab(path: string) {
    const canonical = path === '/' ? '/home' : path === '/schedule' ? '/calendar' : path
    return tabPaths.includes(canonical) ? canonical : undefined
}

export function rememberMobileTab(path: string, search: string) {
    const tab = mobileTab(path)
    if (tab && mobileViewport()) previousPaths.set(tab, tab + search)
}

export function mobileDestination(tab: string) {
    return previousPaths.get(tab) || tab
}
