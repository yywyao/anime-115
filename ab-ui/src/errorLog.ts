const errors: string[] = []

if (typeof window !== 'undefined') {
  window.addEventListener('error', (event) => {
    const msg = event?.message || (event?.error && String(event.error)) || 'Unknown error'
    errors.push(String(msg).slice(0, 300))
    if (errors.length > 30) errors.shift()
  })
  window.addEventListener('unhandledrejection', (event) => {
    const reason: any = event?.reason
    const msg = reason?.message || String(reason || 'Unhandled rejection')
    errors.push(String(msg).slice(0, 300))
    if (errors.length > 30) errors.shift()
  })
}

export function recentBrowserErrors(limit = 5): string[] {
  return errors.slice(-limit)
}