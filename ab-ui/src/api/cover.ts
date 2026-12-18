import { request, API, APP } from './http'
import type {
  CoverPrefs,
  CoverSearchItem,
  CoverSelection,
} from '../types'

export const coverApi = {

  posterCacheStatus(): Promise<any> {
    return request(`${APP}/cache/poster/status`)
  },

  setPosterCacheLimit(limit_mb: number): Promise<any> {
    return request(`${APP}/cache/poster/limit`, { method: 'PUT', body: JSON.stringify({ limit_mb }) })
  },

  cleanupPosterCache(mode: 'lru' | 'all' = 'lru'): Promise<any> {
    return request(`${APP}/cache/poster/cleanup`, { method: 'POST', body: JSON.stringify({ mode }) })
  },

  coverPrefs(): Promise<{ ok: boolean; prefs: CoverPrefs }> {
    return request(`${APP}/covers/prefs`)
  },

  saveCoverRanks(ranks: any): Promise<{ ok: boolean; prefs: CoverPrefs }> {
    return request(`${APP}/covers/ranks`, { method: 'POST', body: JSON.stringify({ ranks }) })
  },

  saveCoverSelection(selection: CoverSelection): Promise<{ ok: boolean; prefs: CoverPrefs }> {
    return request(`${APP}/covers/selection`, { method: 'POST', body: JSON.stringify({ selection }) })
  },

  setCollectionCoverSource(use_tmdb: boolean): Promise<{ ok: boolean; collection_use_tmdb: boolean; prefs: CoverPrefs }> {
    return request(`${APP}/covers/collection-source`, { method: 'POST', body: JSON.stringify({ use_tmdb }) })
  },

  coverSearch(q: string, signal?: AbortSignal): Promise<{ ok: boolean; items: CoverSearchItem[] }> {
    return request(`${APP}/covers/search?q=${encodeURIComponent(q)}`, { signal })
  },

  coverCandidates(bgm: number): Promise<any> {
    return request(`${APP}/covers/candidates/${bgm}`)
  },

  setCoverOverride(bgm: number, patch: { poster?: string; backdrop?: string }): Promise<any> {
    return request(`${APP}/covers/override`, { method: 'POST', body: JSON.stringify({ bgm, ...patch }) })
  },

  saveCoverScheme(name: string): Promise<any> {
    return request(`${APP}/covers/schemes/save`, { method: 'POST', body: JSON.stringify({ name }) })
  },

  applyCoverScheme(name: string): Promise<any> {
    return request(`${APP}/covers/schemes/apply`, { method: 'POST', body: JSON.stringify({ name }) })
  },

  deleteCoverScheme(name: string): Promise<any> {
    return request(`${APP}/covers/schemes/delete`, { method: 'POST', body: JSON.stringify({ name }) })
  },

  resetCoverPrefs(): Promise<any> {
    return request(`${APP}/covers/reset`, { method: 'POST', body: '{}' })
  },
}
