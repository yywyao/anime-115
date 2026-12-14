import { api } from './api.js'

export const resourceIdentity = work => String(work?.canonical_id || work?.id || work?.mikan_id || work?.bangumiId || '')
export const hasMikanSource = work => /^\d+$/.test(String(work?.mikan_id || work?.mikanBangumiId || ''))
export const defaultResourceSource = work => hasMikanSource(work) ? 'mikan' : 'garden'

export function lookup(path, { signal, timeout = 12000, ...options } = {}) {
    const controller = new AbortController()
    const cancel = () => controller.abort()
    if (signal?.aborted) cancel()
    signal?.addEventListener('abort', cancel, { once: true })
    const timer = globalThis.setTimeout(() => controller.abort(new DOMException('资源请求超时', 'TimeoutError')), timeout)
    return api(path, { ...options, signal: controller.signal }).finally(() => {
        globalThis.clearTimeout(timer)
        signal?.removeEventListener('abort', cancel)
    })
}
export function resourcePageParams({ ident, source, group = '', term = '', scope = {} }, page) {
    return new URLSearchParams({ work_id: ident, source, group, page: String(page), q: term, ...scope })
}
// Only an open, unfiltered episode drawer observes completion. Never force an upstream refresh.
export function episodePollInterval(query) {
    const { data, error } = query.state
    const page = data?.pages?.[0]
    if (error || data?.pages?.length !== 1 || page?.preview_scope !== 'episode'
        || !page.preview_pending || page.preview_complete || page.preview_outcome === 'paused') return false
    const seconds = Number(page.preview_retry_after)
    if (!Number.isFinite(seconds) || seconds > 86400) return false
    return Math.max(2, Math.ceil(seconds || 3)) * 1000
}

export function episodeNotice(page) {
    if (page?.preview_scope !== 'episode') return ''
    if (page.preview_outcome === 'unmapped') return '该作品尚未关联此来源'
    if (page.preview_outcome === 'paused') return '单集资源更新已暂停'
    if (page.preview_outcome === 'backoff') return page.items?.length ? '稍后重试，先显示已缓存资源' : '正在等待来源恢复，稍后重试'
    if (page.preview_outcome === 'fetch_failed') return page.items?.length ? '更新失败，已保留缓存资源' : '资源读取失败，请稍后重试'
    if (page.preview_complete) return ''
    if (page.preview_stale && page.items?.length) return '正在更新，先显示上次匹配的资源'
    return page.items?.length ? '已显示部分资源，正在补齐' : '正在核对本集资源'
}

export function resourceSearchOptions({ userId, ident, source, group = '', term = '', scope = {} }) {
    return {
        queryKey: ['resource-search', userId, ident, source, group, term, scope.episode, scope.season, scope.episode_id],
        staleTime: query => {
            const first = query.state.data?.pages?.[0]
            return first && !first.items?.length && Object.values(first.status || {}).some(Boolean) ? 8000 : 60000
        },
        refetchInterval: scope.episode && !group && !term ? episodePollInterval : false,
        retry: false,
        initialPageParam: 1,
        queryFn: ({ signal, pageParam }) => lookup('/resource-search?' + resourcePageParams({ ident, source, group, term, scope }, pageParam), { signal, timeout: pageParam === 1 ? 35000 : 12000 }),
        getNextPageParam: (last, pages) => last.more && pages.length < 999 ? pages.length + 1 : undefined,
    }
}
