import test from 'node:test'
import assert from 'node:assert/strict'
import { QueryClient, QueryObserver } from '@tanstack/react-query'
import { localAccountQueryFn } from '../local-account.js'

test('a disabled session observer keeps the shared authentication query fetchable', async () => {
    const originalFetch = globalThis.fetch
    const requests = []
    globalThis.fetch = async (url) => {
        requests.push(url)
        return { ok: true, json: async () => ({ authenticated: true, user: { id: 7 } }) }
    }
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    try {
        client.setQueryData(['local-account'], { authenticated: true, user: { id: 7 } })
        const observer = new QueryObserver(client, {
            queryKey: ['local-account'], enabled: false, queryFn: localAccountQueryFn,
        })
        const unsubscribe = observer.subscribe(() => {})
        const result = await client.getQueryCache().find({ queryKey: ['local-account'] }).fetch()
        assert.equal(result.user.id, 7)
        assert.deepEqual(requests, ['/api/auth/me'])
        unsubscribe()
    } finally {
        client.clear()
        globalThis.fetch = originalFetch
    }
})
