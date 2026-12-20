import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, artSrc, posterSrc } from '../api'
import { waitForJob } from '../api/tasks'
import { useToast } from '../App'
import { useTint } from '../useTint'
import type { BgmCharacter, BgmMeta, BgmRelation, MetaSub, ReleasesResponse } from '../types'
import { Skeleton } from '../components/Skeleton'
import ReleaseSheet from '../components/ReleaseSheet'
import { checkSummary } from '../transferFeedback'
import RatingBadges from '../components/RatingBadges'
import MetaLine from '../components/MetaLine'
import Modal from '../components/Modal'
import ConfirmDialog from '../components/ConfirmDialog'
import CollectionBar from '../components/CollectionBar'
import TitleLogo from '../components/TitleLogo'
import StateBlock from '../components/StateBlock'
import Icon from '../components/Icon'
import { pickGenres, subjectPremiereDate } from '../metaFormat'
import { releaseSpan } from '../releaseUtils'

type TabId = 'groups' | 'characters' | 'relations'

const TABS: { id: TabId; label: string }[] = [
  { id: 'groups', label: '字幕组' },
  { id: 'characters', label: '角色' },
  { id: 'relations', label: '关联' },
]
const NON_JP_TABS = TABS.filter((t) => t.id !== 'groups')


function relTime(ts: number) {
  if (!ts) return ''
  const d = Math.max(0, Math.round((Date.now() - ts) / 86400000))
  if (d === 0) return '今天'
  if (d === 1) return '昨天'
  if (d < 30) return `${d} 天前`
  if (d < 365) return `${Math.round(d / 30)} 个月前`
  return `${Math.round(d / 365)} 年前`
}

interface GroupRow {
  name: string
  count: number
  eps: Set<number>
  res: string[]
  maxEp: number | null
  latest: number
  subs: string[]
  batches: string[]
}

function GroupsTab({
  rel,
  onPick,
  syncing = false,
  onReload,
}: {
  rel: ReleasesResponse | null
  onPick: (group: string) => void
  syncing?: boolean
  onReload?: () => void
}) {
  const rows = useMemo<GroupRow[]>(() => {
    const items = rel?.items || []
    const map = new Map<string, GroupRow>()
    for (const it of items) {
      const name = (it.group || '').trim()
      if (!name) continue
      let row = map.get(name)
      if (!row) {
        row = { name, count: 0, eps: new Set<number>(), res: [], maxEp: null, latest: 0, subs: [], batches: [] }
        map.set(name, row)
      }
      row.count += 1
      if (it.resolution && !row.res.includes(it.resolution)) row.res.push(it.resolution)
      const sp = releaseSpan(it)
      for (const ep of sp.episodes) {
        row.eps.add(ep)
        if (row.maxEp === null || ep > row.maxEp) row.maxEp = ep
      }
      if (sp.isBatch && sp.label && !row.batches.includes(sp.label)) row.batches.push(sp.label)
      const t = Date.parse(it.pub || '')
      if (!Number.isNaN(t) && t > row.latest) row.latest = t
      for (const s of (it.subtitle || '').split(',').map((x) => x.trim()).filter(Boolean)) {
        if (!row.subs.includes(s)) row.subs.push(s)
      }
    }
    const list = Array.from(map.values())
    list.forEach((r) => r.res.sort((a, b) => b.localeCompare(a)))
    // 按最近更新内容时间递减排序（最新更新放在最前）；时间相同再看集数与集号
    list.sort(
      (a, b) =>
        b.latest - a.latest ||
        b.eps.size - a.eps.size ||
        (b.maxEp ?? -1) - (a.maxEp ?? -1) ||
        a.name.localeCompare(b.name),
    )
    return list
  }, [rel])

  if (!rel) {
    if (syncing) {
      return (
        <div className="flex flex-col gap-2 py-2">
          {Array.from({ length: 4 }).map((_, i) => (
            <Skeleton key={i} className="h-16 w-full rounded-xl" />
          ))}
        </div>
      )
    }
    return <div className="py-10 text-[13px] text-fg-4">暂无字幕组</div>
  }

  if (!rows.length) {
    if (syncing) {
      return <div className="py-10 text-center text-[13px] text-fg-4">正在同步字幕组…</div>
    }
    return (
      <div className="flex flex-col items-center gap-3 py-10 text-[13px] text-fg-4">
        <div>暂无字幕组</div>
        {onReload && (
          <button
            onClick={onReload}
            className="inline-flex h-8 items-center rounded-full bg-surface-2 px-4 text-[12.5px] font-medium text-fg-2 ring-1 ring-white/10 transition-colors hover:bg-surface-3"
          >
            重新加载字幕组
          </button>
        )}
      </div>
    )
  }

  return (
    <div className="anim-tab">
      <div className="mb-1.5 flex items-center justify-between px-1 text-[11.5px] text-fg-4 md:hidden">
        <span>共 {rows.length} 个字幕组</span>
        <span>按最近更新排序</span>
      </div>
      <div className="flex flex-col gap-1">
      {rows.map((row) => (
        <button
          key={row.name}
          onClick={() => onPick(row.name)}
          className="group flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left transition-colors hover:bg-surface-2"
        >
          <div className="grid h-11 w-11 shrink-0 place-items-center rounded-full bg-surface-3 text-[15px] font-semibold text-fg-2">
            {row.name.slice(0, 1)}
          </div>
          <div className="min-w-0 flex-1">
            <div className="truncate text-[14px] font-medium text-fg-1">{row.name}</div>
            <div className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11.5px] text-fg-3">
              {row.batches.length > 0 && (
                <span className="rounded bg-brand-500/20 px-1.5 py-0.5 text-[10px] font-medium text-brand-200">
                  {row.batches[0]}
                  {row.batches.length > 1 ? ` +${row.batches.length - 1}` : ''}
                </span>
              )}
              {row.res.length > 0 && <span>{row.res.join(' / ')}</span>}
              {row.eps.size > 0 && <span>{row.eps.size} 集</span>}
              {row.maxEp !== null && <span>更新至 E{row.maxEp}</span>}
              {row.latest > 0 && <span>{relTime(row.latest)}</span>}
            </div>
          </div>
          <Icon
            name="chevron-right"
            size={16}
            className="text-fg-4 transition-transform group-hover:translate-x-0.5 group-hover:text-fg-3"
          />
        </button>
      ))}
      </div>
    </div>
  )
}

