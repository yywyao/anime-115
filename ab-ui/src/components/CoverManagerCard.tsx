import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, artSrc } from '../api'
import { useToast } from '../App'
import type {
  CoverCat,
  CoverLang,
  CoverPrefs,
  CoverSearchItem,
  CoverSelectMode,
  CoverSelection,
  CoverSelectionCell,
} from '../types'
import Modal from './Modal'
import Icon from './Icon'
import HelpTip from './HelpTip'
import { invalidateCoverCaches } from '../coverCache'

const LANGS: { key: CoverLang; label: string }[] = [
  { key: 'none', label: '无语言' },
  { key: 'zh', label: '中文' },
  { key: 'ja', label: '日本語' },
  { key: 'en', label: 'English' },
]
const LANGS_KEYS: Record<CoverLang, string> = { none: '', zh: 'zh', ja: 'ja', en: 'en' }
const LANG_LABELS: Record<CoverLang, string> = { none: '无语言', zh: '中文', ja: '日本語', en: 'English' }

function normalizeLang(value: string | undefined): CoverLang {
  return value === 'zh' || value === 'ja' || value === 'en' ? value : 'none'
}
const CATS: { key: CoverCat; label: string }[] = [
  { key: 'poster', label: '竖封面' },
  { key: 'backdrop', label: '横图' },
]
const MODE_LABELS: Record<CoverSelectMode, string> = {
  fixed: '固定第 N 张',
  top_random: '前 N 张随机',
  custom_random: '自选多张随机',
}

function cloneSelection(sel: CoverSelection): CoverSelection {
  return JSON.parse(JSON.stringify(sel)) as CoverSelection
}

function pathOf(x: any): string {
  if (typeof x === 'string') return x
  return typeof x?.path === 'string' ? x.path : ''
}

function thumbsFor(cand: any, cat: CoverCat, lang: CoverLang): { path: string; vote?: number; votes?: number; w?: number; h?: number }[] {
  const arr = cand?.candidates?.[cat]?.[LANGS_KEYS[lang]]
  if (!Array.isArray(arr)) return []
  return arr
    .slice(0, 10)
    .map((x: any) => ({
      path: pathOf(x),
      vote: typeof x?.vote === 'number' ? x.vote : undefined,
      votes: typeof x?.votes === 'number' ? x.votes : undefined,
      w: typeof x?.w === 'number' ? x.w : undefined,
      h: typeof x?.h === 'number' ? x.h : undefined,
    }))
    .filter((x) => x.path)
}

