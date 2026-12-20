// anime115 接口类型（只声明页面用到的字段，其余宽松处理）

export interface BangumiItem {
  id?: number | null
  official_title?: string | null
  title_raw?: string | null
  year?: string | null
  season?: number
  season_raw?: string | null
  group_name?: string | null
  dpi?: string | null
  source?: string | null
  subtitle?: string | null
  eps_collect?: boolean
  episode_offset?: number
  filter?: string
  rss_link?: string
  poster_link?: string | null
  added?: boolean
  rule_name?: string | null
  save_path?: string | null
  air_weekday?: number | null
  preferred_group?: string | null
  preferred_resolution?: string | null
  downloader_id?: string | null
  [k: string]: unknown
}

export interface RssItem {
  id?: number
  name?: string | null
  url: string
  aggregate?: boolean
  parser?: string
  enabled?: boolean
  downloader_id?: string | null
}

export interface TransferResult {
  ok: boolean
  title?: string
  tid?: string
  message?: string
  job_id?: string
  state?: string
  duplicate?: boolean
}

export interface TransferResponse {
  ok: boolean
  series?: string
  folder?: string
  results: TransferResult[]
  message?: string
  partial?: boolean
  submitted?: number
  failed?: number
  uncertain?: number
  duplicates?: number
}

export interface SubscribeResponse {
  ok: boolean
  subscription?: Subscription & { removed?: boolean }
  saved?: boolean
  ended?: boolean
  created?: boolean
  transfer: TransferResponse
}

export interface RefillRequest {
  bgm: number
  season: number
  group?: string
  resolution?: string
  subtitle?: string
}

export interface RefillItem {
  id: string
  title: string
  episodes: number[]
  overlap: number[]
  restore: number[]
  selected: boolean
  size: number
  group: string
  resolution: string
}

export interface RefillPreview {
  ok: boolean
  token: string
  folder: string
  season: number
  total: number | null
  present: number[]
  pending: number[]
  missing: number[]
  unavailable: number[]
  unknown: string[]
  warnings: string[]
  items: RefillItem[]
}

export interface RefillJob {
  ok: boolean
  id: string
  kind: string
  state: 'queued' | 'running' | 'done' | 'failed' | 'canceled'
  result?: any
  error?: string
  code?: string
}

export interface BackgroundJob {
  id: string
  kind: string
  state: string
  error?: string
  error_kind?: string
  created_at: number
  updated_at: number
  finished_at?: number
  payload_brief?: Record<string, any>
  result_brief?: Record<string, any> | null
}

export interface JobsResponse {
  ok: boolean
  items: BackgroundJob[]
  total: number
  limit: number
  offset: number
}

export interface QueueEntry {
  key?: string
  title: string
  series?: string
  season?: number
  folder?: string
  created?: string
  url?: string
  panel?: string
  tid?: string
  state?: string
  message?: string
  renamed?: string
  [k: string]: unknown
}

export interface Subscription {
  id: string
  title: string
  series: string
  season?: number
  rss_url: string
  limit?: number
  poster?: string | null
  group?: string | null
  resolution?: string | null
  subtitle_tags?: string[]
  subtitle_effect?: string
  enabled: boolean
  created?: string
  last_check?: string
  last_scan?: number
  total?: number
  last_submit?: string
  last_episode?: number | null
  last_episode_title?: string | null
  last_episode_at?: string | null
  last_error?: string
  bgm?: number | null
  ended?: boolean
  ended_at?: string | null
  auto?: boolean
  from_bgm?: number | null
  followed_seasons?: number[]
  [k: string]: unknown
}

export interface TaskItem {
  job_id?: string
  retryable?: boolean
  key?: string
  title: string
  display_name: string
  name_after?: string
  series?: string
  season?: number
  episode?: number | null
  episode_end?: number | null
  group?: string
  resolution?: string
  size?: number
  at?: string
  created?: string
  done_at?: string
  state?: string
  state_text?: string
  message?: string
  panel?: string
  panel_label?: string
  paused_other?: boolean
  folder?: string
  tid?: string
  url?: string
  renamed?: string[] | string
  kind?: string
  progress?: number | null
  [k: string]: unknown
}