function CharactersTab({ characters }: { characters: BgmCharacter[] }) {
  const list = characters.filter((c) => c && c.name)
  if (!list.length) return <div className="py-10 text-[13px] text-fg-4">暂无角色</div>
  return (
    <div className="anim-tab grid grid-cols-1 gap-x-4 gap-y-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
      {list.slice(0, 40).map((c) => (
        <div key={c.id} className="flex items-center gap-3 rounded-xl py-2 pr-2 transition-colors hover:bg-surface-2">
          <div className="h-20 w-20 shrink-0 overflow-hidden rounded-lg bg-surface-2">
            {c.images?.grid ? (
              <img
                src={posterSrc(c.images.grid, 342)}
                alt=""
                loading="lazy"
                decoding="async"
                className="h-full w-full object-cover"
              />
            ) : (
              <div className="grid h-full w-full place-items-center text-[16px] text-fg-4">{c.name.slice(0, 1)}</div>
            )}
          </div>
          <div className="min-w-0 flex-1">
            <div className="line-clamp-2 text-[14px] font-semibold leading-5 text-white">{c.name}</div>
            <div className="mt-0.5 line-clamp-1 text-[12px] text-fg-3">
              {(c.actors || [])
                .map((a) => a.name)
                .filter(Boolean)
                .join(' / ') || '—'}
            </div>
            {c.relation && <div className="mt-0.5 text-[11px] text-fg-4">{c.relation}</div>}
          </div>
        </div>
      ))}
    </div>
  )
}

function RelationCard({ r }: { r: BgmRelation }) {
  const name = r.name_cn || r.name
  const img = r.images?.large || r.images?.medium || r.images?.grid || ''
  return (
    <Link to={`/meta/${r.id}`} className="group block w-[126px] shrink-0 sm:w-[140px] lg:w-[150px]">
      <div className="relative aspect-[6/8] w-full overflow-hidden rounded-[10px] bg-surface-2">
        {img ? (
          <img
            src={posterSrc(img, 342)}
            alt=""
            loading="lazy"
            decoding="async"
            className="h-full w-full object-cover transition-transform duration-300 ease-out group-hover:scale-105"
          />
        ) : (
          <div className="grid h-full w-full place-items-center text-xl text-fg-4">{name.slice(0, 1)}</div>
        )}
      </div>
      <div className="pt-1.5">
        <div className="line-clamp-2 text-pretty text-[13px] font-medium leading-snug text-fg-1 transition-colors group-hover:text-brand-100">
          {name}
        </div>
        {r.relation && <div className="mt-0.5 text-[11.5px] text-fg-3">{r.relation}</div>}
      </div>
    </Link>
  )
}

