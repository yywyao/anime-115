import { useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { useToast } from '../App'
import type { GroupRankItem, Rule } from '../types'
import ConfirmDialog from './ConfirmDialog'
import StateBlock from './StateBlock'
import Icon from './Icon'

interface Draft {
  id?: string
  priority?: number
  name: string
  enabled: boolean
  airing_only: boolean
  groups: string[]
  resolutions: string[]
  subtitles: string[]
  subtitle_tags: string[]
  subtitle_effect: string
  include: string
  exclude: string
  limit_mode: 'new' | 'recent_n'
  recent_n: number
  auto_subscribe: boolean
}

const EXCLUDE_PRESETS = [
  { label: '排除合集', pattern: '\\d+-\\d+' },
  { label: '排除 720p', pattern: '720' },
  { label: '排除 B站源', pattern: '[Bb]ilibili|[Bb]-Global' },
  { label: '排除 Baha', pattern: '[Bb]aha' },
  { label: '排除繁中', pattern: '繁|CHT' },
]
const INCLUDE_PRESETS = [
  { label: '1080p/1080P', pattern: '1080[Pp]' },
  { label: '简体中文', pattern: '简|CHS' },
  { label: 'ASS 字样', pattern: 'ASS' },
]

const RES_OPTIONS = ['1080p', '720p']
const SUB_LABELS: Record<string, string> = { CHS: '简中', CHT: '繁中', JP: '日文', EN: '英文' }
const SUB_LANG_OPTIONS = ['简日', '繁日', '简繁', '简繁日', '简中', '繁中', '日文', '双语', '单语']

function emptyDraft(): Draft {
  return {
    name: '',
    enabled: true,
    airing_only: false,
    groups: [],
    resolutions: [],
    subtitles: [],
    subtitle_tags: [],
    subtitle_effect: '',
    include: '',
    exclude: '',
    limit_mode: 'new',
    recent_n: 1,
    auto_subscribe: true,
  }
}

function toDraft(r: Rule): Draft {
  return {
    id: r.id,
    priority: r.priority,
    name: r.name,
    enabled: r.enabled,
    airing_only: r.airing_only,
    groups: [...(r.groups || [])],
    resolutions: [...(r.resolutions || [])],
    subtitles: [...(r.subtitles || [])],
    subtitle_tags: [...(r.subtitle_tags || [])],
    subtitle_effect: r.subtitle_effect || '',
    include: (r.include || []).join('\n'),
    exclude: (r.exclude || []).join('\n'),
    limit_mode: r.limit_mode,
    recent_n: r.recent_n,
    auto_subscribe: r.auto_subscribe,
  }
}

function splitList(v: string): string[] {
  const out: string[] = []
  for (const line of v.split(/\r?\n/)) {
    const t = line.trim()
    if (t && !out.includes(t)) out.push(t)
  }
  return out
}

function subLabel(v: string) {
  const k = v.toUpperCase()
  return SUB_LABELS[k] ? `${SUB_LABELS[k]} ${k}` : v
}

function summary(r: Rule): string {
  const subParts = [
    ...(r.subtitle_tags || []),
    ...(r.subtitle_effect === 'ass' ? ['ASS 特效'] : []),
    ...(!(r.subtitle_tags || []).length && r.subtitle_effect !== 'ass' ? (r.subtitles || []).map(subLabel) : []),
  ]
  return [
    r.airing_only ? '仅新番' : '全部',
    r.groups.length ? r.groups.join(' > ') : '任意字幕组',
    r.resolutions.length ? r.resolutions.join(' / ') : '任意分辨率',
    subParts.length ? subParts.join(' / ') : '',
    r.limit_mode === 'recent_n' ? `补最近 ${r.recent_n} 集` : '只追新',
    r.include?.length ? `包含 ${r.include.slice(0, 2).join(' / ')}${r.include.length > 2 ? ' …' : ''}` : '',
    r.exclude.length ? `排除 ${r.exclude.slice(0, 2).join(' / ')}${r.exclude.length > 2 ? ' …' : ''}` : '',
  ]
    .filter(Boolean)
    .join(' · ')
}

/** 全局订阅规则：字幕组优先级 + 分辨率 + 字幕分类/效果（不展示统计数字，只给明确选项） */
export default function RulesPanel() {
  const toast = useToast()
  const [rules, setRules] = useState<Rule[]>([])
  const [rank, setRank] = useState<GroupRankItem[]>([])
  const [loaded, setLoaded] = useState(false)
  const [draft, setDraft] = useState<Draft | null>(null)
  const [busy, setBusy] = useState(false)
  const [dropTarget, setDropTarget] = useState<Rule | null>(null)
  const [rankQuery, setRankQuery] = useState('')

  useEffect(() => {
    api
      .rules()
      .then((r) => setRules(r.items || []))
      .catch(() => {})
      .finally(() => setLoaded(true))
    api
      .groupRank(300)
      .then((r) => setRank(r.items || []))
      .catch(() => {})
  }, [])

  const editing = useMemo(() => !!draft, [draft])

  const rankShown = useMemo(() => {
    const q = rankQuery.trim().toLowerCase()
    return rank.filter((it) => !q || it.group.toLowerCase().includes(q))
  }, [rank, rankQuery])

  function addGroup(g: string) {
    const name = g.trim()
    if (!name || !draft) return
    if (draft.groups.includes(name)) return
    setDraft({ ...draft, groups: [...draft.groups, name] })
  }

  function moveGroup(i: number, dir: -1 | 1) {
    if (!draft) return
    const j = i + dir
    if (j < 0 || j >= draft.groups.length) return
    const gs = [...draft.groups]
    ;[gs[i], gs[j]] = [gs[j], gs[i]]
    setDraft({ ...draft, groups: gs })
  }

  function removeGroup(i: number) {
    if (!draft) return
    setDraft({ ...draft, groups: draft.groups.filter((_, idx) => idx !== i) })
  }

  function toggleRes(raw: string) {
    if (!draft) return
    const cur = draft.resolutions
    setDraft({ ...draft, resolutions: cur.includes(raw) ? cur.filter((x) => x !== raw) : [...cur, raw] })
  }

  function toggleSubTag(raw: string) {
    if (!draft) return
    const cur = draft.subtitle_tags
    setDraft({ ...draft, subtitle_tags: cur.includes(raw) ? cur.filter((x) => x !== raw) : [...cur, raw] })
  }

  function toggleEffect() {
    if (!draft) return
    setDraft({ ...draft, subtitle_effect: draft.subtitle_effect === 'ass' ? '' : 'ass' })
  }

  function addPattern(field: 'include' | 'exclude', pattern: string) {
    if (!draft) return
    const cur = splitList(draft[field])
    if (cur.includes(pattern)) return
    setDraft({ ...draft, [field]: [...cur, pattern].join('\n') })
  }

  async function save() {
    if (!draft) return
    if (!draft.name.trim()) {
      toast.push('请填写规则名称', 'err')
      return
    }
    setBusy(true)
    try {
      const res = await api.saveRule({
        id: draft.id,
        priority: draft.priority,
        name: draft.name.trim(),
        enabled: draft.enabled,
        airing_only: draft.airing_only,
        groups: draft.groups,
        resolutions: draft.resolutions,
        subtitles: draft.subtitles,
        subtitle_tags: draft.subtitle_tags,
        subtitle_effect: draft.subtitle_effect,
        include: splitList(draft.include),
        exclude: splitList(draft.exclude),
        limit_mode: draft.limit_mode,
        recent_n: draft.recent_n,
        auto_subscribe: draft.auto_subscribe,
      })
      setRules(res.items || [])
      setDraft(null)
      toast.push('规则已保存', 'ok')
    } catch (e: any) {
      toast.push(e?.message || '保存失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  async function toggle(r: Rule) {
    try {
      const res = await api.saveRule({ ...r, enabled: !r.enabled })
      setRules(res.items || [])
    } catch (e: any) {
      toast.push(e?.message || '操作失败', 'err')
    }
  }

  async function move(i: number, dir: -1 | 1) {
    const j = i + dir
    if (j < 0 || j >= rules.length) return
    const ids = rules.map((r) => r.id)
    ;[ids[i], ids[j]] = [ids[j], ids[i]]
    setBusy(true)
    try {
      const res = await api.reorderRules(ids)
      setRules(res.items || [])
    } catch (e: any) {
      toast.push(e?.message || '排序失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  async function del() {
    const id = dropTarget?.id
    if (!id) return
    setBusy(true)
    try {
      const res = await api.deleteRule(id)
      setRules(res.items || [])
      setDropTarget(null)
      toast.push('已删除规则', 'ok')
    } catch (e: any) {
      toast.push(e?.message || '删除失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  const iconBtn =
    'grid h-8 w-7 place-items-center rounded-md text-fg-3 transition-colors hover:bg-surface-3 hover:text-fg-1 disabled:opacity-20'

  return (
    <div>
      <div className="mb-4 flex items-center justify-between">
        <h2 className="section-title">规则列表</h2>
        {!editing && (
          <button className="btn-primary btn-sm" onClick={() => setDraft(emptyDraft())}>
            新建规则
          </button>
        )}
      </div>

      {draft && (
        <div className="card mb-5 !p-4 sm:!p-5">
          <div className="mb-4 flex items-center justify-between">
            <div className="text-[14px] font-semibold text-fg-1">{draft.id ? '编辑规则' : '新建规则'}</div>
            <button className="text-[12px] text-fg-3 transition-colors hover:text-fg-1" onClick={() => setDraft(null)}>
              取消
            </button>
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="space-y-4">
              <div>
                <label className="label" htmlFor="rule-name">
                  名称
                </label>
                <input
                  id="rule-name"
                  className="input"
                  value={draft.name}
                  onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                  placeholder="例如：优先 ANi 1080p"
                />
              </div>

              <div className="text-[11.5px] font-semibold text-fg-2">匹配条件</div>
              <div>
                <span className="label">字幕组优先级（从高到低，按顺序匹配）</span>
                {draft.groups.length === 0 ? (
                  <div className="rounded-lg bg-surface-2 px-3 py-2.5 text-[12px] text-fg-4">
                    还没有选择字幕组 · 从下方列表中点选
                  </div>
                ) : (
                  <div className="flex flex-col gap-1.5">
                    {draft.groups.map((g, i) => (
                      <div key={g} className="flex items-center gap-2 rounded-lg bg-surface-2 px-2.5 py-1.5">
                        <span className="grid h-5 w-5 shrink-0 place-items-center rounded-full bg-brand-500/25 text-[10.5px] font-semibold text-brand-100">
                          {i + 1}
                        </span>
                        <span className="min-w-0 flex-1 truncate text-[12.5px] text-fg-1">{g}</span>
                        <button
                          className={iconBtn}
                          disabled={i === 0}
                          onClick={() => moveGroup(i, -1)}
                          aria-label={`把 ${g} 上移`}
                        >
                          <Icon name="chevron-up" size={14} />
                        </button>
                        <button
                          className={iconBtn}
                          disabled={i === draft.groups.length - 1}
                          onClick={() => moveGroup(i, 1)}
                          aria-label={`把 ${g} 下移`}
                        >
                          <Icon name="chevron-down" size={14} />
                        </button>
                        <button
                          className="grid h-8 w-7 place-items-center rounded-md text-fg-3 transition-colors hover:bg-red-500/15 hover:text-red-300"
                          onClick={() => removeGroup(i)}
                          aria-label={`移除 ${g}`}
                        >
                          <Icon name="trash" size={14} />
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              <div>
                <span className="label">分辨率</span>
                <div className="flex flex-wrap gap-1.5">
                  {RES_OPTIONS.map((r) => (
                    <button
                      key={r}
                      type="button"
                      onClick={() => toggleRes(r)}
                      aria-pressed={draft.resolutions.includes(r)}
                      className={draft.resolutions.includes(r) ? 'opt-chip-on' : 'opt-chip'}
                    >
                      {r}
                    </button>
                  ))}
                </div>
              </div>

              <div className="text-[11.5px] font-semibold text-fg-2">字幕筛选</div>
              <div>
                <span className="label">字幕语言（可多选，命中任一即可）</span>
                <div className="flex flex-wrap gap-1.5">
                  {SUB_LANG_OPTIONS.map((v) => (
                    <button
                      key={v}
                      type="button"
                      onClick={() => toggleSubTag(v)}
                      aria-pressed={draft.subtitle_tags.includes(v)}
                      className={draft.subtitle_tags.includes(v) ? 'opt-chip-on' : 'opt-chip'}
                    >
                      {v}
                    </button>
                  ))}
                </div>
                <div className="mt-1.5 text-[11px] leading-4 text-fg-4">
                  简日 / 繁日 / 简繁 等表示一条字幕包含的语言组合；双语=两种语言，单语=只含一种语言。
                </div>
              </div>

              <div>
                <span className="label">字幕效果</span>
                <div className="flex flex-wrap gap-1.5">
                  <button
                    type="button"
                    onClick={toggleEffect}
                    aria-pressed={draft.subtitle_effect === 'ass'}
                    className={draft.subtitle_effect === 'ass' ? 'opt-chip-on' : 'opt-chip'}
                  >
                    ASS / 特效字幕
                  </button>
                </div>
                <div className="mt-1.5 text-[11px] leading-4 text-fg-4">
                  仅匹配带 ASS 或特效标注的资源；ASS 字幕通常效果更好，但不绝对等同于特效字幕。
                </div>
              </div>
            </div>

            <div className="space-y-4">
              <div>
                <label className="label" htmlFor="rule-limit-mode">
                  集数策略
                </label>
                <div className="flex items-center gap-2">
                  <select
                    id="rule-limit-mode"
                    className="input !w-auto flex-1"
                    value={draft.limit_mode}
                    onChange={(e) =>
                      setDraft({ ...draft, limit_mode: e.target.value === 'recent_n' ? 'recent_n' : 'new' })
                    }
                  >
                    <option value="new">只追新</option>
                    <option value="recent_n">补最近 N 集</option>
                  </select>
                  {draft.limit_mode === 'recent_n' && (
                    <input
                      type="number"
                      min={1}
                      max={30}
                      aria-label="补最近几集"
                      className="input !w-[78px]"
                      value={draft.recent_n}
                      onChange={(e) =>
                        setDraft({ ...draft, recent_n: Math.max(1, Math.min(30, Number(e.target.value) || 1)) })
                      }
                    />
                  )}
                </div>
              </div>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <label className="label !mb-0" htmlFor="rule-exclude">
                  标题正则过滤
                </label>
                <span className="text-[11px] text-fg-4">一条一行，忽略大小写</span>
              </div>
              <div>
                <label className="mb-1.5 block text-[12px] text-fg-2" htmlFor="rule-include">
                  包含规则（命中任一即可，留空不限制）
                </label>
                <textarea
                  id="rule-include"
                  className="input min-h-[68px] resize-y !py-2 font-mono text-[12px] leading-5"
                  value={draft.include}
                  onChange={(e) => setDraft({ ...draft, include: e.target.value })}
                  placeholder="例如：1080[Pp]"
                />
                <div className="mt-1.5 flex flex-wrap gap-1.5">
                  {INCLUDE_PRESETS.map((p) => (
                    <button
                      key={p.label}
                      type="button"
                      className="filter-chip"
                      onClick={() => addPattern('include', p.pattern)}
                    >
                      + {p.label}
                    </button>
                  ))}
                </div>
              </div>
              <div>
                <label className="mb-1.5 block text-[12px] text-fg-2" htmlFor="rule-exclude">
                  排除规则（命中任一即过滤）
                </label>
                <textarea
                  id="rule-exclude"
                  className="input min-h-[68px] resize-y !py-2 font-mono text-[12px] leading-5"
                  value={draft.exclude}
                  onChange={(e) => setDraft({ ...draft, exclude: e.target.value })}
                  placeholder={'例如：720\n[Bb]aha\n\\d+-\\d+'}
                />
                <div className="mt-1.5 flex flex-wrap gap-1.5">
                  {EXCLUDE_PRESETS.map((p) => (
                    <button
                      key={p.label}
                      type="button"
                      className="filter-chip"
                      onClick={() => addPattern('exclude', p.pattern)}
                    >
                      + {p.label}
                    </button>
                  ))}
                </div>
              </div>
              <div className="text-[11px] leading-4 text-fg-4">
                支持正则表达式；包含与排除同时存在时，先满足包含再应用排除。
              </div>
              <div className="text-[11.5px] font-semibold text-fg-2">执行策略</div>
              <div className="flex flex-wrap items-center gap-5 text-[12.5px] text-fg-2">
                <label className="inline-flex cursor-pointer items-center gap-2">
                  <input
                    type="checkbox"
                    checked={draft.airing_only}
                    onChange={(e) => setDraft({ ...draft, airing_only: e.target.checked })}
                    className="accent-brand-400"
                  />
                  仅新番
                </label>
                <label className="inline-flex cursor-pointer items-center gap-2">
                  <input
                    type="checkbox"
                    checked={draft.enabled}
                    onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })}
                    className="accent-brand-400"
                  />
                  启用
                </label>
                <label className="inline-flex cursor-pointer items-center gap-2">
                  <input
                    type="checkbox"
                    checked={draft.auto_subscribe}
                    onChange={(e) => setDraft({ ...draft, auto_subscribe: e.target.checked })}
                    className="accent-brand-400"
                  />
                  自动订阅
                </label>
              </div>
              <div className="flex justify-end gap-2 pt-1">
                <button className="btn-ghost btn-sm" disabled={busy} onClick={() => setDraft(null)}>
                  取消
                </button>
                <button className="btn-primary btn-sm min-w-[96px]" disabled={busy} onClick={save}>
                  {busy ? '保存中…' : '保存规则'}
                </button>
              </div>
            </div>
          </div>

          {/* 选择字幕组（只列名字，不展示统计数字） */}
          <div className="mt-5 rounded-xl bg-surface-0/60 p-3.5">
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
              <div className="text-[12.5px] font-medium text-fg-2">选择字幕组（点击加入上方优先级）</div>
              <input
                className="input !w-full !py-1.5 !text-[12px] sm:!w-[200px]"
                value={rankQuery}
                onChange={(e) => setRankQuery(e.target.value)}
                placeholder="搜索字幕组"
                aria-label="搜索字幕组"
              />
            </div>
            {rankShown.length === 0 ? (
              <div className="py-3 text-[12px] text-fg-4">暂无可选字幕组</div>
            ) : (
              <div className="grid max-h-[260px] grid-cols-1 gap-1 overflow-y-auto pr-1 sm:grid-cols-2">
                {rankShown.map((it) => {
                  const picked = draft.groups.includes(it.group)
                  return (
                    <button
                      key={it.group}
                      type="button"
                      onClick={() => addGroup(it.group)}
                      aria-pressed={picked}
                      className={`flex items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors ${
                        picked ? 'bg-brand-500/10' : 'hover:bg-surface-3'
                      }`}
                    >
                      <span className="min-w-0 flex-1 truncate text-[12px] text-fg-2">{it.group}</span>
                      <span className="grid h-5 w-5 shrink-0 place-items-center text-fg-3">
                        <Icon name={picked ? 'check' : 'plus'} size={14} />
                      </span>
                    </button>
                  )
                })}
              </div>
            )}
          </div>
        </div>
      )}

      {loaded && rules.length === 0 && !draft && (
        <StateBlock
          kind="empty"
          title="还没有规则"
          desc="规则决定订阅时优先选哪个字幕组、哪种分辨率和字幕类型。新建一条试试。"
          action={
            <button className="btn-primary btn-sm" onClick={() => setDraft(emptyDraft())}>
              新建规则
            </button>
          }
        />
      )}

      <div className="flex flex-col gap-1">
        {rules.map((r, i) => (
          <div
            key={r.id}
            className={`list-row flex flex-col gap-2 px-3 py-3 md:flex-row md:items-center md:gap-3 ${
              r.enabled ? '' : 'opacity-50'
            }`}
          >
            <div className="flex min-w-0 flex-1 items-center gap-3">
              <span className="w-5 shrink-0 text-center text-[11px] tabular-nums text-fg-4">{i + 1}</span>
              <div className="min-w-0 flex-1">
                <div className="truncate text-[13.5px] font-medium text-fg-1">{r.name}</div>
                <div className="mt-0.5 truncate text-[11.5px] text-fg-3">{summary(r)}</div>
              </div>
            </div>
            <div className="flex shrink-0 flex-wrap items-center gap-0.5 pl-8 text-[11.5px] md:justify-end md:pl-0">
              <button
                className={iconBtn}
                disabled={busy || i === 0}
                title="上移"
                aria-label={`把规则「${r.name}」上移`}
                onClick={() => move(i, -1)}
              >
                <Icon name="chevron-up" size={14} />
              </button>
              <button
                className={iconBtn}
                disabled={busy || i === rules.length - 1}
                title="下移"
                aria-label={`把规则「${r.name}」下移`}
                onClick={() => move(i, 1)}
              >
                <Icon name="chevron-down" size={14} />
              </button>
              <button className="row-action" onClick={() => toggle(r)} title={r.enabled ? '停用' : '启用'}>
                {r.enabled ? '停用' : '启用'}
              </button>
              <button className="row-action" onClick={() => setDraft(toDraft(r))}>
                编辑
              </button>
              <button className="row-action-danger" onClick={() => setDropTarget(r)}>
                删除
              </button>
            </div>
          </div>
        ))}
      </div>

      <ConfirmDialog
        open={!!dropTarget}
        title={`删除规则「${dropTarget?.name || ''}」？`}
        desc="删除后无法恢复，已经用这条规则订阅的番剧不受影响。"
        confirmText="删除"
        busy={busy}
        onConfirm={del}
        onCancel={() => setDropTarget(null)}
      />
    </div>
  )
}