export interface TaskGroup {
  series: string
  latest_at: string
  latest_episode: number | null
  ok: number
  total: number
  panels: string[]
  groups: string[]
}

export interface TasksResponse {
  items: TaskItem[]
  groups: TaskGroup[]
  counts: { all: number; pending: number; done: number; failed: number; paused: number; uncertain?: number }
  panel: string
  panels: string[]
  total?: number
  limit?: number
  offset?: number
}

export interface SubscriptionResponse {
  ok?: boolean
  items: Subscription[]
  interval?: number
}

export interface SubscriptionEpisodes {
  ok: boolean
  id: string
  series: string
  season?: number
  episodes: number[]
  total: number
  enabled: boolean
  limit?: number
  last_check?: string
  last_submit?: string
  last_error?: string | null
}

export interface CheckResultItem {
  id: string
  series: string
  checked: boolean
  submitted: number
  failed?: number
  uncertain?: number
  duplicates?: number
  error?: string
}

export interface CheckResult {
  ok: boolean
  checked: number
  submitted: number
  failed?: number
  uncertain?: number
  duplicates?: number
  items: CheckResultItem[]
}

export interface ServiceInfo {
  ok: boolean
  url?: string
  detail?: string
  driver?: string
  active?: boolean
  label?: string
  storage?: { id?: number; status?: string; mount_path?: string; driver?: string } | null
}

export interface ProvisionStep {
  name: string
  ok: boolean
  message?: string
}

export interface PluginStatus {
  cookie: { set: boolean; uid?: string; name?: string; updated_at?: string }
  cookie_ok?: boolean | null
  cookie_error?: string
  cookie_checked_at?: string
  root: { path?: string; [k: string]: unknown }
  pending: QueueEntry[]
  history: QueueEntry[]
  provision: { running: boolean; ok: boolean; steps: ProvisionStep[]; [k: string]: unknown }
  panel: { name: string; label: string; other: string }
  services: Record<string, ServiceInfo>
  hint: boolean
  paused: QueueEntry[]
  paused_panel?: string
  [k: string]: unknown
}

export interface BgmItem {
  bgm: number
  eps?: number
  name: string
  name_cn?: string
  date?: string
  score?: number
  ratings?: Ratings | null
  poster?: string
  summary?: string
}

export interface BgmCharacter {
  id: number
  name: string
  relation?: string
  images?: { grid?: string; medium?: string; large?: string }
  actors?: { id: number; name: string; images?: { grid?: string; medium?: string } }[]
}

export interface BgmRelation {
  id: number
  name: string
  name_cn?: string
  relation?: string
  type?: number
  date?: string
  ready?: boolean
  images?: { grid?: string; medium?: string; large?: string; small?: string }
}

export interface Ratings {
  bgm?: number | null
  tmdb?: number | null
  mal?: number | null
  anilist?: number | null
}

export interface DiscoverItem {
  bgm: number
  name?: string
  name_cn?: string
  date?: string | null
  score?: number | null
  ratings?: Ratings | null
  eps?: number | null
  tags?: string[]
  genres?: string[]
  summary?: string
  poster?: string | null
  poster_tl?: string | null
  backdrop?: string | null
  backdrop_tl?: string | null
  air_weekday?: number | null
  relation?: string | null
  has_res?: boolean
  logo?: string | null
}

export interface CalendarDay {
  weekday: number
  items: DiscoverItem[]
}

export interface DiscoverResponse {
  generated_at: number
  weekday: number
  hero: DiscoverItem[]
  today: DiscoverItem[]
  season: DiscoverItem[]
  top: DiscoverItem[]
  related: DiscoverItem[]
  week: CalendarDay[]
  airing_total: number
  total: number
}

export interface BgmImage {
  lang: string
  path: string
  w: number
  h: number
  scope?: string
}

export interface MetaSub {
  id: string
  group?: string | null
  resolution?: string | null
  subtitle_tags?: string[]
  subtitle_effect?: string
  enabled: boolean
  limit?: number | null
  season?: number | null
  total?: number
  last_submit?: string | null
  last_check?: string | null
  last_error?: string | null
  ended?: boolean
  auto?: boolean
}

