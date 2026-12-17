import type {
  BangumiAccount,
  BangumiAction,
  BangumiAutoMode,
  BangumiCollectionsResponse,
  BangumiItem,
  BangumiPublicStatus,
  BangumiSetResult,
  BgmItem,
  BgmMeta,
  CheckResult,
  CollectionItem,
  DiscoverResponse,
  GroupRankResponse,
  NotifyStatus,
  NotifyTestResult,
  PluginStatus,
  SetupStatus,
  ReleasesResponse,
  RssItem,
  Rule,
  RulesResponse,
  SuggestResponse,
  SubscriptionEpisodes,
  SubscriptionResponse,
  TasksResponse,
  TransferResponse,
  UpdateStatus,
  FeedbackReport,
  FeedbackConfig,
  FeedbackReportMeta,
  CoverPrefs,
  CoverSelection,
  CoverSearchItem,
} from './types'

const API = '/api/v1'
const APP = `${API}/anime115`

/** 封面走服务端代理：tmdb 在国内直连不通，由服务端抓取并本地缓存 */
export function posterSrc(url?: string | null, width = 780) {
  if (!url) return ''
  if (url.startsWith('/') || url.startsWith('data:')) return url
  return `${APP}/poster?url=${encodeURIComponent(url)}&w=${width}`
}

/** TMDB 图片路径 → 代理地址（svg 标题 LOGO 只有 original 原图） */
export function tmdbSrc(path?: string | null, width = 342) {
  if (!path) return ''
  if (/\.svg(\?|$)/i.test(path)) {
    return posterSrc(`https://image.tmdb.org/t/p/original${path}`, 1280)
  }
  return posterSrc(`https://image.tmdb.org/t/p/w${width}${path}`, width)
}

/** 统一取图：http(s) 直链（如 BGM 封面）走代理；以 / 开头视为 TMDB 路径 */
export function artSrc(p?: string | null, width = 342) {
  if (!p) return ''
  if (p.startsWith('http')) return posterSrc(p, width)
  if (p.startsWith('/')) return tmdbSrc(p, width)
  return posterSrc(p, width)
}

const inflightGets = new Map<string, Promise<any>>()

