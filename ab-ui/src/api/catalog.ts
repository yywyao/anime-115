import { request, API, APP } from './http'
import type {
  BgmItem,
  BgmMeta,
  DiscoverResponse,
  ReleasesResponse,
} from '../types'

export const catalogApi = {
  discover(): Promise<DiscoverResponse> {
    return request(`${APP}/discover`)
  },

  bgmMeta(bgm: number): Promise<BgmMeta> {
    return request(`${APP}/meta/${bgm}`)
  },

  releases(bgm: number): Promise<ReleasesResponse> {
    return request(`${APP}/releases?bgm=${bgm}`)
  },

  pushScope(bgm: number) {
    return request(`${APP}/scope`, { method: 'POST', body: JSON.stringify({ bgm }) })
  },

  searchBgm(q: string, signal?: AbortSignal): Promise<{ items: BgmItem[] }> {
    return request(`${APP}/search2?q=${encodeURIComponent(q)}`, { signal })
  },
}