export interface BgmMeta {
  bgm: number
  name: string
  name_cn?: string
  air_weekday?: number | null
  ratings?: Ratings | null
  genres?: string[]
  subject: any
  characters: BgmCharacter[]
  persons: any[]
  relations: BgmRelation[]
  tmdb: { kind: string; id: number; season: number | null }[]
  mikan: number[]
  images: { poster?: BgmImage[]; backdrop?: BgmImage[]; logo?: BgmImage[] }
  subs?: MetaSub[]
  logo?: string | null
  poster_tl?: string | null
  preferred_poster?: string | null
  preferred_backdrop?: string | null
  backdrop_tl?: string | null
  poster_anilist?: string | null
  backdrop_anilist?: string | null
  poster_lang?: string
  backdrop_lang?: string
  summary?: string
  summary_zh?: string
  summary_source?: string
  has_res?: boolean
  region?: string
}

export interface Rule {
  id: string
  name: string
  enabled: boolean
  priority: number
  airing_only: boolean
  groups: string[]
  resolutions: string[]
  subtitles: string[]
  subtitle_tags?: string[]
  subtitle_effect?: string
  include?: string[]
  exclude: string[]
  limit_mode: 'new' | 'recent_n'
  recent_n: number
  auto_subscribe: boolean
}

export interface RulesResponse {
  items: Rule[]
}

export interface SuggestResponse {
  bgm: number
  rule: { id: string; name: string } | null
  group: string | null
  resolution: string | null
  limit_mode: 'new' | 'recent_n'
  recent_n: number
  auto_subscribe: boolean
  subtitles?: string[]
  subtitle_tags?: string[]
  subtitle_effect?: string
  include?: string[]
  exclude?: string[]
}

export interface BgmPerson {
  id: number
  name: string
  relation?: string
  images?: { grid?: string; medium?: string; large?: string; small?: string }
}

export interface ReleaseItem {
  mikan: number
  title: string
  torrent: string
  size: number
  pub: string
  group: string
  episode?: number | null
  episode_end?: number | null
  is_batch?: boolean
  resolution?: string
  subtitle?: string
  subtitle_tags?: string[]
  season?: number | null
  rss_url: string
}

export interface ReleasesResponse {
  items: ReleaseItem[]
  groups: string[]
  mikan: number[]
  title: string
  pending?: boolean
  cached?: boolean
}

export interface GroupRankItem {
  group: string
  series: number
  releases: number
  latest?: number
}

export interface GroupRankResponse {
  items: GroupRankItem[]
  total: number
  generated_at?: number | null
  resolutions?: { value: string; count: number }[]
  subtitles?: { value: string; count: number }[]
  total_releases?: number
}

export interface NotifyStatus {
  configured: boolean
  source?: 'kv' | null
  enabled: boolean
  events?: string[]
  event_titles?: Record<string, string>
  enabled_events?: string[]
  quiet_start?: string
  quiet_end?: string
}

export interface NotifyTestResult {
  ok: boolean
  dry_run?: boolean
  configured?: boolean
  source?: string | null
  sent?: boolean
  preview?: string
  note?: string
  error?: string
}

export interface FeedbackReport {
  ok: boolean
  repo: string
  report_id?: string
  saved?: boolean
  generated_at: string
  category?: string
  title: string
  issue_url: string
  issue_body: string
  full_markdown: string
  full_json: string
  truncated: boolean
  redacted: boolean
  submitted?: boolean
  reason?: string
  message?: string
  issue_url_created?: string
  issue_number?: number | null
}

export interface FeedbackConfig {
  repo: string
  configured: boolean
  source: string
  token_hint: string
  ok?: boolean
  verified?: boolean
  message?: string
}

export interface FeedbackReportMeta {
  id: string
  generated_at: string
  category: string
  title: string
  version: string
  submitted: boolean
  issue_url: string
}