/** 只展示动画类关联（TV / 剧场版 / OVA / 续季 / 前传…），书籍、音乐等全部剔除 */
function RelationsTab({ relations }: { relations: BgmRelation[] }) {
  const groups = useMemo(() => {
    const map = new Map<string, BgmRelation[]>()
    for (const r of relations) {
      if (!r || !r.name) continue
      if (r.type !== 2) continue
      const label = r.relation || '关联'
      if (!map.has(label)) map.set(label, [])
      map.get(label)!.push(r)
    }
    const order = ['前传', '续集', '剧场版', '外传', '总集篇', '衍生', '关联']
    return Array.from(map.entries())
      .map(([label, list]) => ({ label, list }))
      .sort((a, b) => {
        const ia = order.indexOf(a.label)
        const ib = order.indexOf(b.label)
        return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib)
      })
  }, [relations])

  if (!groups.length) return <div className="py-10 text-[13px] text-fg-4">暂无关联</div>

  return (
    <div className="anim-tab space-y-6">
      {groups.map((g) => (
        <section key={g.label}>
          <h3 className="mb-2 text-[13.5px] font-semibold text-fg-2">{g.label}</h3>
          <div className="flex flex-wrap gap-4">
            {g.list.slice(0, 12).map((r) => (
              <RelationCard key={`${r.id}-${r.relation}`} r={r} />
            ))}
          </div>
        </section>
      ))}
    </div>
  )
}