async function request<T = any>(path: string, init: RequestInit = {}): Promise<T> {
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
      throw new Error(detail)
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

export const api = {
  async login(username: string, password: string) {
    const body = new URLSearchParams({ username, password })
    return request(`${API}/auth/login`, {
      method: 'POST',
      body,
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    })
  },

  /** 退出登录：作废服务端会话并清 Cookie */
  async logout() {
    return request(`${API}/auth/logout`, { method: 'POST', body: '{}' })
  },

  /** 公开会话探测：未登录返回 authenticated=false（HTTP 200） */
  authSession(): Promise<{ authenticated: boolean; user: string }> {
    return request(`${API}/auth/session`)
  },

  /** 凭原密码修改登录密码；成功后吊销其他设备会话，当前设备保持登录 */
  async changePassword(oldPassword: string, newPassword: string): Promise<{ ok: boolean; sessions_revoked: number }> {
    return request(`${API}/auth/password`, {
      method: 'POST',
      body: JSON.stringify({ old_password: oldPassword, new_password: newPassword }),
    })
  },

  /** 解析 RSS 地址，返回补全后的番剧信息 */
  analyzeRss(rss: RssItem): Promise<
    BangumiItem & { ready?: boolean; pending?: boolean; cached?: boolean; message?: string }
  > {
    return request(`${APP}/rss/analysis`, { method: 'POST', body: JSON.stringify(rss) })
  },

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

  saveTmdb(key: string) {
    return request(`${APP}/tmdb`, {
      method: 'POST',
      body: JSON.stringify({ key }),
    })
  },

  searchBgm(q: string, signal?: AbortSignal): Promise<{ items: BgmItem[] }> {
    return request(`${APP}/search2?q=${encodeURIComponent(q)}`, { signal })
  },

  systemUpdate(): Promise<UpdateStatus> {
    return request(`${APP}/system/update`)
  },

  checkUpdate(): Promise<UpdateStatus> {
    return request(`${APP}/system/update/check`, { method: 'POST', body: '{}' })
  },

  saveUpdatePrefs(auto_update: boolean): Promise<UpdateStatus> {
    return request(`${APP}/system/update/prefs`, {
      method: 'POST',
      body: JSON.stringify({ auto_update }),
    })
  },

  applyUpdate(target_version?: string): Promise<UpdateStatus> {
    return request(`${APP}/system/update/apply`, {
      method: 'POST',
      body: JSON.stringify({ target_version: target_version || null }),
    })
  },

  rollbackUpdate(): Promise<UpdateStatus> {
    return request(`${APP}/system/update/rollback`, { method: 'POST', body: '{}' })
  },

  createFeedback(payload: {
    category: string
    title: string
    description: string
    steps?: string
    expected?: string
    contact?: string
    page_url?: string
    user_agent?: string
    browser_errors?: string[]
  }): Promise<FeedbackReport> {
    return request(`${APP}/feedback`, {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },

  submitFeedback(payload: {
    category: string
    title: string
    description: string
    steps?: string
    expected?: string
    contact?: string
    page_url?: string
    user_agent?: string
    browser_errors?: string[]
  }): Promise<FeedbackReport> {
    return request(`${APP}/feedback/submit`, {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },

  feedbackConfig(): Promise<FeedbackConfig> {
    return request(`${APP}/feedback/config`)
  },

  saveFeedbackConfig(token: string, clear = false): Promise<FeedbackConfig> {
    return request(`${APP}/feedback/config`, {
      method: 'POST',
      body: JSON.stringify({ token, clear }),
    })
  },

  feedbackReports(): Promise<{ items: FeedbackReportMeta[] }> {
    return request(`${APP}/feedback/reports`)
  },

  feedbackReport(id: string): Promise<{ id: string; markdown: string; report: any }> {
    return request(`${APP}/feedback/reports/${encodeURIComponent(id)}`)
  },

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

  transfer(payload: {
    rss_url?: string
    torrent_url?: string
    title: string
    season?: number | null
    limit?: number
    source_title?: string
  }): Promise<TransferResponse> {
    return request(`${APP}/transfer`, {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },

  reorganize(tid?: string, force = false) {
    const q = new URLSearchParams()
    if (tid) q.set('tid', tid)
    if (force) q.set('force', 'true')
    return request(`${APP}/reorganize?${q.toString()}`, { method: 'POST' })
  },

  dropTask(tid: string) {
    return request(`${APP}/queue/drop?tid=${encodeURIComponent(tid)}`, {
      method: 'POST',
    })
  },

  // ---------------- 订阅（订阅即转存 115） ----------------
  /** 订阅：登记订阅并立即把最新 N 集转存到 115 */
  subscribe115(payload: {
    rss_url: string
    title: string
    season?: number | null
    limit?: number
    poster?: string
    group?: string
    resolution?: string
    bgm?: number
  }): Promise<TransferResponse & { ended?: boolean; created?: boolean; subscription?: any }> {
    return request(`${APP}/subscribe`, {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },

  subscriptions(): Promise<SubscriptionResponse> {
    return request(`${APP}/subscriptions`)
  },

  /** 转存任务聚合（任务行 + 按番分组 + 计数） */
  tasks(): Promise<TasksResponse> {
    return request(`${APP}/tasks`)
  },

  /** 内部运行状态：请求指标、缓存、队列与资源占用 */
  observability(): Promise<any> {
    return request(`${APP}/observability`)
  },

  /** 失败任务重试：改名失败→重跑改名；失败/取消→用原链接重新提交这一集 */
  retryTask(tid: string): Promise<{ ok: boolean; action?: string; tid?: string; message?: string }> {
    return request(`${APP}/tasks/retry`, {
      method: 'POST',
      body: JSON.stringify({ tid }),
    })
  },

  toggleSubscription(id: string, enabled: boolean) {
    return request(`${APP}/subscriptions/toggle`, {
      method: 'POST',
      body: JSON.stringify({ id, enabled }),
    })
  },

  removeSubscription(id: string) {
    return request(`${APP}/subscriptions/remove`, {
      method: 'POST',
      body: JSON.stringify({ id }),
    })
  },

  /** 单个订阅已转存过的集号 */
  subscriptionEpisodes(id: string): Promise<SubscriptionEpisodes> {
    return request(`${APP}/subscriptions/${encodeURIComponent(id)}/episodes`)
  },

  /** 改订阅参数（集数上限 / 季度 / 启用状态） */
  updateSubscription(payload: {
    id: string
    limit?: number
    season?: number
    enabled?: boolean
  }) {
    return request(`${APP}/subscriptions/update`, {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },

  /** 给历史订阅补封面 */
  setSubscriptionPoster(id: string, poster: string) {
    return request(`${APP}/subscriptions/poster`, {
      method: 'POST',
      body: JSON.stringify({ id, poster }),
    })
  },

  /** 立刻检查一次（不传 id 则检查全部启用的订阅） */
  checkSubscriptions(id?: string): Promise<CheckResult> {
    return request(`${APP}/subscriptions/check`, {
      method: 'POST',
      body: JSON.stringify(id ? { id } : {}),
    })
  },

  // ---------------- 全局订阅规则 ----------------
  rules(): Promise<RulesResponse> {
    return request(`${APP}/rules`)
  },

  saveRule(rule: Partial<Rule>): Promise<{ ok: boolean; rule: Rule; items: Rule[] }> {
    return request(`${APP}/rules`, {
      method: 'POST',
      body: JSON.stringify(rule),
    })
  },

  deleteRule(id: string): Promise<{ ok: boolean; items: Rule[] }> {
    return request(`${APP}/rules/delete`, {
      method: 'POST',
      body: JSON.stringify({ id }),
    })
  },

  reorderRules(ids: string[]): Promise<{ ok: boolean; items: Rule[] }> {
    return request(`${APP}/rules/reorder`, {
      method: 'POST',
      body: JSON.stringify({ ids }),
    })
  },

  /** 按全局规则给某部番推荐字幕组 / 分辨率 */
  suggestSub(bgm: number): Promise<SuggestResponse> {
    return request(`${APP}/subscriptions/suggest`, {
      method: 'POST',
      body: JSON.stringify({ bgm }),
    })
  },

  /** 按当前 RSS 聚合的字幕组 / 分辨率 / 字幕统计（采集器聚合） */
  groupRank(limit = 120): Promise<GroupRankResponse> {
    return request(`${APP}/groups/rank?limit=${limit}`)
  },

  /** Telegram 通知状态（不含 token） */
  notifyStatus(): Promise<NotifyStatus> {
    return request(`${APP}/notify`)
  },

  /** 通知 dry-run：只返回预览，不实机发送 */
  notifyTest(): Promise<NotifyTestResult> {
    return request(`${APP}/notify/test`, { method: 'POST', body: '{}' })
  },

  /** 通知真实测试发送：向当前配置的 Telegram 发一条测试消息 */
  notifyTestSend(): Promise<NotifyTestResult> {
    return request(`${APP}/notify/test-send`, { method: 'POST', body: '{}' })
  },

  saveNotifyConfig(payload: { enabled: boolean; token?: string; chat_id?: string; clear?: boolean }): Promise<NotifyStatus> {
    return request(`${APP}/notify/config`, { method: 'POST', body: JSON.stringify(payload) })
  },

  /** 手动触发续季检查（不传 push 时默认真实执行） */
  checkSeasons(push = true): Promise<{ ok: boolean; created: any[]; pushed: number[] }> {
    return request(`${APP}/subscriptions/seasons/check`, {
      method: 'POST',
      body: JSON.stringify({ push }),
    })
  },

  /** 首次安装初始化（无账号时的公开接口）：查询是否需要初始化 */
  async setupPublicStatus(): Promise<SetupStatus> {
    try {
      const resp = await fetch('/api/v1/auth/setup/status', { credentials: 'same-origin' })
      if (!resp.ok) return { need_setup: false }
      return (await resp.json()) as SetupStatus
    } catch {
      return { need_setup: false }
    }
  },

  async setupPublicComplete(username: string, password: string): Promise<{ ok: boolean }> {
    const resp = await fetch('/api/v1/auth/setup/complete', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password }),
    })
    const text = await resp.text()
    let data: any = null
    try {
      data = text ? JSON.parse(text) : null
    } catch {
      data = text
    }
    if (!resp.ok) throw new Error(data?.detail || `HTTP ${resp.status}`)
    return data
  },

  // ---------------- Bangumi 集成 ----------------
  bangumiAccount(): Promise<BangumiAccount> {
    return request(`${APP}/bangumi/account`)
  },

  bangumiUnbind(): Promise<{ ok: boolean; account: BangumiAccount }> {
    return request(`${APP}/bangumi/unbind`, { method: 'POST', body: '{}' })
  },

  bangumiSaveSettings(payload: {
    auto_mode?: BangumiAutoMode
    auto_since?: string | null
    baseline_apply?: boolean
    actions?: Partial<Record<'wish' | 'doing' | 'done' | 'on_hold' | 'dropped', BangumiAction>>
  }): Promise<{ ok: boolean; account: BangumiAccount }> {
    return request(`${APP}/bangumi/settings`, { method: 'POST', body: JSON.stringify(payload) })
  },

  bangumiCollections(type?: number): Promise<BangumiCollectionsResponse> {
    return request(`${APP}/bangumi/collections${type ? `?type=${type}` : ''}`)
  },

  bangumiCollection(bgm: number): Promise<{ item: CollectionItem | null; bound: boolean }> {
    return request(`${APP}/bangumi/collections/${bgm}`)
  },

  bangumiSetCollection(payload: { bgm: number; type?: number; rate?: number }): Promise<BangumiSetResult> {
    return request(`${APP}/bangumi/collections`, { method: 'POST', body: JSON.stringify(payload) })
  },

  bangumiSync(): Promise<{
    ok: boolean
    pulled?: number
    changed?: number
    rate_changed?: number
    pushed_now?: number
    message?: string
    account?: BangumiAccount
  }> {
    return request(`${APP}/bangumi/sync`, { method: 'POST', body: '{}' })
  },

  /** 登录页用：Bangumi 登录是否可用（公开接口） */
  async bangumiPublicStatus(): Promise<BangumiPublicStatus> {
    try {
      const resp = await fetch('/api/v1/auth/bangumi/status', { credentials: 'same-origin' })
      if (!resp.ok) return { configured: false, bound: false, login_enabled: false }
      return (await resp.json()) as BangumiPublicStatus
    } catch {
      return { configured: false, bound: false, login_enabled: false }
    }
  },
}

