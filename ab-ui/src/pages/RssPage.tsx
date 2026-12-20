import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, posterSrc } from '../api'
import { waitForJob } from '../api/tasks'
import { useToast } from '../App'
import type { PluginStatus, Subscription } from '../types'
import { checkSummary, subscriptionSaved, submissionError, transferSummary } from '../transferFeedback'
import Modal from '../components/Modal'
import ConfirmDialog from '../components/ConfirmDialog'
import HelpTip from '../components/HelpTip'
import StateBlock from '../components/StateBlock'
import Icon from '../components/Icon'
import { VERSION_LANGUAGE_TAGS, versionFilterKey, versionFilterLabel } from '../releaseUtils'

function relTime(iso?: string | null) {
  if (!iso) return '—'
  const t = new Date(iso.replace(' ', 'T')).getTime()
  if (Number.isNaN(t)) return iso
  const s = Math.max(0, Math.round((Date.now() - t) / 1000))
  if (s < 60) return `${s} 秒前`
  if (s < 3600) return `${Math.round(s / 60)} 分钟前`
  if (s < 86400) return `${Math.round(s / 3600)} 小时前`
  return `${Math.round(s / 86400)} 天前`
}

const SUBS_TTL = 30_000
const STATUS_TTL = 60_000
let subsCache: { data: Subscription[]; at: number } | null = null
let statusCache: { data: PluginStatus; at: number } | null = null