export default function MetaPage() {
  const { bgm } = useParams()
  const id = Number(bgm)
  const nav = useNavigate()
  const toast = useToast()
  const [meta, setMeta] = useState<BgmMeta | null>(null)
  const [rel, setRel] = useState<ReleasesResponse | null>(null)
  const [error, setError] = useState('')
  const [preparing, setPreparing] = useState(false)
  const [retryCount, setRetryCount] = useState(0)
  const [tab, setTab] = useState<TabId>('groups')
  const [sheet, setSheet] = useState<{ bgm: number; group?: string } | null>(null)
  const [subsBusy, setSubsBusy] = useState('')
  const [subEdit, setSubEdit] = useState<{ id: string; limit: number; season: number } | null>(null)
  const [subDrop, setSubDrop] = useState<MetaSub | null>(null)
  const [relSyncing, setRelSyncing] = useState(false)
  const relReq = useRef(0)
  const relTimer = useRef(0)
  // 桌面端取横图（backdrop）主色，移动端取竖版海报主色；两套布局的页面长底色都来自图片主色
  const [isDesktop, setIsDesktop] = useState(
    () => typeof window !== 'undefined' && window.matchMedia('(min-width: 768px)').matches,
  )
  const nonJapanese = !!meta?.region && meta.region !== 'jp'
  const hasGroups =
    !nonJapanese &&
    ((meta?.mikan?.length ?? 0) > 0 ||
      (rel?.groups?.length ?? 0) > 0 ||
      (rel?.items?.length ?? 0) > 0 ||
      (!!meta?.air_weekday && rel === null))
  const tabs = useMemo(() => (nonJapanese || !hasGroups ? NON_JP_TABS : TABS), [nonJapanese, hasGroups])

  // 字幕组延迟到达时自动退避重试（1.5s/3s/6s/12s/12s，约 35s），避免元数据已导出但 releases 尚未落盘的竞态
  const loadReleases = useCallback((targetId: number) => {
    const req = ++relReq.current
    if (relTimer.current) {
      window.clearTimeout(relTimer.current)
      relTimer.current = 0
    }
    const delays = [1500, 3000, 6000, 12000, 12000]
    setRelSyncing(true)
    function schedule(attempt: number) {
      if (req !== relReq.current) return
      if (attempt >= delays.length) {
        setRelSyncing(false)
        return
      }
      relTimer.current = window.setTimeout(() => run(attempt + 1), delays[attempt] || 12000)
    }
    function run(attempt: number) {
      if (req !== relReq.current) return
      api
        .releases(targetId)
        .then((r) => {
          if (req !== relReq.current) return
          setRel(r)
          const count = (r.items || []).length
          if (count > 0 || r.pending !== true) {
            setRelSyncing(false)
            return
          }
          schedule(attempt)
        })
        .catch(() => {
          if (req !== relReq.current) return
          schedule(attempt)
        })
    }
    run(0)
  }, [])

  useEffect(() => {
    if (!meta) return
    if (!tabs.some((t) => t.id === tab)) setTab(tabs[0].id)
  }, [meta, tabs, tab])

  useEffect(() => {
    const onVisible = () => {
      if (document.visibilityState === 'visible' && id) loadReleases(id)
    }
    document.addEventListener('visibilitychange', onVisible)
    return () => document.removeEventListener('visibilitychange', onVisible)
  }, [id, loadReleases])

  useEffect(() => {
    return () => {
      relReq.current += 1
      if (relTimer.current) {
        window.clearTimeout(relTimer.current)
        relTimer.current = 0
      }
    }
  }, [id])

  useEffect(() => {
    const mq = window.matchMedia('(min-width: 768px)')
    const onChange = () => setIsDesktop(mq.matches)
    onChange()
    if (mq.addEventListener) mq.addEventListener('change', onChange)
    else mq.addListener(onChange)
    return () => {
      if (mq.removeEventListener) mq.removeEventListener('change', onChange)
      else mq.removeListener(onChange)
    }
  }, [])

  const reloadMeta = () =>
    api
      .bgmMeta(id)
      .then(setMeta)
      .catch(() => {})

  async function toggleSub(s: MetaSub) {
    setSubsBusy(s.id)
    try {
      await api.toggleSubscription(s.id, !(s.enabled !== false))
      await reloadMeta()
    } catch (e: any) {
      toast.push(e?.message || '操作失败', 'err')
    } finally {
      setSubsBusy('')
    }
  }

  async function checkSub(s: MetaSub) {
    setSubsBusy(s.id)
    try {
      const r = await waitForJob(await api.checkSubscriptions(s.id))
      if (r.state !== 'done') throw new Error(r.error || '检查失败')
      toast.push(...checkSummary(r.result))
      await reloadMeta()
    } catch (e: any) {
      toast.push(e?.message || '检查失败', 'err')
    } finally {
      setSubsBusy('')
    }
  }

  async function removeSub() {
    const s = subDrop
    if (!s) return
    setSubsBusy(s.id)
    try {
      await api.removeSubscription(s.id)
      toast.push('已移除', 'ok')
      setSubDrop(null)
      await reloadMeta()
    } catch (e: any) {
      toast.push(e?.message || '移除失败', 'err')
    } finally {
      setSubsBusy('')
    }
  }

  async function saveSubEdit() {
    if (!subEdit) return
    setSubsBusy(subEdit.id)
    try {
      await api.updateSubscription({ id: subEdit.id, limit: subEdit.limit, season: subEdit.season })
      setSubEdit(null)
      await reloadMeta()
    } catch (e: any) {
      toast.push(e?.message || '保存失败', 'err')
    } finally {
      setSubsBusy('')
    }
  }

  // 首次加载：成功则渲染；「元数据还没准备好」进入准备态并轮询
  useEffect(() => {
    if (!id) return
    let alive = true
    setMeta(null)
    setRel(null)
    setError('')
    setPreparing(false)
    setRelSyncing(false)
    setTab('groups')
    setSheet(null)
    api.pushScope(id).catch(() => {})
    api
      .bgmMeta(id)
      .then((m: any) => {
        if (!alive) return
        if (m?.pending) {
          setPreparing(true)
          return
        }
        setMeta(m)
        if (!(m.region && m.region !== 'jp')) {
          loadReleases(id)
        }
      })
      .catch((e: any) => {
        if (!alive) return
        const msg = String(e?.message || '')
        if (msg.includes('还没准备好') || msg.includes('404')) {
          setPreparing(true)
        } else {
          setError(msg || '加载失败')
        }
      })
    return () => {
      alive = false
    }
  }, [id, loadReleases, retryCount])

  // 准备态：先快后慢轮询（0.6s 起，逐步退到 2s），最长 90 秒
  useEffect(() => {
    if (!preparing || !id) return
    let alive = true
    let timer = 0
    let delay = 600
    const started = Date.now()
    const tick = async () => {
      if (!alive) return
      try {
        const m = await api.bgmMeta(id)
        if (!alive) return
        if ((m as any)?.pending) {
          // 仍在采集：继续按退避节奏等待
        } else {
          setMeta(m)
          setPreparing(false)
          if (!(m.region && m.region !== 'jp')) {
            loadReleases(id)
          }
          return
        }
      } catch {
        /* 继续等 */
      }
      if (Date.now() - started >= 90000) {
        if (alive) {
          setPreparing(false)
          setError('加载超时，请稍后再试')
        }
        return
      }
      delay = Math.min(2000, Math.round(delay * 1.35))
      timer = window.setTimeout(tick, delay)
    }
    timer = window.setTimeout(tick, delay)
    return () => {
      alive = false
      window.clearTimeout(timer)
    }
  }, [preparing, id, loadReleases])

  const { poster, backdrop, mobilePoster } = useMemo(() => {
    // 服务端统一解析：同类型/同尺寸回退，不再在前端用横图或错误语言兜底
    const preferredPoster = meta?.preferred_poster || ''
    const preferredBackdrop = meta?.preferred_backdrop || ''
    return {
      poster: preferredPoster,
      backdrop: preferredBackdrop,
      mobilePoster: preferredPoster,
    }
  }, [meta])

  // 图片主色：移动端用竖版海报，桌面端用横图；作为图下方底色 + 整页长底色（主色深色版）向下持续渲染
  const mobileImg = mobilePoster ? artSrc(mobilePoster, 780) : ''
  const desktopImg = backdrop ? artSrc(backdrop, 1280) : ''
  const tint = useTint(isDesktop ? desktopImg : mobileImg)

  if (preparing) {
    return (
      <div className="flex min-h-[70vh] items-center justify-center">
        <StateBlock kind="loading" title="正在收集番剧信息" desc="首次打开需要一些时间，可以先返回列表，稍后再看。"
          action={<button className="btn-secondary" onClick={() => nav(-1)}>返回列表</button>} />
      </div>
    )
  }

  if (error) {
    return (
      <div className="flex min-h-[70vh] items-center justify-center">
        <StateBlock
          kind="error"
          title="没能加载这部番"
          desc={error}
          action={
            <button className="btn-secondary btn-sm" onClick={() => setRetryCount(n => n + 1)}>
              重试
            </button>
          }
          secondary={
            <button className="btn-ghost btn-sm" onClick={() => nav(-1)}>
              返回
            </button>
          }
        />
      </div>
    )
  }

  if (!meta) {
    return (
      <div className="relative pb-24">
        <div className="mx-auto max-w-[1600px] px-5 pt-20 sm:px-8 lg:px-10">
          <div className="flex items-end gap-4 md:gap-6">
            <Skeleton className="h-[150px] w-[104px] rounded-xl md:h-[250px] md:w-[172px]" />
            <div className="flex-1 space-y-2 pb-2">
              <Skeleton className="h-7 w-2/3" />
              <Skeleton className="h-4 w-1/3" />
            </div>
          </div>
        </div>
      </div>
    )
  }

  const s = meta.subject || {}
  const premiereDate = subjectPremiereDate(s)
  const title = meta.name_cn || meta.name || '…'
  const score = Number(s?.rating?.score) || 0
  const eps = s.eps || s.total_episodes || 0
  const genres: string[] = pickGenres(meta.genres)
  const summary: string = (meta.summary_zh || meta.summary || s.summary || '').trim()
  const wd = meta.air_weekday
  const logoPath = (meta.images?.logo || [])[0]?.path || meta.logo || ''

  const renderSubs = (mobile: boolean) => {
    if (nonJapanese || !(meta.subs?.length ?? 0)) return null
    return (
      <div className={mobile ? 'mt-3 flex flex-col items-center gap-1.5' : 'mt-2.5 flex flex-wrap items-center gap-2'}>
        {(meta.subs || []).map((s) => (
          <div
            key={s.id}
            className={
              mobile
                ? `flex w-full flex-col gap-1.5 rounded-2xl bg-surface-3 px-3 py-2 text-[11.5px] backdrop-blur ${s.enabled === false ? 'opacity-60' : ''}`
                : `inline-flex max-w-full flex-wrap items-center gap-x-1.5 gap-y-1 rounded-full bg-surface-3 py-1 pl-3 pr-1.5 text-[11.5px] backdrop-blur ${s.enabled === false ? 'opacity-60' : ''}`
            }
          >
            <div className={mobile ? 'flex min-w-0 items-center gap-1.5' : 'contents'}>
              <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${s.enabled === false ? 'bg-white/30' : s.ended ? 'bg-sky-300/70' : 'pulse-dot bg-brand-300'}`} />
              <span className="shrink-0 font-medium text-fg-1">{s.enabled === false ? '已暂停' : s.ended ? '已完结' : '已订阅'}</span>
              <span className="truncate text-fg-3">
                {[s.group || '全部', s.resolution || '全部', `已提交 ${s.total || 0} 条`].join(' · ')}
              </span>
            </div>
            <div className={mobile ? 'flex flex-wrap items-center justify-center gap-1' : 'contents'}>
              {!s.ended && (
                <button
                  disabled={subsBusy === s.id}
                  onClick={() => toggleSub(s)}
                  className={`rounded-full px-2 py-0.5 text-[11px] text-fg-3 transition-colors hover:bg-surface-3 hover:text-white disabled:opacity-40 ${
                    mobile ? 'border border-white/10 bg-surface-2' : ''
                  }`}
                >
                  {s.enabled === false ? '恢复' : '暂停'}
                </button>
              )}
              <button
                disabled={subsBusy === s.id}
                onClick={() => checkSub(s)}
                className={`rounded-full px-2 py-0.5 text-[11px] text-fg-3 transition-colors hover:bg-surface-3 hover:text-white disabled:opacity-40 ${
                  mobile ? 'border border-white/10 bg-surface-2' : ''
                }`}
              >
                {subsBusy === s.id ? '请稍候…' : '检查'}
              </button>
              <button
                disabled={subsBusy === s.id}
                onClick={() => setSubEdit({ id: s.id, limit: s.limit ?? 3, season: s.season ?? 1 })}
                className={`rounded-full px-2 py-0.5 text-[11px] text-fg-3 transition-colors hover:bg-surface-3 hover:text-white disabled:opacity-40 ${
                  mobile ? 'border border-white/10 bg-surface-2' : ''
                }`}
              >
                编辑
              </button>
              <button
                disabled={subsBusy === s.id}
                onClick={() => setSubDrop(s)}
                className={`rounded-full px-2 py-0.5 text-[11px] text-fg-4 transition-colors hover:bg-surface-3 hover:text-red-300 disabled:opacity-40 ${
                  mobile ? 'border border-white/10 bg-surface-2' : ''
                }`}
              >
                移除
              </button>
            </div>
          </div>
        ))}
      </div>
    )
  }

  const renderSummary = (cls: string) =>
    summary ? (
      <div className={cls}>
        <div
          tabIndex={0}
          role="region"
          aria-label="作品简介，可滚动查看全文"
          className="summary-scroll max-h-[6rem] overflow-y-auto overscroll-contain rounded-md pr-2 text-[12.5px] leading-6 text-fg-2 focus:outline-none focus-visible:ring-1 focus-visible:ring-white/30 md:max-h-[6.5rem] md:text-[13px]"
        >
          <p className="whitespace-pre-line">{summary}</p>
        </div>
      </div>
    ) : null

  return (
    <div
      className="relative z-10 min-h-[100dvh] pb-24 transition-colors duration-[1000ms] ease-out md:-ml-[68px] md:pl-[68px]"
      style={{ backgroundColor: tint.css }}
    >
      <div className="relative z-10">
      <button
        onClick={() => nav(-1)}
        aria-label="返回"
        className="absolute left-4 top-4 z-30 grid h-10 w-10 place-items-center rounded-full bg-black/35 text-fg-2 backdrop-blur transition-colors hover:bg-black/55 md:left-8 md:top-7 md:h-9 md:w-9"
      >
        <Icon name="chevron-left" size={16} />
      </button>

      {/* 桌面端固定横图背景：置顶固定，滚动仍可见；底部由主色过渡层平滑接到整页底色 */}
      {desktopImg && (
        <div
          className="pointer-events-none fixed inset-0 z-0 hidden md:-left-[68px] md:block"
          aria-hidden="true"
        >
          <div
            className="absolute inset-x-0 top-0 h-[clamp(420px,72vh,720px)] overflow-hidden"
            style={{
              maskImage: 'linear-gradient(to bottom, #000 0%, #000 62%, rgba(0,0,0,0.72) 82%, transparent 100%)',
              WebkitMaskImage: 'linear-gradient(to bottom, #000 0%, #000 62%, rgba(0,0,0,0.72) 82%, transparent 100%)',
            }}
          >
            <img
              src={desktopImg}
              alt=""
              loading="eager"
              decoding="async"
              className="h-full w-full object-cover object-center"
            />
            <div className="absolute inset-0 bg-black/25" />
            <div className="absolute inset-0 bg-gradient-to-b from-black/55 via-black/20 to-transparent" />
            <div className="absolute inset-0 bg-gradient-to-r from-black/55 via-black/20 to-transparent" />
          </div>
          <div
            className="absolute inset-x-0 bottom-0 top-[calc(clamp(420px,72vh,720px)-140px)]"
            style={{
              background: `linear-gradient(to bottom, transparent 0%, ${tint.rgba(0.78)} 42%, ${tint.css} 100%)`,
            }}
          />
        </div>
      )}

      {/* ===== 移动端详情页：竖版海报用遮罩渐隐进整页底色（无独立色块/无尾巴） ===== */}
      <div className="md:hidden">
      <div className="relative w-full" style={{ height: 'clamp(340px, 50vh, 460px)' }}>
        <div
          className="absolute inset-0 overflow-hidden"
          style={{
            maskImage: 'linear-gradient(to bottom, #000 0%, #000 50%, rgba(0,0,0,0.55) 76%, transparent 100%)',
            WebkitMaskImage: 'linear-gradient(to bottom, #000 0%, #000 50%, rgba(0,0,0,0.55) 76%, transparent 100%)',
          }}
        >
          {mobileImg && (
            <img src={mobileImg} alt="" decoding="async" className="h-full w-full object-cover object-[center_22%]" />
          )}
          <div className="pointer-events-none absolute inset-0 bg-black/20" />
          <div className="pointer-events-none absolute inset-x-0 top-0 h-1/2 bg-gradient-to-b from-black/55 via-black/20 to-transparent" />
        </div>
        <div className="absolute inset-x-0 bottom-0 flex flex-col items-center px-5 pb-4 text-center">
          <TitleLogo
            logo={logoPath}
            title={title}
            mobile
            textClassName="line-clamp-2 text-pretty text-center text-[23px] font-bold leading-tight text-white drop-shadow-[0_2px_12px_rgba(0,0,0,0.8)]"
          />
        </div>
      </div>

      <div className="mx-auto max-w-[860px] px-5 pt-2 text-center sm:px-8">
        <MetaLine date={premiereDate} eps={eps} weekday={wd} center />

        {genres.length > 0 && (
          <div className="mt-2 flex flex-wrap items-center justify-center gap-x-2 gap-y-1 text-[12px] text-fg-3">
            {genres.map((t, i) => (
              <span key={t} className="inline-flex items-center gap-2">
                {i > 0 && <span className="text-fg-4">·</span>}
                {t}
              </span>
            ))}
          </div>
        )}

        {!nonJapanese && (
          <button
            onClick={() => setSheet({ bgm: id })}
            className="mt-3 inline-flex h-11 w-full max-w-[420px] items-center justify-center gap-2 rounded-full bg-white/85 px-6 text-[14.5px] font-semibold text-black shadow-[0_10px_30px_rgba(0,0,0,0.35)] ring-1 ring-white/20 backdrop-blur-lg transition-transform duration-200 hover:scale-[1.015] hover:bg-white/95 active:scale-[.98]"
          >
            <Icon name="library" size={17} />
            选源与订阅
          </button>
        )}

        <CollectionBar bgm={id} className="mt-3" />

        {renderSubs(true)}

        {renderSummary('mx-auto mt-4 max-w-[760px] text-left')}
      </div>

      {/* 移动端 Tab 条：透明外层 + 悬浮胶囊，不再铺整条色块 */}
      <div className="sticky top-0 z-20 mt-2">
        <div className="flex justify-center py-2">
          <div className="no-scrollbar flex max-w-[900px] items-center gap-1 overflow-x-auto rounded-full bg-black/20 px-1.5 py-1 ring-1 ring-white/10 backdrop-blur-xl">
            {tabs.map((t) => (
              <button
                key={t.id}
                onClick={() => setTab(t.id)}
                className={`inline-flex min-h-[38px] shrink-0 items-center rounded-full px-4 py-2 text-[13.5px] font-medium transition-colors duration-150 ${
                  tab === t.id ? 'bg-white/15 text-white ring-1 ring-white/15 backdrop-blur-md' : 'text-white/70 hover:bg-white/10 hover:text-white'
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      <div className="mx-auto max-w-[1100px] px-5 pt-1 sm:px-8">
        {!nonJapanese && tab === 'groups' && <GroupsTab rel={rel} syncing={relSyncing} onReload={() => loadReleases(id)} onPick={(group) => setSheet({ bgm: id, group })} />}
        {tab === 'characters' && <CharactersTab characters={meta.characters || []} />}
        {tab === 'relations' && <RelationsTab relations={meta.relations || []} />}
      </div>
      </div>

      {/* ===== 桌面端详情页：顶部横图封面渐隐进整页主色底，无硬边；LOGO 或中文标题二选一 ===== */}
      <div className="hidden md:block">
        <div className="relative">
          <div
            className={`relative z-10 mx-auto max-w-[1600px] px-5 sm:px-8 lg:px-10 ${
              desktopImg
                ? 'pt-[calc(clamp(420px,72vh,720px)-220px)]'
                : 'pt-20'
            }`}
          >
          <div className="flex items-end gap-6">
            <div className="h-[132px] w-[92px] shrink-0 overflow-hidden rounded-xl bg-gradient-to-br from-[#2a2633] via-[#17181d] to-[#0c0d10] shadow-card ring-1 ring-black/30 lg:h-[250px] lg:w-[172px]">
              {poster ? (
                <img src={poster.startsWith('http') ? posterSrc(poster, 342) : artSrc(poster, 342)} alt="" className="h-full w-full object-cover" />
              ) : (
                <div className="flex h-full w-full flex-col items-center justify-center gap-2 p-3 text-center">
                  <span className="text-[9px] font-semibold uppercase tracking-[0.24em] text-white/25">Anime115</span>
                  <span className="line-clamp-4 text-[12px] font-medium leading-snug text-white/60">{title}</span>
                </div>
              )}
            </div>
            <div className="min-w-0 flex-1 pb-1">
              <TitleLogo
                logo={logoPath}
                title={title}
                align="left"
                textClassName="line-clamp-2 text-pretty text-[24px] font-bold leading-tight text-white lg:text-[32px]"
              />
              <MetaLine className="mt-2.5" date={premiereDate} eps={eps} weekday={wd} />
              <div className="mt-2.5">
                <RatingBadges ratings={meta.ratings} score={score} />
              </div>
              {genres.length > 0 && (
                <div className="mt-2 flex flex-wrap gap-3 text-[12px] text-fg-3">
                  {genres.map((t) => (
                    <span key={t}>{t}</span>
                  ))}
                </div>
              )}

              {/* 桌面端此前没有订阅入口（只有移动端有），这里补上同一个主按钮 */}
              <div className="mt-4 flex flex-wrap items-center gap-2">
                {!nonJapanese && (
                  <button onClick={() => setSheet({ bgm: id })} className="inline-flex h-9 items-center gap-1.5 rounded-full bg-white/80 px-4 text-[13px] font-semibold text-black ring-1 ring-white/20 backdrop-blur-lg transition-colors hover:bg-white/95">
                    <Icon name="library" size={16} />
                    选源与订阅
                  </button>
                )}
                <CollectionBar bgm={id} />
              </div>

              {renderSubs(false)}
            </div>
          </div>

          {renderSummary('mt-4 max-w-3xl')}
          </div>
        </div>

        {/* 桌面 Tab 条：透明外层 + 悬浮胶囊 */}
        <div className="sticky top-0 z-20 mt-4">
          <div className="mx-auto flex max-w-[1600px] px-5 py-2 sm:px-8 lg:px-10">
            <div className="no-scrollbar flex gap-1 overflow-x-auto rounded-full bg-black/20 px-1.5 py-1 ring-1 ring-white/10 backdrop-blur-xl">
              {tabs.map((t) => (
                <button
                  key={t.id}
                  onClick={() => setTab(t.id)}
                  className={`inline-flex min-h-[38px] shrink-0 items-center rounded-full px-4 py-2 text-[14px] font-medium transition-colors duration-150 ${
                    tab === t.id ? 'bg-white/15 text-white ring-1 ring-white/15 backdrop-blur-md' : 'text-white/70 hover:bg-white/10 hover:text-white'
                  }`}
                >
                  {t.label}
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="mx-auto max-w-[1600px] px-5 pt-1 sm:px-8 lg:px-10">
          {!nonJapanese && tab === 'groups' && <GroupsTab rel={rel} syncing={relSyncing} onReload={() => loadReleases(id)} onPick={(group) => setSheet({ bgm: id, group })} />}
          {tab === 'characters' && <CharactersTab characters={meta.characters || []} />}
          {tab === 'relations' && <RelationsTab relations={meta.relations || []} />}
        </div>
      </div>
      </div>

      {sheet && meta && (
        <ReleaseSheet bgm={sheet.bgm} initialGroup={sheet.group} meta={meta} data={rel} loading={relSyncing}
          onReload={() => loadReleases(id)} onSaved={reloadMeta} onClose={() => setSheet(null)} />
      )}

      <Modal
        open={!!subEdit}
        onClose={() => setSubEdit(null)}
        title="编辑订阅"
        footer={
          <>
            <button className="btn-ghost" onClick={() => setSubEdit(null)}>
              取消
            </button>
            <button className="btn-primary min-w-[88px]" disabled={subsBusy === subEdit?.id} onClick={saveSubEdit}>
              保存
            </button>
          </>
        }
      >
        <div className="grid grid-cols-2 gap-4">
          <div>
            <label className="label" htmlFor="meta-sub-limit">
              每轮最多转存
            </label>
            <input
              id="meta-sub-limit"
              className="input"
              type="number"
              min={1}
              max={30}
              value={subEdit?.limit ?? 3}
              onChange={(e) =>
                setSubEdit((v) => v && { ...v, limit: Math.max(1, Math.min(30, Number(e.target.value) || 1)) })
              }
            />
          </div>
          <div>
            <label className="label" htmlFor="meta-sub-season">
              季度
            </label>
            <input
              id="meta-sub-season"
              className="input"
              type="number"
              min={0}
              value={subEdit?.season ?? 1}
              onChange={(e) => setSubEdit((v) => v && { ...v, season: Math.max(0, Number(e.target.value) || 1) })}
            />
          </div>
        </div>
      </Modal>

      <ConfirmDialog
        open={!!subDrop}
        title={`移除订阅「${subDrop?.group || '全部'}」？`}
        desc="已经转存到 115 的文件不会被删除。"
        confirmText="移除"
        busy={!!subsBusy && subsBusy === subDrop?.id}
        onConfirm={removeSub}
        onCancel={() => setSubDrop(null)}
      />
    </div>
  )
}