export interface UpdateStatus {
  ok: boolean
  current: string
  latest: string | null
  has_update: boolean
  release_name: string
  release_notes: string
  release_url: string
  published_at: string
  checked_at: number
  stale?: boolean
  last_error?: string
  last_error_at?: number
  last_error_kind?: string
  next_retry_at?: number
  check_ttl?: number
  changed_files?: number
  skipped_files?: number
  auto_update: boolean
  helper_installed: boolean
  helper_updated_at: number
  state: string
  busy: boolean
  action: string
  message: string
  error: string
  request_id: string
  target_version: string
  previous_version: string
  started_at: number
  finished_at: number
  log_tail: string
  repo: string
}

export interface SetupStatus {
  need_setup: boolean
  user?: string
}

// ---------------- Bangumi 集成 ----------------
export type BangumiCollectionType = 1 | 2 | 3 | 4 | 5
export type BangumiAutoMode = 'sync_only' | 'auto_transfer' | 'scheduled'
export type BangumiAction = 'none' | 'scope' | 'subscribe' | 'pause' | 'stop' | 'drop'

export interface BangumiPublicStatus {
  configured: boolean
  bound: boolean
  login_enabled: boolean
  user?: { username: string; nickname?: string; avatar?: string } | null
}

export interface BangumiActionLog {
  at: string
  bgm: number
  title: string
  from: number | null
  to: number
  action: string
  ok: boolean
  message: string
  trigger?: string
}

export interface BangumiAccount {
  configured: boolean
  bound: boolean
  user: { user_id: number; username: string; nickname?: string; avatar?: string; bound_at?: string } | null
  token: { expires_at: string; needs_reauth: boolean; reauth_reason: string }
  settings: {
    auto_mode: BangumiAutoMode
    auto_since: string | null
    activated_at?: string | null
    baseline_apply: boolean
    actions: Record<'wish' | 'doing' | 'done' | 'on_hold' | 'dropped', BangumiAction>
  }
  sync: {
    last_pull_at: string | null
    last_push_at: string | null
    last_error: string
    outbox: number
    pulled_total?: number
  }
  actions_log: BangumiActionLog[]
  pending_follow?: number[]
  pending_follow_items?: { bgm: number; title: string; since: string; reason: string }[]
}

export interface CollectionItem {
  bgm: number
  type: number
  rate: number
  title: string
  name_cn?: string
  poster?: string
  updated_at?: string
  changed_at?: string
  sync_state?: 'synced' | 'pending' | 'local'
}

export interface CollectionStatusItem {
  type: number
  rate: number
}

export interface CollectionStatusMapResponse {
  bound: boolean
  items: Record<string, CollectionStatusItem>
}

export interface BangumiCollectionsResponse {
  items: CollectionItem[]
  counts: Record<string, number>
  bound?: boolean
}

export interface BangumiSetResult {
  ok: boolean
  item: CollectionItem
  pushed: boolean
  push_error?: string | null
  action?: { ok: boolean; action: string; message?: string; pending?: boolean } | null
}

export type CoverLang = 'none' | 'zh' | 'ja' | 'en'
export type CoverCat = 'poster' | 'backdrop'
export type CoverSelectMode = 'fixed' | 'top_random' | 'custom_random'

export interface CoverSelectionCell {
  mode: CoverSelectMode
  rank: number
  top: number
  picks: number[]
}

export type CoverSelection = Record<CoverCat, Record<CoverLang, CoverSelectionCell>>

export interface CoverPrefs {
  version?: number
  selection: CoverSelection
  ranks: Record<CoverCat, Record<CoverLang, number>>
  overrides: Record<string, Partial<Record<CoverCat, string>>>
  schemes: Record<
    string,
    {
      selection?: CoverSelection
      ranks?: Record<CoverCat, Record<CoverLang, number>>
      overrides?: Record<string, Partial<Record<CoverCat, string>>>
      updated_at?: number
    }
  >
  active_scheme: string
  collection_use_tmdb: boolean
}

export interface CoverSearchItem {
  bgm: number
  name: string
  name_cn: string
  year?: string
  date?: string
  score?: number | null
  poster?: string
  mapped: boolean
  tmdb?: { kind: string; id: number; season?: number | null }[]
}
