const API = '/api/v1'
const APP = `${API}/anime115`

const inflightGets = new Map<string, Promise<any>>()

export async function request<T = any>(path: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method || 'GET').toUpperCase()
  const dedupeKey = method === 'GET' && !init.signal && !init.body ? path : ''
  if (dedupeKey) {
    const existing = inflightGets.get(dedupeKey)
    if (existing) return existing as Promise<T>
  }
  const task = (async () => {
    const resp = await fetch(path, {
      credentials: 'same-origin',
      headers: {
        ...(init.body ? { 'Content-Type': 'application/json' } : {}),
        ...(init.headers || {}),
      },
      ...init,
    })
    if (resp.status === 401) {
      const err = new Error('未登录或登录已过期')
      ;(err as any).unauthorized = true
      throw err
    }
    const text = await resp.text()
    let data: any = null
    try {
      data = text ? JSON.parse(text) : null
    } catch {
      data = text
    }
    if (!resp.ok) {
      const detail =
        data?.detail ||
        (typeof data === 'string' ? data : '') ||
        `HTTP ${resp.status}`
      throw Object.assign(new Error(detail), { status: resp.status })
    }
    return data as T
  })()
  if (dedupeKey) {
    inflightGets.set(dedupeKey, task)
    task.finally(() => {
      if (inflightGets.get(dedupeKey) === task) inflightGets.delete(dedupeKey)
    }).catch(() => {})
  }
  return task
}

export { API, APP }
