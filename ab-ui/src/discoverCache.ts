import { api } from './api'
import type { DiscoverResponse } from './types'

const KEY = 'anime115:discover:v5'
const TTL = 10 * 60 * 1000

export function peekDiscover(): DiscoverResponse | null {
  try {
    const raw = sessionStorage.getItem(KEY)
    if (!raw) return null
    const obj = JSON.parse(raw)
    if (obj && obj.t && Date.now() - obj.t < TTL && obj.data) return obj.data as DiscoverResponse
  } catch {
    /* ignore */
  }
  return null
}

export async function fetchDiscover(force = false): Promise<DiscoverResponse> {
  if (!force) {
    const cached = peekDiscover()
    if (cached) return cached
  }
  const data = await api.discover()
  try {
    sessionStorage.setItem(KEY, JSON.stringify({ t: Date.now(), data }))
  } catch {
    /* ignore */
  }
  return data
}