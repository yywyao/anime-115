import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { api, artSrc } from '../api'
import ReleaseAction, { type ReleaseChoice } from './ReleaseAction'
import type { BgmMeta, ReleaseItem, ReleasesResponse, SuggestResponse } from '../types'
import MarqueeText from './MarqueeText'
import StateBlock from './StateBlock'
import Icon from './Icon'
import {
  parseReleaseInfo, releaseSpan, releaseVersionFilter, subtitleLabel, subtitleTokens, versionFilterKey, versionFilterLabel,
} from '../releaseUtils'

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
  onSaved,
  meta,
  data,
  loading,
  onReload,
  initialEpisode,
  initialGroup,
  initialResolution,
}: {
  bgm: number
  onClose: () => void
  onSaved: () => void
  meta: BgmMeta
  data: ReleasesResponse | null
  loading: boolean
  onReload: () => void
  initialEpisode?: number
  initialGroup?: string
  initialResolution?: string
}) {
  const [suggest, setSuggest] = useState<SuggestResponse | null>(null)
  const [group, setGroup] = useState(initialGroup || '')
  const [res, setRes] = useState(initialResolution || '')
  const [sub, setSub] = useState('')
  // 默认「全部集」（''），可再单选某一集
  const [episode, setEpisode] = useState<number | ''>(initialEpisode ?? '')
  const [busy, setBusy] = useState(false)
  const [choice, setChoice] = useState<ReleaseChoice | null>(null)
  const [visibleCount, setVisibleCount] = useState(40)
  const [done, setDone] = useState<Set<string>>(new Set())
  const [compact, setCompact] = useState(false)
  const appliedSuggest = useRef(false)
  const panelRef = useRef<HTMLDialogElement>(null)
  const originRef = useRef<HTMLElement | null>(null)

  useEffect(() => {
    const panel = panelRef.current!
    panel.showModal()
    return () => panel.close()
  }, [])

  function choose(next: ReleaseChoice) {
    originRef.current = document.activeElement as HTMLElement
    setCompact(next.mode !== 'refill')
    setChoice(next)
  }

  useEffect(() => {
    if (choice) panelRef.current?.focus({ preventScroll: true })
    else if (originRef.current?.isConnected && !originRef.current.matches(':disabled')) {
      originRef.current.focus({ preventScroll: true })
    }
  }, [choice])

  // 详情页持有片源和元数据，并负责轮询。切换到选源页时只请求订阅建议。
  useEffect(() => {
    let active = true
    api.suggestSub(bgm).then(r => { if (active) setSuggest(r) }).catch(() => {})
    return () => { active = false }
  }, [bgm])

  const items = data?.items || []

  // 规则推荐：数据与推荐都到齐后，只在「该组/分辨率真实存在」时预选
  useEffect(() => {
    if (appliedSuggest.current || !data?.items?.length || !suggest || choice) return
    appliedSuggest.current = true
    const rows = data.items || []
    const groupsHave = new Set(rows.map((x) => (x.group || '').trim()).filter(Boolean))
    const preferred = initialGroup || (suggest.group && groupsHave.has(suggest.group.trim()) ? suggest.group.trim() : '')
    const resHave = new Set(rows.filter(x => !preferred || (x.group || '').trim() === preferred)
      .map((x) => (x.resolution || '').trim()).filter(Boolean))
    if (!initialGroup && suggest.group && groupsHave.has(suggest.group.trim())) setGroup(suggest.group.trim())
    if (!initialResolution && suggest.resolution && resHave.has(suggest.resolution.trim())) {
      setRes(suggest.resolution.trim())
    }
  }, [data, suggest, choice, initialGroup, initialResolution])

  useEffect(() => setVisibleCount(40), [episode, group, res, sub])

  const groupRank = useMemo(() => {
    const map = new Map<string, { eps: Set<number>; n: number; latest: number; hasBatch: boolean }>()
    for (const it of items) {
      const g = (it.group || '').trim()
      if (!g) continue
      let row = map.get(g)
      if (!row) {
        row = { eps: new Set(), n: 0, latest: 0, hasBatch: false }
        map.set(g, row)
      }
      row.n += 1
      const sp = releaseSpan(it)
      for (const ep of sp.episodes) row.eps.add(ep)
      if (sp.isBatch) row.hasBatch = true
      const t = Date.parse(it.pub || '')
      if (!Number.isNaN(t) && t > row.latest) row.latest = t
    }
    return map
  }, [items])

  const groupOptionLabel = (g: string) => {
    const r = groupRank.get(g)
    if (!r) return g
    if (!r.eps.size) return r.hasBatch ? `${g}（合集）` : g
    return `${g}（${r.eps.size} 集${r.hasBatch ? ' · 含合集' : ''}）`
  }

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
      for (const n of releaseSpan(x).episodes) nums.push(n)
    }
    return Array.from(new Set<number>(nums)).sort((a, b) => b - a)
  }, [base])

  const effEpisode: number | '' = episode !== '' && episodes.includes(episode) ? episode : ''

  const shown = useMemo(() => {
    const rows = base.filter((x) => effEpisode === '' || releaseSpan(x).episodes.includes(effEpisode))
    if (!suggest?.rule || !suggest.group) return rows
    const isRec = (r: ReleaseItem) =>
      (r.group || '').trim() === suggest.group && (!suggest.resolution || (r.resolution || '').trim() === suggest.resolution)
    // 推荐在前，其余保持原顺序
    return [...rows].sort((a, b) => Number(isRec(b)) - Number(isRec(a)))
  }, [base, effEpisode, suggest])

  const preferredPoster = meta?.preferred_poster || ''
  const backdrop = meta.preferred_backdrop

  const keyOf = (g?: string | null, r?: string | null, tags?: string[] | null, effect?: string | null) =>
    `${(g || '').trim().toLowerCase()}|${(r || '').trim().toLowerCase()}|${versionFilterKey(tags, effect)}`
  const cover = preferredPoster || undefined
  const subscribed = useMemo(() => {
    const set = new Set<string>()
    for (const s of meta?.subs || []) {
      if (s.enabled === false) continue
      set.add(keyOf(s.group, s.resolution, s.subtitle_tags, s.subtitle_effect))
    }
    return set
  }, [meta])

  const headTitle = data?.title || meta.name_cn || meta.name || String(bgm)
  const seasons = useMemo(() => Array.from(new Set([
    ...(meta.tmdb || []), ...(meta.subs || []), ...items,
  ].map(it => it.season).filter(n => Number.isInteger(n) && n > 0 && n <= 99))), [items, meta])
  const [preferredSeason, setPreferredSeason] = useState<number>()
  const season = seasons.includes(preferredSeason) ? preferredSeason : seasons[0] || 1
  const limit = !suggest?.rule ? 3 : suggest.limit_mode === 'recent_n' ? Math.max(1, Math.min(30, suggest.recent_n || 1)) : 1
  const filterClass = 'min-h-10 w-full min-w-0 truncate rounded-lg bg-surface-3 px-2 text-[13px] text-white focus-visible:ring-1 focus-visible:ring-brand-400'
  const labelClass = 'flex min-w-0 flex-col gap-1 text-xs text-fg-3'
  const filters = (
    <div className="grid grid-cols-2 gap-x-3 gap-y-2 md:gap-y-4" onChange={() => { appliedSuggest.current = true }}>
      <label className={labelClass}>
        集号
        <select value={effEpisode} className={filterClass} onChange={e => setEpisode(e.target.value ? Number(e.target.value) : '')}>
          <option value="">全部集</option>
          {episodes.map(n => <option key={n} value={n}>第 {n} 集</option>)}
        </select>
      </label>
      <label className={labelClass}>
        字幕组
        <select value={group} className={filterClass} onChange={e => { setGroup(e.target.value); setEpisode('') }}>
          <option value="">全部字幕组</option>
          {groups.map(g => <option key={g} value={g}>{groupOptionLabel(g)}</option>)}
        </select>
      </label>
      <label className={labelClass}>
        分辨率
        <select value={res} className={filterClass} onChange={e => { setRes(e.target.value); setEpisode('') }}>
          <option value="">全部</option>
          {resList.map(r => <option key={r} value={r}>{r}</option>)}
        </select>
      </label>
      <label className={labelClass}>
        字幕
        <select value={sub} className={filterClass} onChange={e => { setSub(e.target.value); setEpisode('') }}>
          <option value="">全部</option>
          {subList.map(s => <option key={s.value} value={s.value}>{s.label}</option>)}
        </select>
      </label>
    </div>
  )

  const clear = () => {
    appliedSuggest.current = true
    setGroup('')
    setRes('')
    setSub('')
    setEpisode('')
  }
  const previewing = choice?.mode === 'refill'
  const hasFilters = !!(group || sub || res || effEpisode)
  return createPortal(
    <dialog
      ref={panelRef}
      aria-label={headTitle}
      className="fixed inset-0 m-0 h-[100dvh] max-h-none w-full max-w-none overflow-hidden bg-transparent p-0 text-fg-2 outline-none backdrop:bg-black/75 backdrop:backdrop-blur-sm open:flex open:items-end open:justify-center sm:open:items-center"
      onCancel={e => {
        e.preventDefault()
        if (!busy) choice ? setChoice(null) : onClose()
      }}
      onClick={e => { if (!busy && e.target === e.currentTarget) onClose() }}
    >
      <div className={`flex max-h-[94dvh] w-full flex-col overflow-hidden rounded-t-3xl bg-[#111113] shadow-2xl ring-1 ring-white/10 sm:max-h-[86dvh] sm:w-[94vw] sm:rounded-2xl ${
        choice && compact ? 'max-w-xl' : 'h-[94dvh] max-w-[1100px] sm:h-[86dvh]'
      }`}>
        <div className="flex shrink-0 items-center gap-2 border-b border-line-1 px-4 py-3 md:px-5">
          <div className="min-w-0 flex-1">
            <p className="mb-0.5 text-[11px] font-medium text-brand-300">{previewing ? '补齐预览' : choice ? '转存与订阅' : '选择片源'}</p>
            <MarqueeText text={headTitle} className="text-left text-[15px] font-semibold text-white" />
          </div>
          {!choice && (
            <button
              onClick={() => choose({ mode: 'refill', query: { bgm, season, group, resolution: res, subtitle: sub } })}
              className="btn-secondary min-h-10 shrink-0 px-3 text-brand-200 ring-1 ring-inset ring-brand-300/20"
            >
              <Icon name="library" size={16} />补齐预览
            </button>
          )}
          <button
            disabled={busy}
            onClick={onClose}
            aria-label="关闭"
            className="grid h-10 w-10 shrink-0 place-items-center rounded-full text-fg-3 hover:bg-surface-3 hover:text-white disabled:opacity-40"
          >
            <Icon name="close" size={18} />
          </button>
        </div>

        {choice && (
          <ReleaseAction choice={choice} bgm={bgm} title={headTitle} poster={cover} busy={busy} setBusy={setBusy}
            onCompact={setCompact} onClose={onClose} onBack={() => setChoice(null)} onSaved={row => {
              const vf = releaseVersionFilter(row)
              setDone(prev => new Set(prev).add(keyOf(row.group, row.resolution, vf.tags, vf.effect)))
              onSaved()
            }} />
        )}

        <div className={choice ? 'hidden' : 'grid min-h-0 flex-1 grid-cols-1 content-start overflow-y-auto overscroll-contain md:grid-cols-[minmax(260px,30%)_minmax(0,1fr)] md:grid-rows-1 md:overflow-hidden'}>
          <div className="min-w-0 p-4 pb-2 md:overflow-y-auto md:border-r md:border-line-1 md:p-5">
            {backdrop && (
              <div className="mb-5 hidden overflow-hidden rounded-xl bg-surface-2 md:block">
                <img src={artSrc(backdrop, 780)} alt="" className="aspect-video w-full object-cover" />
              </div>
            )}
            {filters}
            <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-fg-3">
              {seasons.length > 1 ? (
                <label className="flex items-center gap-2">补齐季度
                  <select value={season} onChange={e => setPreferredSeason(Number(e.target.value))}
                    className="min-h-10 rounded-lg bg-surface-3 px-2 text-[13px] text-white">
                    {seasons.map(n => <option key={n} value={n}>第 {n} 季</option>)}
                  </select>
                </label>
              ) : <span>第 {season} 季</span>}
              <span aria-live="polite">· {shown.length} 条片源</span>
              {hasFilters && <button className="row-action ml-auto text-brand-300" onClick={clear}>清空筛选</button>}
            </div>
            {suggest?.rule && <p className="mt-1 text-xs text-brand-300">规则 · {suggest.rule.name}</p>}
            <p className="mt-4 hidden text-xs leading-5 text-fg-3 md:block">
              选择单条可直接转存，或按该条的字幕版本单独订阅；订阅后只追同版本新集。
            </p>
          </div>
          <div className="min-w-0 px-4 pb-8 md:overflow-y-auto md:px-5 md:pt-4">
            {!items.length && loading && <StateBlock kind="loading" title="正在读取片源…" className="!py-10" />}
            {!loading && !items.length && (
              <StateBlock
                kind={data ? 'empty' : 'error'}
                title={data ? '暂无可用片源' : '片源加载失败'}
                desc={data?.pending ? '片源还在同步，稍后可以重新加载。' : undefined}
                action={<button className="btn-secondary btn-sm" onClick={onReload}>重新加载</button>}
              />
            )}
            {!!items.length && shown.length === 0 && (
              <StateBlock kind="empty" title="没有匹配的资源" action={<button className="btn-secondary btn-sm" onClick={clear}>清空筛选</button>} />
            )}

            <div className="flex flex-col gap-1.5">
              {shown.slice(0, visibleCount).map((row) => {
                const vf = releaseVersionFilter(row)
                const rk = keyOf(row.group, row.resolution, vf.tags, vf.effect)
                const isSub = done.has(rk) || subscribed.has(rk)
                const versionText = versionFilterLabel(vf.tags, vf.effect)
                const subText = versionFilterKey(vf.tags, vf.effect) ? versionText : subtitleLabel(row.subtitle)
                const info = parseReleaseInfo(row.title)
                const span = releaseSpan(row)
                const isRec =
                  !!suggest?.rule &&
                  !!suggest.group &&
                  (row.group || '').trim() === suggest.group &&
                  (!suggest.resolution || (row.resolution || '').trim() === suggest.resolution) &&
                  (!suggest.subtitle_tags?.length || vf.tags.some(t => suggest.subtitle_tags?.includes(t)))
                return (
                  <div
                    key={row.torrent || row.title}
                    className="flex flex-col gap-3 rounded-xl bg-surface-2 p-3.5 transition-colors hover:bg-surface-3 lg:flex-row lg:items-center"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                        {span.label && (
                          <span className="rounded-md bg-brand-500/20 px-1.5 py-0.5 text-xs font-semibold tabular-nums text-brand-200">
                            {seasons.length > 1 && row.season ? `S${row.season} · ` : ''}{span.label}
                          </span>
                        )}
                        <span className="max-w-[60%] truncate text-sm font-semibold text-white">
                          {row.group || '未知字幕组'}
                        </span>
                        {row.resolution && (
                          <span className="shrink-0 rounded bg-surface-3 px-1.5 py-0.5 text-[11px] text-fg-3">
                            {row.resolution}
                          </span>
                        )}
                        {subText && (
                          <span className="shrink-0 rounded bg-brand-500/10 px-1.5 py-0.5 text-[11px] text-brand-200" title="字幕版本">
                            {subText}
                          </span>
                        )}
                        {isRec && (
                          <span className="shrink-0 rounded bg-brand-500/20 px-1.5 py-0.5 text-[11px] font-medium text-brand-200">
                            推荐
                          </span>
                        )}
                      </div>
                      <div
                        className="mt-1.5 line-clamp-2 break-all text-[13px] leading-[1.5] text-fg-2"
                        title={row.title}
                      >
                        {row.title}
                      </div>
                      <div className="mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-1 text-xs text-fg-3">
                        {info.source && <span className="rounded bg-surface-2 px-1.5 py-0.5">{info.source}</span>}
                        {info.format && <span className="rounded bg-surface-2 px-1.5 py-0.5">{info.format}</span>}
                        {info.codec && <span className="rounded bg-surface-2 px-1.5 py-0.5">{info.codec}</span>}
                        <span className="tabular-nums">{fmtSize(row.size)}</span>
                        {rel(row.pub) && <span>· {rel(row.pub)}</span>}
                      </div>
                    </div>
                    <div className="grid shrink-0 grid-cols-2 gap-2">
                      <button
                        disabled={!row.torrent}
                        onClick={() => choose({ mode: 'transfer', row, season: row.season || season, limit: 1 })}
                        className="btn-secondary min-h-10 px-3 text-xs"
                      >
                        仅转此条
                      </button>
                      <button
                        disabled={isSub || !row.rss_url}
                        onClick={() => choose({ mode: 'subscribe', row, season: row.season || season, limit })}
                        className={isSub ? 'btn min-h-10 bg-state-ok/10 px-3 text-xs text-state-ok disabled:opacity-100' : 'btn-primary min-h-10 px-3 text-xs'}
                      >
                        {isSub ? '已订阅此版本' : '订阅此版本'}
                      </button>
                    </div>
                  </div>
                )
              })}
              {shown.length > visibleCount && (
                <button className="btn-secondary mt-2" onClick={() => setVisibleCount(n => n + 40)}>
                  加载更多 · 还有 {shown.length - visibleCount} 条
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    </dialog>,
    document.body,
  )
}
