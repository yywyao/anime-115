import { request, API, APP } from './http'
import type {
  BangumiItem,
  PluginStatus,
  RssItem,
} from '../types'

export const configApi = {
  // ---------------- 业务接口 ----------------
  status(): Promise<PluginStatus> {
    return request(`${APP}/status`)
  },

  saveCookie(cookie: string, rootPath?: string) {
    return request(`${APP}/cookie`, {
      method: 'POST',
      body: JSON.stringify({ cookie, root_path: rootPath || 'anime' }),
    })
  },

  clearCookie() {
    return request(`${APP}/cookie/clear`, { method: 'POST', body: '{}' })
  },

  tmdbStatus(): Promise<{ set: boolean; prefs?: { poster_lang: string; backdrop_lang: string } }> {
    return request(`${APP}/tmdb`)
  },

  tmdbPrefs(): Promise<{ ok: boolean; prefs: { poster_lang: string; backdrop_lang: string } }> {
    return request(`${APP}/tmdb/prefs`)
  },

  saveTmdbPrefs(poster_lang: string, backdrop_lang: string) {
    return request(`${APP}/tmdb/prefs`, {
      method: 'POST',
      body: JSON.stringify({ poster_lang, backdrop_lang }),
    })
  },

  saveTmdb(key: string) {
    return request(`${APP}/tmdb`, {
      method: 'POST',
      body: JSON.stringify({ key }),
    })
  },

  setPanel(name: 'alist' | 'openlist') {
    return request(`${APP}/panel`, { method: 'POST', body: JSON.stringify({ name }) })
  },

  setHint(enabled: boolean) {
    return request(`${APP}/hint`, {
      method: 'POST',
      body: JSON.stringify({ enabled }),
    })
  },

  reprovision() {
    return request(`${APP}/reprovision`, { method: 'POST', body: '{}' })
  },

  /** 解析 RSS 地址，返回补全后的番剧信息 */
  analyzeRss(rss: RssItem): Promise<
    BangumiItem & { ready?: boolean; pending?: boolean; cached?: boolean; message?: string }
  > {
    return request(`${APP}/rss/analysis`, { method: 'POST', body: JSON.stringify(rss) })
  },

  /** 导出不含密钥的业务配置备份 */
  exportBackup(): Promise<{ ok: boolean; version: number; data: Record<string, any> }> {
    return request(`${APP}/backup/export`)
  },

  /** 导入业务配置：apply=false 先预览，apply=true 才写入 */
  importBackup(data: Record<string, any>, apply = false): Promise<{
    ok: boolean; applied: boolean; preview: { keys: string[]; rules: number; subscriptions: number }
  }> {
    return request(`${APP}/backup/import`, {
      method: 'POST',
      body: JSON.stringify({ data, apply }),
    })
  },
}