export default function RssPage() {
  const toast = useToast()
  const [subs, setSubs] = useState<Subscription[]>(() => subsCache?.data || [])
  const [status, setStatus] = useState<PluginStatus | null>(() => statusCache?.data || null)
  const [filter, setFilter] = useState<'all' | 'on' | 'ended' | 'off'>('all')
  const [openId, setOpenId] = useState('')
  const [editing, setEditing] = useState<Subscription | null>(null)
  const [limit, setLimit] = useState(3)
  const [season, setSeason] = useState(1)
  const [editGroup, setEditGroup] = useState('')
  const [editResolution, setEditResolution] = useState('')
  const [editVersion, setEditVersion] = useState('')
  const [editAss, setEditAss] = useState(false)
  const [addOpen, setAddOpen] = useState(false)
  const [rssUrl, setRssUrl] = useState('')
  const [busy, setBusy] = useState('')
  const [checking, setChecking] = useState('')
  const [loaded, setLoaded] = useState(() => !!subsCache)
  const [dropTarget, setDropTarget] = useState<Subscription | null>(null)
  const [addHint, setAddHint] = useState('')

  const load = useCallback((force = false) => {
    const now = Date.now()
    if (force || !subsCache || now - subsCache.at >= SUBS_TTL) {
      api
        .subscriptions()
        .then((r) => {
          const items = r?.items || []
          subsCache = { data: items, at: Date.now() }
          setSubs(items)
          setLoaded(true)
        })
        .catch(() => setLoaded(true))
    }
    if (force || !statusCache || now - statusCache.at >= STATUS_TTL) {
      api
        .status()
        .then((s) => {
          statusCache = { data: s, at: Date.now() }
          setStatus(s)
        })
        .catch(() => {})
    }
  }, [])

  useEffect(() => {
    load(false)
    const t = setInterval(() => {
      if (document.visibilityState === 'visible') load(false)
    }, 6000)
    return () => clearInterval(t)
  }, [load])

  const shown = useMemo(() => {
    const list = subs.filter((s) => {
      const paused = s.enabled === false
      const ended = !paused && !!s.ended
      if (filter === 'on') return !paused && !ended
      if (filter === 'ended') return ended
      if (filter === 'off') return paused
      return true
    })
    return list.sort((a, b) => (b.last_submit || '').localeCompare(a.last_submit || ''))
  }, [subs, filter])

  async function toggle(s: Subscription) {
    setBusy(s.id)
    try {
      await api.updateSubscription({ id: s.id, enabled: !(s.enabled !== false) })
      load(true)
    } catch (e: any) {
      toast.push(e?.message || '操作失败', 'err')
    } finally {
      setBusy('')
    }
  }

  async function remove() {
    const s = dropTarget
    if (!s) return
    setBusy(s.id)
    try {
      await api.removeSubscription(s.id)
      toast.push('已移除', 'ok')
      setDropTarget(null)
      load(true)
    } catch (e: any) {
      toast.push(e?.message || '移除失败', 'err')
    } finally {
      setBusy('')
    }
  }

  async function checkNow(s: Subscription) {
    setChecking(s.id)
    try {
      const r = await waitForJob(await api.checkSubscriptions(s.id))
      if (r.state !== 'done') throw new Error(r.error || '检查失败')
      toast.push(...checkSummary(r.result))
      load(true)
    } catch (e: any) {
      toast.push(e?.message || '检查失败', 'err')
    } finally {
      setChecking('')
    }
  }

  async function saveEdit() {
    if (!editing) return
    setBusy(editing.id)
    try {
      await api.updateSubscription({
        id: editing.id, limit, season,
        group: editGroup.trim(),
        resolution: editResolution.trim(),
        subtitle_tags: editVersion ? [editVersion] : [],
        subtitle_effect: editAss ? 'ASS' : '',
      })
      setEditing(null)
      load(true)
    } catch (e: any) {
      toast.push(e?.message || '保存失败', 'err')
    } finally {
      setBusy('')
    }
  }

  async function addRss() {
    const url = rssUrl.trim()
    if (!url) return
    setBusy('add')
    setAddHint('')
    const start = Date.now()
    try {
      let info = await api.analyzeRss({ url })
      // 上游较慢时服务端先返回 pending，这里轮询等待解析完成（最多 35s）
      while (info && info.ready === false && info.pending && Date.now() - start < 35000) {
        if (Date.now() - start >= 2500) {
          setAddHint(info.message || '正在解析 RSS，上游响应较慢，请稍候…')
        }
        await new Promise((r) => setTimeout(r, 1000))
        info = await api.analyzeRss({ url })
      }
      if (!info || info.ready === false) {
        throw new Error('解析 RSS 超时，上游响应较慢，请稍后重试')
      }
      const title = info.official_title || info.title_raw || url
      const job = await waitForJob(await api.subscribe115({
        rss_url: url,
        title,
        season: info.season ?? null,
        limit: 3,
        poster: info.poster_link || undefined,
        group: (info.group_name as string) || undefined,
      }))
      if (job.state !== 'done') throw new Error(job.error || '订阅失败')
      const r = job.result || {}
      const saved = subscriptionSaved(r)
      const [summary, tone] = transferSummary(r.transfer)
      toast.push(`${saved ? '订阅已保存' : '订阅未保存'} · ${summary}`, saved ? tone : 'err')
      if (!saved) return
      setAddOpen(false)
      setRssUrl('')
      load(true)
    } catch (e: any) {
      toast.push(e instanceof TypeError || e.status ? submissionError(e) : e?.message || '订阅失败', 'err')
    } finally {
      setBusy('')
      setAddHint('')
    }
  }

  return (
    <div className="page-shell">
      <header className="page-head">
        <div className="flex flex-wrap items-center gap-1">
          <h1 className="page-title">RSS 管理</h1>
          <HelpTip topic="rss" />
          {status?.ck_ok === false && (
            <span className="rounded-full bg-state-warn/10 px-2 py-0.5 text-[11px] text-state-warn">Cookie 失效</span>
          )}
        </div>
        <div className="flex items-center gap-2">
          <button onClick={() => setAddOpen(true)} className="btn-primary btn-sm">
            新增
          </button>
        </div>
      </header>

      <div className="no-scrollbar mb-2 flex items-center gap-1 overflow-x-auto">
        {([
          ['all', '全部'],
          ['on', '追新中'],
          ['ended', '已完结'],
          ['off', '已暂停'],
        ] as const).map(([k, label]) => (
          <button
            key={k}
            onClick={() => setFilter(k)}
            aria-pressed={filter === k}
            className={filter === k ? 'filter-chip-on' : 'filter-chip'}
          >
            {label}
          </button>
        ))}
      </div>

      <div className="mt-3 flex flex-col gap-1">
        {!loaded && <StateBlock kind="loading" title="正在读取订阅…" />}

        {loaded && shown.length === 0 && (
          <StateBlock
            kind="empty"
            title={filter === 'all' ? '还没有订阅' : '这个筛选下没有订阅'}
            desc={
              filter === 'all'
                ? '在发现页选一部番剧点订阅，或直接粘贴一个 Mikan RSS 地址。'
                : '换个筛选条件看看。'
            }
            action={
              filter === 'all' ? (
                <button className="btn-primary btn-sm" onClick={() => setAddOpen(true)}>
                  新增订阅
                </button>
              ) : (
                <button className="btn-secondary btn-sm" onClick={() => setFilter('all')}>
                  查看全部
                </button>
              )
            }
          />
        )}

        {shown.map((s) => {
          const expanded = openId === s.id
          const paused = s.enabled === false
          const ended = !paused && !!s.ended
          const label = paused ? '已暂停' : ended ? '已完结' : '追新中'
          const tone = paused ? 'text-fg-4' : ended ? 'text-state-info' : 'text-state-ok'
          const actions = (
            <>
              <button onClick={() => checkNow(s)} disabled={checking === s.id} className="row-action">
                {checking === s.id ? '检查中' : '检查'}
              </button>
              {!ended && (
                <button onClick={() => toggle(s)} disabled={busy === s.id} className="row-action">
                  {paused ? '恢复' : '暂停'}
                </button>
              )}
              <button
                onClick={() => {
                  const tags = s.subtitle_tags || []
                  setEditing(s)
                  setLimit(s.limit ?? 3)
                  setSeason(s.season ?? 1)
                  setEditGroup(s.group || '')
                  setEditResolution(s.resolution || '')
                  setEditVersion(tags.find(t => (VERSION_LANGUAGE_TAGS as readonly string[]).includes(t)) || '')
                  setEditAss(s.subtitle_effect === 'ASS' || tags.includes('ASS'))
                }}
                className="row-action"
              >
                编辑
              </button>
              <button onClick={() => setDropTarget(s)} disabled={busy === s.id} className="row-action-danger">
                移除
              </button>
            </>
          )
          return (
            <div key={s.id} className="list-row">
              <div className="flex items-start gap-3 px-3 py-3">
                <div className="shimmer relative mt-0.5 h-[52px] w-[38px] shrink-0 overflow-hidden rounded bg-surface-3">
                  <div className="absolute inset-0 grid place-items-center text-[13px] text-fg-4">
                    {(s.series || '?').trim().slice(0, 1)}
                  </div>
                  {s.poster && (
                    <img
                      src={posterSrc(s.poster, 342)}
                      alt=""
                      loading="lazy"
                      className="absolute inset-0 h-full w-full object-cover transition-opacity duration-300"
                      onLoad={(e) => ((e.currentTarget as HTMLImageElement).style.opacity = '1')}
                      style={{ opacity: 0 }}
                      onError={(e) => {
                        ;(e.currentTarget as HTMLImageElement).style.display = 'none'
                      }}
                    />
                  )}
                </div>

                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <Link
                      to={`/series/${s.id}`}
                      className="break-words text-[13px] font-medium leading-5 text-fg-1 transition-colors hover:text-brand-300"
                    >
                      {s.series}
                    </Link>
                    <span className={`shrink-0 text-[11px] ${tone}`}>{label}</span>
                    {s.auto && <span className="chip rounded bg-surface-3 px-1.5 py-0.5 text-[10px]">自动追新</span>}
                  </div>
                  {(() => {
                    const versionText = versionFilterKey(s.subtitle_tags, s.subtitle_effect)
                      ? versionFilterLabel(s.subtitle_tags, s.subtitle_effect) : ''
                    return (
                      <div className="mt-1 truncate text-[11.5px] text-fg-3">
                        {[s.group, s.resolution, versionText, `S${s.season || 1}`, `已提交 ${s.total ?? 0} 条`].filter(Boolean).join(' · ')}
                      </div>
                    )
                  })()}
                  <div className="mt-1 text-[11px] text-fg-4">
                    更新 {relTime(s.last_check)} · 提交 {relTime(s.last_submit)}
                  </div>
                </div>

                {/* 展开指示：此前行可展开但没有任何提示 */}
                <button
                  onClick={() => setOpenId(expanded ? '' : s.id)}
                  aria-expanded={expanded}
                  aria-label={expanded ? '收起详情' : '展开详情'}
                  className="mt-0.5 grid h-9 w-9 shrink-0 place-items-center rounded-lg text-fg-4 transition-colors hover:bg-surface-3 hover:text-fg-1"
                >
                  <Icon
                    name="chevron-down"
                    size={14}
                    className={`transition-transform duration-200 ${expanded ? 'rotate-180' : ''}`}
                  />
                </button>

                <div className="hidden shrink-0 items-center gap-1 md:flex">{actions}</div>
              </div>
              <div className="flex flex-wrap items-center justify-end gap-1 px-3 pb-2 md:hidden">{actions}</div>

              {expanded && (
                <div className="border-t border-line-1 px-3 py-3">
                  <div className="break-all font-mono text-[11px] leading-5 text-fg-3">{s.rss_url}</div>
                  <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-fg-4">
                    <span>创建 {s.created || '—'}</span>
                    <span>最近检查 {s.last_check || '—'}</span>
                    <span>最近提交 {s.last_submit || '—'}</span>
                  </div>
                  {s.last_error && (
                    <div className="mt-2 text-[11px] leading-5 text-state-warn">上次异常：{s.last_error}</div>
                  )}
                </div>
              )}
            </div>
          )
        })}
      </div>

      {/* 编辑订阅 */}
      <Modal
        open={!!editing}
        onClose={() => setEditing(null)}
        title="编辑订阅"
        footer={
          <>
            <button className="btn-ghost" onClick={() => setEditing(null)}>
              取消
            </button>
            <button className="btn-primary min-w-[88px]" disabled={busy === editing?.id} onClick={saveEdit}>
              保存
            </button>
          </>
        }
      >
        <div className="grid grid-cols-2 gap-4">
          <div>
            <label className="label" htmlFor="rss-limit">
              每轮最多转存
            </label>
            <input
              id="rss-limit"
              className="input"
              type="number"
              min={1}
              max={30}
              value={limit}
              onChange={(e) => setLimit(Math.max(1, Math.min(30, Number(e.target.value) || 1)))}
            />
          </div>
          <div>
            <label className="label" htmlFor="rss-season">
              季度
            </label>
            <input
              id="rss-season"
              className="input"
              type="number"
              min={0}
              value={season}
              onChange={(e) => setSeason(Math.max(0, Number(e.target.value) || 1))}
            />
          </div>
          <div>
            <label className="label" htmlFor="rss-edit-group">字幕组筛选</label>
            <input id="rss-edit-group" className="input" value={editGroup} placeholder="留空 = 全部字幕组"
              onChange={(e) => setEditGroup(e.target.value)} />
          </div>
          <div>
            <label className="label" htmlFor="rss-edit-res">分辨率筛选</label>
            <input id="rss-edit-res" className="input" value={editResolution} placeholder="留空 = 全部分辨率"
              onChange={(e) => setEditResolution(e.target.value)} />
          </div>
          <div>
            <label className="label" htmlFor="rss-edit-version">字幕版本</label>
            <select id="rss-edit-version" className="input" value={editVersion} onChange={(e) => setEditVersion(e.target.value)}>
              <option value="">全部版本</option>
              {VERSION_LANGUAGE_TAGS.map(v => <option key={v} value={v}>{v}</option>)}
            </select>
          </div>
          <label className="flex items-center gap-2 self-end pb-2 text-xs text-fg-2">
            <input type="checkbox" checked={editAss} onChange={(e) => setEditAss(e.target.checked)} />
            仅字幕效果 ASS
          </label>
        </div>
      </Modal>

      {/* 新增 RSS */}
      <Modal
        open={addOpen}
        onClose={() => setAddOpen(false)}
        title="新增 RSS"
        footer={
          <>
            <button className="btn-ghost" onClick={() => setAddOpen(false)}>
              取消
            </button>
            <button className="btn-primary min-w-[88px]" disabled={busy === 'add' || !rssUrl.trim()} onClick={addRss}>
              {busy === 'add' ? '解析中…' : '订阅'}
            </button>
          </>
        }
      >
        <label className="label" htmlFor="rss-url">
          Mikan RSS 地址
        </label>
        <input
          id="rss-url"
          className="input font-mono text-[12px]"
          value={rssUrl}
          onChange={(e) => setRssUrl(e.target.value)}
          placeholder="https://mikanani.me/RSS/..."
          onKeyDown={(e) => {
            if (e.key === 'Enter') addRss()
          }}
        />
        <p className="mt-2 text-xs leading-5 text-fg-3">保存后将提交最近最多 3 条匹配的资源，后续按订阅规则追新。</p>
        {addHint && <p className="mt-2 text-[11px] leading-5 text-brand-300">{addHint}</p>}
      </Modal>

      <ConfirmDialog
        open={!!dropTarget}
        title={`移除订阅「${dropTarget?.series || ''}」？`}
        desc="已经转存到 115 的文件不会被删除。"
        confirmText="移除"
        busy={!!busy && busy === dropTarget?.id}
        onConfirm={remove}
        onCancel={() => setDropTarget(null)}
      />
    </div>
  )
}
