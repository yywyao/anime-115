import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Link } from 'react-router-dom'
import { api, posterSrc } from '../api'
import { useToast } from '../App'
import type { BgmMeta, ReleaseItem, ReleasesResponse, SuggestResponse } from '../types'
import MarqueeText from './MarqueeText'
import StateBlock from './StateBlock'
import { parseReleaseInfo, subtitleLabel, subtitleTokens } from '../releaseUtils'

function fmtSize(n?: number) {
  if (!n) return '—'
  const gb = n / 1024 ** 3
  return gb >= 1 ? `${gb.toFixed(2)} GB` : `${(n / 1024 ** 2).toFixed(0)} MB`
}

function rel(iso?: string) {
  if (!iso) return ''
  const t = new Date(iso).getTime()
  if (Number.isNaN(t)) return ''
  const d = Math.max(0, Math.round((Date.now() - t) / 86400000))
  if (d === 0) return '今天'
  if (d < 30) return `${d} 天前`
  return `${Math.round(d / 30)} 个月前`
}

function resWeight(r?: string) {
  const n = parseInt(String(r || '').replace(/[^0-9]/g, ''), 10)
  return Number.isFinite(n) ? n : 0
}

export default function ReleaseSheet({
  bgm,
  onClose,
  initialEpisode,
  initialGroup,
  initialResolution,
}: {
  bgm: number
  onClose: () => void
  initialEpisode?: number
  initialGroup?: string
  initialResolution?: string
}) {
  const toast = useToast()
  const [meta, setMeta] = useState<BgmMeta | null>(null)
  const [data, setData] = useState<ReleasesResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [suggest, setSuggest] = useState<SuggestResponse | null>(null)
  const [group, setGroup] = useState(initialGroup || '')
  const [res, setRes] = useState(initialResolution || '')
  const [sub, setSub] = useState('')
  // 默认「全部集」（''），可再单选某一集
  const [episode, setEpisode] = useState<number | ''>(initialEpisode ?? '')
  const [busy, setBusy] = useState('')
  const [done, setDone] = useState<Set<string>>(new Set())
  const [error, setError] = useState('')
  const appliedSuggest = useRef(false)
  const panelRef = useRef<HTMLDivElement>(null)

  // Escape 关闭 + 打开时把焦点移进抽屉
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    const t = window.setTimeout(() => panelRef.current?.focus(), 0)
    return () => {
      window.removeEventListener('keydown', onKey)
      window.clearTimeout(t)
    }
  }, [onClose])

  useEffect(() => {
    setLoading(true)
    setError('')
    api
      .bgmMeta(bgm)
      .then(setMeta)
      .catch(() => {})
    api
      .releases(bgm)
      .then((r) => {
        setData(r)
        setEpisode(initialEpisode ?? '')
        if (initialGroup) setGroup(initialGroup)
        if (initialResolution) setRes(initialResolution)
      })
      .catch((e: any) => setError(e?.message || '片源加载失败'))
      .finally(() => setLoading(false))
    api
      .suggestSub(bgm)
      .then(setSuggest)
      .catch(() => {})
    api.pushScope(bgm).catch(() => {})
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [bgm])

  const items = data?.items || []

  // 规则推荐：数据与推荐都到齐后，只在「该组/分辨率真实存在」时预选
  useEffect(() => {
    if (appliedSuggest.current || !data || !suggest) return
    appliedSuggest.current = true
    const rows = data.items || []
    const groupsHave = new Set(rows.map((x) => (x.group || '').trim()).filter(Boolean))
    const resHave = new Set(rows.map((x) => (x.resolution || '').trim()).filter(Boolean))
    if (!initialGroup && suggest.group && groupsHave.has(suggest.group.trim())) setGroup(suggest.group.trim())
    if (!initialResolution && suggest.resolution && resHave.has(suggest.resolution.trim())) {
      setRes(suggest.resolution.trim())
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data, suggest])

  // 换字幕组 / 分辨率 / 字幕 → 回退「全部集」，避免选中不存在的集出现空列表
  useEffect(() => {
    setEpisode('')
  }, [group, res, sub])

  const groupRank = useMemo(() => {
    const map = new Map<string, { eps: Set<number>; n: number; latest: number }>()
    for (const it of items) {
      const g = (it.group || '').trim()
      if (!g) continue
      let row = map.get(g)
      if (!row) {
        row = { eps: new Set(), n: 0, latest: 0 }
        map.set(g, row)
      }
      row.n += 1
      if (typeof it.episode === 'number') row.eps.add(it.episode)
      const t = Date.parse(it.pub || '')
      if (!Number.isNaN(t) && t > row.latest) row.latest = t
    }
    return map
  }, [items])

  // 字幕组按集数多的靠前
  const groups = useMemo(() => {
    return Array.from(groupRank.entries())
      .sort(
        (a, b) =>
          b[1].latest - a[1].latest ||
          b[1].eps.size - a[1].eps.size ||
          b[1].n - a[1].n,
      )
      .map(([g]) => g)
  }, [groupRank])

  const resList = useMemo(
    () =>
      (Array.from(new Set(items.map((x) => (x.resolution || '').trim()).filter(Boolean))) as string[]).sort(
        (a, b) => resWeight(b) - resWeight(a),
      ),
    [items],
  )

  // 字幕筛选项：原始 token → 中文标签，按出现次数排序
  const subList = useMemo(() => {
    const count = new Map<string, number>()
    for (const it of items) {
      for (const tok of new Set(subtitleTokens(it.subtitle))) {
        count.set(tok, (count.get(tok) || 0) + 1)
      }
    }
    return Array.from(count.entries())
      .sort((a, b) => b[1] - a[1])
      .map(([tok]) => ({ value: tok, label: subtitleLabel(tok) || tok }))
  }, [items])

  const base = useMemo(
    () =>
      items.filter((x) => {
        if (group && (x.group || '').trim() !== group) return false
        if (res && (x.resolution || '').trim() !== res) return false
        if (sub && !subtitleTokens(x.subtitle).includes(sub)) return false
        return true
      }),
    [items, group, res, sub],
  )

  // 集号候选只来自当前筛选后的资源；「全部集」永远保留
  const episodes = useMemo(() => {
    const nums: number[] = []
    for (const x of base) {
      if (typeof x.episode === 'number') nums.push(x.episode)
    }
    return Array.from(new Set<number>(nums)).sort((a, b) => b - a)
  }, [base])

  const effEpisode: number | '' = episode !== '' && episodes.includes(episode) ? episode : ''

  const shown = useMemo(() => {
    const rows = base.filter((x) => effEpisode === '' || x.episode === effEpisode)
    if (!suggest?.rule || !suggest.group) return rows
    const isRec = (r: ReleaseItem) =>
      (r.group || '').trim() === suggest.group && (!suggest.resolution || (r.resolution || '').trim() === suggest.resolution)
    // 推荐在前，其余保持原顺序
    return [...rows].sort((a, b) => Number(isRec(b)) - Number(isRec(a)))
  }, [base, effEpisode, suggest])

  const strictPoster = (meta?.poster_lang || 'none') === 'none'
  const strictBackdrop = (meta?.backdrop_lang || 'none') === 'none'
  const preferredPoster = meta?.preferred_poster || ''
  const preferredBackdrop = meta?.preferred_backdrop || ''
  const backdrop = preferredBackdrop
    ? { path: preferredBackdrop }
    : strictBackdrop
      ? null
      : (meta?.images?.backdrop || []).find((x) => x.lang === '') || meta?.images?.backdrop?.[0]
  const poster = preferredPoster
    ? { path: preferredPoster }
    : strictPoster
      ? null
      : (meta?.images?.poster || []).find((x) => x.lang === '') || meta?.images?.poster?.[0]

  const keyOf = (g?: string | null, r?: string | null) => `${(g || '').trim().toLowerCase()}|${(r || '').trim().toLowerCase()}`
  const cover = useMemo(() => {
    if (strictPoster) {
      if (meta?.poster_anilist) return meta.poster_anilist
      const p = (meta?.images?.poster || []).find((x) => x.lang === '')
      if (p?.path) return `https://image.tmdb.org/t/p/w342${p.path}`
      const b = (meta?.images?.backdrop || []).find((x) => x.lang === '')
      return b?.path ? `https://image.tmdb.org/t/p/w342${b.path}` : undefined
    }
    const simg: any = meta?.subject?.images || {}
    const bg = simg.large || simg.medium || simg.common || ''
    if (bg) return bg as string
    const p = (meta?.images?.poster || []).find((x) => x.lang === '') || meta?.images?.poster?.[0]
    return p?.path ? `https://image.tmdb.org/t/p/w342${p.path}` : undefined
  }, [meta, strictPoster])
  const subscribed = useMemo(() => {
    const set = new Set<string>()
    for (const s of meta?.subs || []) {
      if (s.enabled === false) continue
      set.add(keyOf(s.group, s.resolution))
    }
    return set
  }, [meta])

  async function subscribe(row: ReleaseItem) {
    const key = keyOf(row.group, row.resolution)
    setBusy(row.torrent)
    const rule = suggest?.rule
    const lim = rule ? (suggest?.limit_mode === 'recent_n' ? Math.max(1, Math.min(30, suggest?.recent_n || 1)) : 1) : 3
    try {
      const r = await api.subscribe115({
        rss_url: row.rss_url,
        title: data?.title || meta?.name_cn || meta?.name || String(bgm),
        season: row.season || meta?.tmdb?.[0]?.season || 1,
        limit: lim,
        poster: cover,
        group: row.group,
        resolution: row.resolution,
        bgm,
      })
      setDone((prev) => new Set(prev).add(key))
      const n = (r?.results || []).filter((x) => x.ok).length
      if (r?.ended) toast.push(`已加入，一次性转存 ${n || r?.subscription?.total || 0} 集`, 'ok')
      else toast.push('已订阅此组，会自动转存到 115', 'ok')
    } catch (e: any) {
      toast.push(e?.message || '订阅失败', 'err')
    } finally {
      setBusy('')
    }
  }

  const headTitle = data?.title || meta?.name_cn || meta?.name || '选择片源'

  const epSelect = (
    <select
      value={effEpisode}
      onChange={(e) => setEpisode(e.target.value === '' ? '' : Number(e.target.value))}
      className="w-full rounded-lg bg-surface-2 px-2 py-1.5 text-[12px] text-white outline-none"
    >
      <option value="">全部集</option>
      {episodes.map((e) => (
        <option key={e} value={e}>
          E{e}
        </option>
      ))}
    </select>
  )

  return createPortal(
    <div
      className="fixed inset-0 z-overlay flex items-end justify-center bg-black/70 backdrop-blur-[2px] sm:items-center"
      onClick={onClose}
    >
      <div
        ref={panelRef}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-label={headTitle}
        className="flex h-[92dvh] w-full max-w-[1120px] flex-col overflow-hidden rounded-t-2xl bg-[#0f0f11] shadow-2xl outline-none sm:h-[86vh] sm:rounded-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center gap-3 px-5 py-3">
          <MarqueeText text={headTitle} className="flex-1 text-left text-[13px] font-medium text-fg-2" />
          <Link to={`/meta/${bgm}`} className="shrink-0 text-[11.5px] text-fg-3 hover:text-white" onClick={onClose}>
            详情
          </Link>
          <button
            onClick={onClose}
            aria-label="关闭"
            className="grid h-9 w-9 shrink-0 place-items-center rounded-full text-fg-3 hover:bg-surface-3 hover:text-white"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" className="h-4 w-4">
              <path d="M6 6l12 12M18 6 6 18" />
            </svg>
          </button>
        </div>

        <div className="grid min-h-0 flex-1 grid-cols-1 md:grid-cols-[340px_1fr]">
          <div className="hidden min-h-0 flex-col border-r border-line-1 p-5 md:flex">
            <div className="overflow-hidden rounded-xl bg-surface-2">
              {backdrop ? (
                <img src={posterSrc(`https://image.tmdb.org/t/p/w780${backdrop.path}`, 780)} alt="" className="aspect-video w-full object-cover" />
              ) : cover ? (
                <img src={posterSrc(cover, 780)} alt="" className="aspect-video w-full object-cover" />
              ) : poster ? (
                <img src={posterSrc(`https://image.tmdb.org/t/p/w342${poster.path}`, 342)} alt="" className="aspect-video w-full object-cover" />
              ) : (
                <div className="aspect-video w-full bg-surface-1" />
              )}
            </div>
            <div className="mt-4 text-[17px] font-semibold leading-snug text-white">{meta?.name_cn || meta?.name || '…'}</div>
            <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11.5px] text-fg-4">
              <span>{effEpisode !== '' ? `第 ${effEpisode} 集` : '全部集'}</span>
              <span>·</span>
              <span>{shown.length} 条</span>
              {suggest?.rule && <span className="text-brand-300/75">· 规则 · {suggest.rule.name}</span>}
            </div>
            {meta?.subject?.summary && (
              <p className="mt-3 line-clamp-4 text-[12px] leading-6 text-fg-3">{meta.subject.summary}</p>
            )}

            <div className="mt-5 grid grid-cols-2 gap-2">
              <label className="flex flex-col gap-1 text-[10.5px] text-fg-4">
                集号
                {epSelect}
              </label>
              <label className="flex flex-col gap-1 text-[10.5px] text-fg-4">
                字幕组
                <select
                  value={group}
                  onChange={(e) => setGroup(e.target.value)}
                  className="w-full rounded-lg bg-surface-2 px-2 py-1.5 text-[12px] text-white outline-none"
                >
                  <option value="">全部字幕组</option>
                  {groups.map((g) => (
                    <option key={g} value={g}>
                      {g}（{groupRank.get(g)?.eps.size || 0} 集）
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex flex-col gap-1 text-[10.5px] text-fg-4">
                分辨率
                <select
                  value={res}
                  onChange={(e) => setRes(e.target.value)}
                  className="rounded-lg bg-surface-2 px-2 py-1.5 text-[12px] text-white outline-none"
                >
                  <option value="">全部</option>
                  {resList.map((r) => (
                    <option key={r} value={r}>
                      {r}
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex flex-col gap-1 text-[10.5px] text-fg-4">
                字幕
                <select
                  value={sub}
                  onChange={(e) => setSub(e.target.value)}
                  className="rounded-lg bg-surface-2 px-2 py-1.5 text-[12px] text-white outline-none"
                >
                  <option value="">全部</option>
                  {subList.map((s) => (
                    <option key={s.value} value={s.value}>
                      {s.label}
                    </option>
                  ))}
                </select>
              </label>
            </div>
          </div>

          <div className="min-h-0 overflow-y-auto px-4 pb-8 pt-1 sm:px-5">
            {/* 手机端筛选：两行（集号/字幕组 + 分辨率/字幕），同样保留「全部集」 */}
            <div className="mb-2 grid grid-cols-2 gap-2 md:hidden">
              <label className="flex flex-col gap-1 text-[10px] text-fg-4">
                集号
                {epSelect}
              </label>
              <label className="flex min-w-0 flex-col gap-1 text-[10px] text-fg-4">
                字幕组
                <select
                  value={group}
                  onChange={(e) => setGroup(e.target.value)}
                  className="w-full min-w-0 truncate rounded-lg bg-surface-2 px-2 py-1.5 text-[11.5px] text-white"
                >
                  <option value="">全部字幕组</option>
                  {groups.map((g) => (
                    <option key={g} value={g}>
                      {g}
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex flex-col gap-1 text-[10px] text-fg-4">
                分辨率
                <select
                  value={res}
                  onChange={(e) => setRes(e.target.value)}
                  className="w-full rounded-lg bg-surface-2 px-2 py-1.5 text-[11.5px] text-white"
                >
                  <option value="">全部</option>
                  {resList.map((r) => (
                    <option key={r} value={r}>
                      {r}
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex flex-col gap-1 text-[10px] text-fg-4">
                字幕
                <select
                  value={sub}
                  onChange={(e) => setSub(e.target.value)}
                  className="w-full rounded-lg bg-surface-2 px-2 py-1.5 text-[11.5px] text-white"
                >
                  <option value="">全部</option>
                  {subList.map((s) => (
                    <option key={s.value} value={s.value}>
                      {s.label}
                    </option>
                  ))}
                </select>
              </label>
            </div>

            {suggest?.rule && <div className="mb-2 text-[10.5px] text-brand-300/70 md:hidden">规则 · {suggest.rule.name}</div>}

            {loading && <StateBlock kind="loading" title="正在读取片源…" className="!py-10" />}
            {!loading && error && (
              <StateBlock
                kind="error"
                title="片源没加载出来"
                desc={error}
                action={
                  <button className="btn-secondary btn-sm" onClick={onClose}>
                    关闭
                  </button>
                }
                className="!py-10"
              />
            )}
            {!loading && !error && shown.length === 0 && (
              <StateBlock
                kind="empty"
                title="没有匹配的资源"
                desc="换个字幕组、分辨率或集号再试。"
                className="!py-10"
              />
            )}

            <div className="flex flex-col gap-1.5">
              {shown.slice(0, 120).map((row) => {
                const rk = keyOf(row.group, row.resolution)
                const isSub = done.has(rk) || subscribed.has(rk)
                const subText = subtitleLabel(row.subtitle)
                const info = parseReleaseInfo(row.title)
                const isRec =
                  !!suggest?.rule &&
                  !!suggest.group &&
                  (row.group || '').trim() === suggest.group &&
                  (!suggest.resolution || (row.resolution || '').trim() === suggest.resolution)
                return (
                  <div
                    key={row.torrent}
                    className="group flex items-start gap-3 rounded-xl bg-surface-1 px-3 py-2.5 hover:bg-surface-2"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                        <span className="max-w-[55%] truncate text-[12.5px] font-semibold text-fg-2">
                          {row.group || '未知字幕组'}
                        </span>
                        {row.resolution && (
                          <span className="shrink-0 rounded bg-surface-3 px-1.5 py-0.5 text-[10px] text-fg-3">
                            {row.resolution}
                          </span>
                        )}
                        {subText && (
                          <span className="shrink-0 rounded bg-surface-2 px-1.5 py-0.5 text-[10px] text-fg-3">
                            {subText}
                          </span>
                        )}
                        {isRec && (
                          <span className="shrink-0 rounded bg-brand-500/20 px-1.5 py-0.5 text-[10px] font-medium text-brand-200">
                            推荐
                          </span>
                        )}
                      </div>
                      <div
                        className="mt-1 line-clamp-2 break-all text-[11.5px] leading-[1.5] text-fg-3 md:line-clamp-1"
                        title={row.title}
                      >
                        {row.title}
                      </div>
                      <div className="mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-1 text-[10.5px] text-fg-4">
                        {info.source && <span className="rounded bg-surface-2 px-1.5 py-0.5">{info.source}</span>}
                        {info.format && <span className="rounded bg-surface-2 px-1.5 py-0.5">{info.format}</span>}
                        {info.codec && <span className="rounded bg-surface-2 px-1.5 py-0.5">{info.codec}</span>}
                        <span className="tabular-nums">{fmtSize(row.size)}</span>
                        {rel(row.pub) && <span>· {rel(row.pub)}</span>}
                        {row.episode ? <span>· E{row.episode}</span> : null}
                      </div>
                    </div>
                    <button
                      disabled={busy === row.torrent || isSub}
                      onClick={() => subscribe(row)}
                      className={`mt-0.5 shrink-0 rounded-full px-3 py-1 text-[11px] transition-colors ${
                        isSub
                          ? 'bg-state-ok/15 text-state-ok'
                          : 'bg-surface-4 text-fg-2 hover:bg-surface-4 hover:text-white'
                      }`}
                    >
                      {isSub ? '已订阅' : busy === row.torrent ? '提交中…' : '订阅此组'}
                    </button>
                  </div>
                )
              })}
            </div>
          </div>
        </div>
      </div>
    </div>,
    document.body,
  )
}