export default function CoverManagerCard({
  posterLang = 'none',
  backdropLang = 'none',
}: {
  posterLang?: string
  backdropLang?: string
}) {
  const toast = useToast()
  const [prefs, setPrefs] = useState<CoverPrefs | null>(null)
  const [selection, setSelection] = useState<CoverSelection | null>(null)
  const [busy, setBusy] = useState(false)
  const [schemeName, setSchemeName] = useState('')
  const [cat, setCat] = useState<CoverCat>('poster')
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<CoverSearchItem[]>([])
  const [searching, setSearching] = useState(false)
  const [searched, setSearched] = useState(false)
  const [searchErr, setSearchErr] = useState('')
  const [cand, setCand] = useState<any>(null)
  const [loadingCand, setLoadingCand] = useState(false)
  const [preview, setPreview] = useState<{ src: string; title: string; sub?: string } | null>(null)
  const searchSeq = useRef(0)
  const searchAbort = useRef<AbortController | null>(null)
  const suppressSearch = useRef(false)

  const applyPrefs = useCallback((next: CoverPrefs) => {
    setPrefs(next)
    setSelection(cloneSelection(next.selection))
  }, [])

  const loadPrefs = useCallback(() => {
    api
      .coverPrefs()
      .then((r) => {
        if (r?.prefs) applyPrefs(r.prefs)
      })
      .catch(() => {})
  }, [applyPrefs])

  useEffect(loadPrefs, [loadPrefs])

  useEffect(() => {
    return () => {
      searchAbort.current?.abort()
    }
  }, [])

  // 标题搜索（防抖 + 取消旧请求）
  useEffect(() => {
    const q = query.trim()
    searchAbort.current?.abort()
    const seq = ++searchSeq.current
    if (suppressSearch.current) {
      suppressSearch.current = false
      setResults([])
      setSearchErr('')
      setSearching(false)
      setSearched(false)
      return
    }
    if (!q) {
      setResults([])
      setSearchErr('')
      setSearching(false)
      setSearched(false)
      return
    }
    setSearching(true)
    setSearchErr('')
    setResults([])
    const ctrl = new AbortController()
    searchAbort.current = ctrl
    const timer = window.setTimeout(async () => {
      try {
        const r = await api.coverSearch(q, ctrl.signal)
        if (seq !== searchSeq.current) return
        setResults(r.items || [])
      } catch (e: any) {
        if (seq !== searchSeq.current || e?.name === 'AbortError') return
        setSearchErr(e?.message || '搜索作品失败')
      } finally {
        if (seq === searchSeq.current) {
          setSearching(false)
          setSearched(true)
        }
      }
    }, 250)
    return () => {
      window.clearTimeout(timer)
      ctrl.abort()
    }
  }, [query])

  async function run(fn: () => Promise<any>, okMsg: string) {
    if (busy) return
    setBusy(true)
    try {
      const r = await fn()
      if (r?.prefs) applyPrefs(r.prefs)
      invalidateCoverCaches()
      toast.push(okMsg, 'ok')
      return r
    } catch (e: any) {
      toast.push(e?.message || '操作失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  async function loadCandidates(bgm: number) {
    setLoadingCand(true)
    try {
      const r = await api.coverCandidates(bgm)
      setCand(r)
    } catch (e: any) {
      setCand(null)
      toast.push(e?.message || '读取候选失败', 'err')
    } finally {
      setLoadingCand(false)
    }
  }

  function pickWork(item: CoverSearchItem) {
    suppressSearch.current = true
    setQuery(item.name_cn || item.name)
    setResults([])
    setSearched(false)
    setSearchErr('')
    loadCandidates(item.bgm)
  }

  async function chooseOverride(which: CoverCat, path: string) {
    if (!cand) return
    const next = cand.override?.[which] === path ? '' : path
    const r = await run(
      () => api.setCoverOverride(cand.bgm, { [which]: next }),
      next ? `已替换该作品${which === 'poster' ? '竖封面' : '横图'}` : '已清除该作品覆盖',
    )
    if (r) setCand((cur: any) => (cur ? { ...cur, override: r.override || {}, prefs: r.prefs } : cur))
  }

  async function toggleQuickRandom(cat: CoverCat, lang: CoverLang, top: number) {
    if (!selection || busy) return
    const cur = selection[cat][lang]
    if (!cur) return
    const enabled = cur.mode === 'top_random'
    const nextCell: CoverSelectionCell = enabled
      ? { ...cur, mode: 'fixed' }
      : { ...cur, mode: 'top_random', top }
    const nextSelection: CoverSelection = {
      ...selection,
      [cat]: { ...selection[cat], [lang]: nextCell },
    }
    const label = cat === 'poster' ? '竖封面随机' : '横图随机'
    await run(
      () => api.saveCoverSelection(nextSelection),
      enabled ? `${label}已关闭` : `${label}已开启`,
    )
  }

  async function toggleCollectionTmdb() {
    if (!prefs) return
    const next = !prefs.collection_use_tmdb
    await run(
      () => api.setCollectionCoverSource(next),
      next ? '收藏页已启用 TMDB 封面（缺失时回退 BGM）' : '收藏页已恢复使用 BGM 封面',
    )
  }

  async function saveSelection() {
    if (!selection) return
    await run(() => api.saveCoverSelection(selection), '封面随机策略已应用到全部作品')
  }

  function updateCell(lang: CoverLang, patch: Partial<CoverSelectionCell>) {
    if (!selection) return
    setSelection({
      ...selection,
      [cat]: {
        ...selection[cat],
        [lang]: { ...selection[cat][lang], ...patch },
      },
    })
  }

  function setMode(lang: CoverLang, mode: CoverSelectMode) {
    if (!selection) return
    const cur = selection[cat][lang]
    const patch: Partial<CoverSelectionCell> = { mode }
    if (mode === 'custom_random' && !cur.picks.length) patch.picks = [1]
    updateCell(lang, patch)
  }

  function togglePick(lang: CoverLang, n: number) {
    if (!selection) return
    const cur = selection[cat][lang]
    const has = cur.picks.includes(n)
    const next = has ? cur.picks.filter((x) => x !== n) : [...cur.picks, n].sort((a, b) => a - b)
    if (!next.length) {
      toast.push('自选随机至少保留 1 张候选图', 'err')
      return
    }
    updateCell(lang, { picks: next })
  }

  const dirty = useMemo(() => {
    if (!selection || !prefs) return false
    return JSON.stringify(selection) !== JSON.stringify(prefs.selection)
  }, [selection, prefs])

  if (!prefs || !selection) {
    return (
      <section className="card">
        <h2 className="section-title mb-2">封面管理与方案</h2>
        <div className="text-[12px] text-fg-3">正在读取封面配置…</div>
      </section>
    )
  }

  const schemes = Object.keys(prefs.schemes || {})

  return (
    <section className="card">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1">
          <h2 className="section-title">封面管理与方案</h2>
          <HelpTip topic="coverManager" />
        </div>
        <span className="text-[11px] text-fg-4">{prefs.active_scheme ? `当前方案：${prefs.active_scheme}` : '默认配置'}</span>
      </div>
      <p className="mb-4 text-[11.5px] leading-5 text-fg-3">
        采集器为中文、日文、英文、无语言分别保留票数/尺寸排名前 10 的候选图。可固定某一张、在前 N 张中随机，或自选多张随机；
        随机按作品稳定分配，同一作品各页面保持一致。按同类型（竖封面/横图）+ 同语言分组，不按尺寸分桶。
        只有当前语言没有候选时才回退：无字为空时按 TMDB 日文、中文 → AniList → BGM；当前语言有图但不足时只在当前语言内选择，不切换。
      </p>

      {/* 随机封面快捷开关：使用当前 TMDB 语言 */}
      {(() => {
        const pLang = normalizeLang(posterLang)
        const bLang = normalizeLang(backdropLang)
        const posterRandom = selection.poster?.[pLang]?.mode === 'top_random'
        const backdropRandom = selection.backdrop?.[bLang]?.mode === 'top_random'
        return (
          <div className="mb-3 rounded-xl bg-surface-0/50 p-3">
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
              <div className="text-[12.5px] font-medium text-fg-1">随机封面</div>
              <span className="text-[11px] text-fg-4">按当前语言立即生效</span>
            </div>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <div className="flex items-center justify-between gap-3 rounded-lg bg-surface-1 p-2.5">
                <div className="min-w-0">
                  <div className="text-[12px] font-medium text-fg-2">竖封面随机</div>
                  <div className="mt-0.5 text-[11px] text-fg-4">
                    当前语言：{LANG_LABELS[pLang]} · 前 3 张随机
                  </div>
                </div>
                <button
                  type="button"
                  role="switch"
                  aria-checked={posterRandom}
                  aria-label="竖封面随机"
                  disabled={busy}
                  onClick={() => toggleQuickRandom('poster', pLang, 3)}
                  className={`relative inline-flex h-8 w-12 shrink-0 items-center rounded-full transition-colors disabled:opacity-50 ${
                    posterRandom ? 'bg-brand-500' : 'bg-surface-4'
                  }`}
                >
                  <span
                    className={`absolute left-0 top-1 h-6 w-6 rounded-full bg-white shadow transition-transform ${
                      posterRandom ? 'translate-x-[20px]' : 'translate-x-1'
                    }`}
                  />
                </button>
              </div>
              <div className="flex items-center justify-between gap-3 rounded-lg bg-surface-1 p-2.5">
                <div className="min-w-0">
                  <div className="text-[12px] font-medium text-fg-2">横图随机</div>
                  <div className="mt-0.5 text-[11px] text-fg-4">
                    当前语言：{LANG_LABELS[bLang]} · 前 10 张随机
                  </div>
                </div>
                <button
                  type="button"
                  role="switch"
                  aria-checked={backdropRandom}
                  aria-label="横图随机"
                  disabled={busy}
                  onClick={() => toggleQuickRandom('backdrop', bLang, 10)}
                  className={`relative inline-flex h-8 w-12 shrink-0 items-center rounded-full transition-colors disabled:opacity-50 ${
                    backdropRandom ? 'bg-brand-500' : 'bg-surface-4'
                  }`}
                >
                  <span
                    className={`absolute left-0 top-1 h-6 w-6 rounded-full bg-white shadow transition-transform ${
                      backdropRandom ? 'translate-x-[20px]' : 'translate-x-1'
                    }`}
                  />
                </button>
              </div>
            </div>
            <p className="mt-2 text-[11px] leading-5 text-fg-3">
              竖封面取当前语言前 3 张随机，横图取当前语言前 10 张随机；随机按作品稳定分配，只有 1 张候选图的作品不会变化。
            </p>
          </div>
        )
      })()}

      {/* 收藏页封面来源 */}
      <div className="mb-3 rounded-xl bg-surface-0/50 p-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0">
            <div className="text-[12.5px] font-medium text-fg-1">收藏页使用 TMDB 封面</div>
            <div className="mt-1 text-[11.5px] leading-5 text-fg-3">
              默认关闭：收藏卡片使用 Bangumi 缓存封面。开启后按当前 TMDB 语言与随机策略显示，缺失时回退 AniList / BGM。
            </div>
          </div>
          <button
            type="button"
            role="switch"
            aria-checked={prefs.collection_use_tmdb}
            aria-label="收藏页使用 TMDB 封面"
            disabled={busy}
            onClick={toggleCollectionTmdb}
            className={`relative inline-flex h-8 w-12 shrink-0 items-center rounded-full transition-colors disabled:opacity-50 ${
              prefs.collection_use_tmdb ? 'bg-white' : 'bg-surface-4'
            }`}
          >
            <span
              className={`absolute left-0 top-1 h-6 w-6 rounded-full transition-transform ${
                prefs.collection_use_tmdb ? 'translate-x-[20px] bg-black' : 'translate-x-1 bg-white/80'
              }`}
            />
          </button>
        </div>
      </div>

      {/* 全局默认候选策略 */}
      <div className="rounded-xl bg-surface-0/50 p-3">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="text-[12.5px] font-medium text-fg-1">全局默认候选策略（应用全部作品）</div>
          <div className="flex gap-1">
            {CATS.map((c) => (
              <button
                key={c.key}
                type="button"
                onClick={() => setCat(c.key)}
                className={cat === c.key ? 'filter-chip-on' : 'filter-chip bg-surface-2'}
              >
                {c.label}
              </button>
            ))}
          </div>
        </div>

        <p className="mb-3 text-[11px] leading-5 text-fg-4">
          只需简单随机可直接使用上方「随机封面」开关；下方可按语言精细设置固定排名、随机或自选多张。
        </p>
        <div className="space-y-2.5">
          {LANGS.map((l) => {
            const cell = selection[cat][l.key]
            const list = thumbsFor(cand, cat, l.key)
            return (
              <div key={l.key} className="rounded-lg bg-surface-1 p-2.5">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="w-14 shrink-0 text-[12px] font-medium text-fg-2">{l.label}</span>
                  <select
                    className="input h-9 min-h-0 w-auto !py-1 text-[12px]"
                    aria-label={`${CATS.find((c) => c.key === cat)?.label}${l.label}选择模式`}
                    value={cell.mode}
                    onChange={(e) => setMode(l.key, e.target.value as CoverSelectMode)}
                  >
                    {(Object.keys(MODE_LABELS) as CoverSelectMode[]).map((m) => (
                      <option key={m} value={m}>
                        {MODE_LABELS[m]}
                      </option>
                    ))}
                  </select>
                  {cell.mode === 'fixed' && (
                    <label className="flex items-center gap-1.5 text-[12px] text-fg-3">
                      第
                      <select
                        className="input h-9 min-h-0 w-auto !py-1 text-[12px]"
                        aria-label={`${l.label}固定候选排名`}
                        value={cell.rank}
                        onChange={(e) => updateCell(l.key, { rank: Number(e.target.value) })}
                      >
                        {Array.from({ length: 10 }, (_, i) => i + 1).map((n) => (
                          <option key={n} value={n}>
                            {n}
                          </option>
                        ))}
                      </select>
                      张
                    </label>
                  )}
                  {cell.mode === 'top_random' && (
                    <label className="flex items-center gap-1.5 text-[12px] text-fg-3">
                      前
                      <select
                        className="input h-9 min-h-0 w-auto !py-1 text-[12px]"
                        aria-label={`${l.label}随机范围`}
                        value={cell.top}
                        onChange={(e) => updateCell(l.key, { top: Number(e.target.value) })}
                      >
                        {Array.from({ length: 10 }, (_, i) => i + 1).map((n) => (
                          <option key={n} value={n}>
                            {n}
                          </option>
                        ))}
                      </select>
                      张随机
                    </label>
                  )}
                  {cell.mode === 'custom_random' && (
                    <div className="flex flex-wrap items-center gap-1" role="group" aria-label={`${l.label}自选候选排名`}>
                      {Array.from({ length: 10 }, (_, i) => i + 1).map((n) => {
                        const on = cell.picks.includes(n)
                        return (
                          <button
                            key={n}
                            type="button"
                            aria-pressed={on}
                            onClick={() => togglePick(l.key, n)}
                            className={`grid h-9 min-w-9 place-items-center rounded-lg px-1 text-[12px] transition-colors ${
                              on ? 'bg-white font-medium text-black' : 'bg-surface-3 text-fg-3 hover:bg-surface-4 hover:text-fg-1'
                            }`}
                          >
                            {n}
                          </button>
                        )
                      })}
                    </div>
                  )}
                </div>

                {/* 实际候选缩略图预览（已载入作品时显示） */}
                <div className="mt-2 flex flex-wrap items-center gap-1.5">
                  {list.length ? (
                    list.map((x, i) => {
                      const n = i + 1
                      const picked =
                        cell.mode === 'fixed'
                          ? cell.rank === n
                          : cell.mode === 'top_random'
                            ? n <= cell.top
                            : cell.picks.includes(n)
                      return (
                        <button
                          key={x.path}
                          type="button"
                          title={`第 ${n} 张${x.votes ? ` · ${x.votes} 票` : ''}`}
                          aria-label={`预览${l.label}${CATS.find((c) => c.key === cat)?.label}第 ${n} 张`}
                          onClick={() =>
                            setPreview({
                              src: artSrc(x.path, cat === 'poster' ? 500 : 780),
                              title: `第 ${n} 张 · ${l.label}${cat === 'poster' ? '竖封面' : '横图'}`,
                              sub: [x.w && x.h ? `${x.w}×${x.h}` : '', x.votes ? `${x.votes} 票` : ''].filter(Boolean).join(' · '),
                            })
                          }
                          className={`overflow-hidden rounded-md ring-2 transition ${
                            picked ? 'ring-brand-400' : 'opacity-45 ring-white/10 hover:opacity-90'
                          } ${cat === 'poster' ? 'h-[51px] w-[34px]' : 'h-[36px] w-[64px]'}`}
                        >
                          <img src={artSrc(x.path, cat === 'poster' ? 92 : 150)} alt="" className="h-full w-full object-cover" loading="lazy" />
                        </button>
                      )
                    })
                  ) : (
                    <span className="text-[11px] text-fg-4">载入下方作品后可预览实际缩略图（1–10 张）</span>
                  )}
                </div>
              </div>
            )
          })}
        </div>

        <div className="mt-3 flex flex-wrap items-center gap-2">
          <button className="btn-primary btn-sm" disabled={busy || !dirty} onClick={saveSelection}>
            {busy ? '保存中…' : dirty ? '应用全部作品' : '配置已应用'}
          </button>
          {dirty && (
            <button className="btn-ghost btn-sm" disabled={busy} onClick={() => setSelection(cloneSelection(prefs.selection))}>
              撤销修改
            </button>
          )}
          <button
            className="btn-ghost btn-sm"
            disabled={busy}
            onClick={() => run(() => api.resetCoverPrefs(), '已恢复默认封面配置')}
          >
            恢复默认
          </button>
        </div>
      </div>

      {/* 单作品替换 */}
      <div className="mt-3 rounded-xl bg-surface-0/50 p-3">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <div className="text-[12.5px] font-medium text-fg-1">单作品替换</div>
          <span className="text-[11px] text-fg-4">按作品名称搜索，显示 TMDB 映射与海报</span>
        </div>
        <div className="relative">
          <div className="relative">
            <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-fg-4">
              <Icon name="search" size={15} />
            </span>
            <input
              className="input h-10 !py-2 pl-9 text-[12.5px]"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索作品名称或 TMDB 名称，例如：葬送的芙莉莲"
              aria-label="按作品名称搜索封面候选"
              autoComplete="off"
            />
            {query && (
              <button
                type="button"
                aria-label="清空搜索"
                className="absolute right-1.5 top-1/2 grid h-8 w-8 -translate-y-1/2 place-items-center rounded-lg text-fg-4 hover:bg-surface-3 hover:text-fg-1"
                onClick={() => {
                  setQuery('')
                  setResults([])
                }}
              >
                <Icon name="close" size={14} />
              </button>
            )}
          </div>
          {(searching || searched || results.length > 0 || searchErr) && query.trim() && (
            <div className="mt-1.5 max-h-72 overflow-y-auto rounded-xl bg-surface-1 p-1.5 ring-1 ring-white/[0.06]">
              {searching && <div className="px-2 py-2 text-[12px] text-fg-3">搜索中…</div>}
              {!searching && searchErr && <div className="px-2 py-2 text-[12px] text-red-300">{searchErr}</div>}
              {!searching && !searchErr && searched && results.length === 0 && (
                <div className="px-2 py-2 text-[12px] text-fg-3">本地元数据中未找到匹配作品</div>
              )}
              {!searching &&
                results.map((r) => (
                  <button
                    key={r.bgm}
                    type="button"
                    onClick={() => pickWork(r)}
                    className="flex w-full items-center gap-2.5 rounded-lg px-2 py-2 text-left transition-colors hover:bg-surface-2"
                  >
                    <div className="h-[52px] w-[35px] shrink-0 overflow-hidden rounded-md bg-surface-3">
                      {r.poster ? (
                        <img src={artSrc(r.poster, 92)} alt="" className="h-full w-full object-cover" loading="lazy" />
                      ) : (
                        <div className="grid h-full w-full place-items-center text-[11px] text-fg-4">
                          {(r.name_cn || r.name).slice(0, 1)}
                        </div>
                      )}
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-[12.5px] font-medium text-fg-1">{r.name_cn || r.name}</div>
                      <div className="truncate text-[11px] text-fg-3">
                        {[r.name_cn && r.name !== r.name_cn ? r.name : '', r.year, r.score ? `${r.score} 分` : '']
                          .filter(Boolean)
                          .join(' · ')}
                      </div>
                    </div>
                    {r.mapped && (
                      <span className="shrink-0 rounded-md bg-brand-500/20 px-1.5 py-0.5 text-[10px] text-brand-200">TMDB</span>
                    )}
                  </button>
                ))}
            </div>
          )}
        </div>

        {loadingCand && <div className="mt-3 text-[12px] text-fg-3">正在读取该作品封面候选…</div>}

        {!loadingCand && cand && (
          <div className="mt-3">
            <div className="mb-2 flex flex-wrap items-center gap-2 text-[12px] text-fg-2">
              <span className="font-medium text-fg-1">{cand.name}</span>
              {(cand.override?.poster || cand.override?.backdrop) && (
                <button
                  className="row-action"
                  disabled={busy}
                  onClick={() =>
                    run(
                      () => api.setCoverOverride(cand.bgm, { poster: '', backdrop: '' }),
                      '已清除该作品覆盖',
                    ).then((r) => r && setCand((cur: any) => (cur ? { ...cur, override: {}, prefs: r.prefs } : cur)))
                  }
                >
                  清除该作品覆盖
                </button>
              )}
            </div>
            {CATS.map((c) => (
              <div key={c.key} className="mb-3">
                <div className="mb-1.5 text-[11.5px] font-medium text-fg-3">{c.label}候选（点击替换，点击放大镜预览）</div>
                <div className="space-y-2.5">
                  {LANGS.map((l) => {
                    const arr = thumbsFor(cand, c.key, l.key)
                    if (!arr.length) return null
                    return (
                      <div key={l.key}>
                        <div className="mb-1 flex items-center gap-1.5 text-[11px] text-fg-4">
                          <span>{l.label}</span>
                          <span>· {arr.length} 张</span>
                        </div>
                        <div className={`grid gap-2 ${c.key === 'poster' ? 'grid-cols-5 sm:grid-cols-10' : 'grid-cols-3 sm:grid-cols-5'}`}>
                          {arr.map((x, i) => {
                            const active = cand.override?.[c.key] === x.path
                            const src = artSrc(x.path, c.key === 'poster' ? 185 : 300)
                            return (
                              <div key={x.path} className="relative min-w-0">
                                <button
                                  type="button"
                                  disabled={busy}
                                  title={`第 ${i + 1} 张${x.votes ? ` · ${x.votes} 票` : ''}${x.w && x.h ? ` · ${x.w}×${x.h}` : ''}`}
                                  onClick={() => chooseOverride(c.key, x.path)}
                                  className={`block w-full overflow-hidden rounded-lg ring-2 transition-all ${
                                    active ? 'ring-brand-400' : 'ring-white/10 hover:ring-white/40'
                                  }`}
                                >
                                  <div className={`relative ${c.key === 'poster' ? 'aspect-[2/3]' : 'aspect-video'} bg-surface-2`}>
                                    {src ? (
                                      <img src={src} alt="" className="h-full w-full object-cover" loading="lazy" />
                                    ) : (
                                      <span className="grid h-full w-full place-items-center text-[10px] text-fg-4">{i + 1}</span>
                                    )}
                                    <span className="absolute left-1 top-1 rounded bg-black/65 px-1 text-[9px] text-white">#{i + 1}</span>
                                    {active && (
                                      <span className="absolute right-1 top-1 grid h-4 w-4 place-items-center rounded-full bg-brand-400 text-black">
                                        <Icon name="check" size={10} />
                                      </span>
                                    )}
                                  </div>
                                </button>
                                <button
                                  type="button"
                                  aria-label={`预览${c.label}${l.label}第 ${i + 1} 张`}
                                  title="预览大图"
                                  onClick={() =>
                                    setPreview({
                                      src: artSrc(x.path, c.key === 'poster' ? 500 : 780),
                                      title: `${cand.name} · ${l.label}${c.label} #${i + 1}`,
                                      sub: [x.w && x.h ? `${x.w}×${x.h}` : '', x.votes ? `${x.votes} 票` : ''].filter(Boolean).join(' · '),
                                    })
                                  }
                                  className="absolute bottom-1 right-1 grid h-8 w-8 place-items-center rounded-lg bg-black/65 text-white backdrop-blur transition-colors hover:bg-black/85"
                                >
                                  <Icon name="search" size={12} />
                                </button>
                              </div>
                            )
                          })}
                        </div>
                      </div>
                    )
                  })}
                  {!LANGS.some((l) => thumbsFor(cand, c.key, l.key).length > 0) && (
                    <div className="text-[11.5px] text-fg-4">暂无候选（可先确认 TMDB Key 与采集器状态）</div>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}

        {!loadingCand && !cand && (
          <div className="mt-2 text-[11.5px] text-fg-4">搜索并选择作品后，可预览每个语言的前 10 张候选图并替换。</div>
        )}
      </div>

      {/* 保存为方案 */}
      <div className="mt-3 rounded-xl bg-surface-0/50 p-3">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <div className="text-[12.5px] font-medium text-fg-1">方案管理</div>
          <span className="text-[11px] text-fg-4">方案保存当前全局策略与单作品覆盖</span>
        </div>
        <div className="flex flex-wrap gap-2">
          <input
            className="input h-10 w-full text-[12px] sm:w-64"
            value={schemeName}
            onChange={(e) => setSchemeName(e.target.value)}
            placeholder="方案名称，如：日文随机 + 无字横图"
            maxLength={40}
            aria-label="方案名称"
          />
          <button
            className="btn-secondary btn-sm"
            disabled={busy || !schemeName.trim() || dirty}
            onClick={async () => {
              const r = await run(() => api.saveCoverScheme(schemeName.trim()), '方案已保存')
              if (r) setSchemeName('')
            }}
          >
            保存当前配置
          </button>
        </div>
        {dirty && <div className="mt-1.5 text-[11px] text-amber-300/80">有未应用的策略修改，应用后再保存方案。</div>}
        {schemes.length > 0 && (
          <div className="mt-3 flex flex-wrap gap-2">
            {schemes.map((name) => (
              <span
                key={name}
                className={`inline-flex items-center gap-1 rounded-full px-3 py-1.5 text-[12px] ring-1 ring-white/10 ${
                  prefs.active_scheme === name ? 'bg-brand-500/20 text-white' : 'bg-white/5 text-fg-2'
                }`}
              >
                <button
                  className="inline-flex min-h-[36px] items-center px-1 hover:text-white"
                  disabled={busy}
                  title="应用方案"
                  onClick={() => run(() => api.applyCoverScheme(name), `已应用方案：${name}`)}
                >
                  {name}
                </button>
                <button
                  className="grid h-8 w-8 place-items-center rounded-full text-fg-4 hover:bg-white/10 hover:text-red-300"
                  disabled={busy}
                  title="删除方案"
                  aria-label={`删除方案 ${name}`}
                  onClick={() => run(() => api.deleteCoverScheme(name), '方案已删除')}
                >
                  <Icon name="trash" size={13} />
                </button>
              </span>
            ))}
          </div>
        )}
      </div>

      <Modal open={!!preview} onClose={() => setPreview(null)} title={preview?.title || '封面预览'} width="max-w-3xl">
        {preview && (
          <div>
            <div className="flex max-h-[68vh] items-center justify-center overflow-hidden rounded-xl bg-black/50 p-2">
              <img src={preview.src} alt={preview.title} className="max-h-[66vh] max-w-full object-contain" />
            </div>
            {preview.sub && <div className="mt-2 text-center text-[12px] text-fg-3">{preview.sub}</div>}
          </div>
        )}
      </Modal>
    </section>
  )
}