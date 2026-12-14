// Adapted from the Seanime v3.10.5 Auto Downloader (GPL-3.0).
import React, { useRef, useState } from 'react'
import { BiDotsVerticalRounded, BiDownload, BiTrash } from 'react-icons/bi'
import { FaSquareRss } from 'react-icons/fa6'
import { LuCopy, LuPencil, LuPlus } from 'react-icons/lu'
import { useQuery } from '@tanstack/react-query'
import { Badge } from '@/components/ui/badge'
import { Button, IconButton } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { DropdownMenu, DropdownMenuItem } from '@/components/ui/dropdown-menu'
import { Switch } from '@/components/ui/switch'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { TextInput } from '@/components/ui/text-input'
import { useCatalogueCards } from '../browse-data'
import { MediaPoster } from '../discover/discover-page-header'
import { SettingsCard } from '../settings/settings-card'
import { api, post, usePolling } from './api.js'
import { initialRules, ReleaseInfo, RulesEditor } from './tracking.jsx'
import { Modal, Notice } from './ui.jsx'

const endpoint = '/auto-downloader'
const sourceNames = { mikan: '蜜柑计划', garden: 'Anime Garden' }
const targetNames = { cloud: '115 网盘', vps: '115 网盘 → VPS' }
const statuses = {
    WAITING: '等待优选', REVIEW: '待确认', APPROVED: '已确认', PENDING: '准备转存',
    TRANSFERRING: '转存中', NAMING_REVIEW: '待核对文件名', ORGANIZING: '整理中',
    WAITING_VPS: '等待下载到 VPS', DOWNLOADING: '下载到 VPS 中', CLOUD_READY: '已存入 115',
    VPS_READY: '已下载到 VPS', UNCERTAIN: '待核实提交结果', ERROR: '提交失败', APPROVED_ERROR: '提交失败',
    FAILED: '任务失败', BASELINE: '创建前资源', DUPLICATE: '已有或重复', FILTERED: '已筛除',
    DISMISSED: '已移除', CANCELED: '已停止',
}
const historyStates = new Set(['CLOUD_READY', 'VPS_READY', 'CANCELED', 'DISMISSED', 'BASELINE', 'DUPLICATE', 'FILTERED'])
const priority = { REVIEW: 0, FAILED: 1, APPROVED_ERROR: 1, ERROR: 1, UNCERTAIN: 1, NAMING_REVIEW: 2 }
const inputClass = 'form-input mt-1 min-w-0 w-full'
const grid = 'grid min-w-0 gap-3 md:grid-cols-2'
const tabContent = 'space-y-4 pt-4 animate-in fade-in-0 duration-300'
const date = seconds => seconds ? new Date(seconds * 1000).toLocaleString('zh-CN', { dateStyle: 'short', timeStyle: 'short' }) : ''
const seriesTitle = item => item?.homeTitle || item?.title || item?.series_title || ''
const seriesId = item => String(item?.canonical_id || item?.id || '')

function action(name, extras = {}) {
    return post(endpoint, { action: name, ...extras })
}

function SelectField({ label, children, ...props }) {
    return <label className="block min-w-0 text-sm">{label}<select className={inputClass} {...props}>{children}</select></label>
}

function TextField({ label, ...props }) {
    return <TextInput label={label} {...props} />
}

function SourceField({ value, onChange, label = '资源来源', inherit = true }) {
    return <fieldset className="rounded-[--radius] border border-[--border] px-3 pb-3">
        <legend className="px-1 text-sm font-medium">{label}</legend>
        <div className="flex flex-wrap gap-x-4 gap-y-1">
            {Object.entries(sourceNames).map(([key, name]) => <label key={key} className="flex min-h-9 items-center gap-2 text-sm">
                <input type="checkbox" checked={value.includes(key)} onChange={event => onChange(event.target.checked
                    ? [...value, key] : value.filter(source => source !== key))} />{name}
            </label>)}
        </div>
        {value.length === 2 && <div className="flex flex-wrap items-center gap-2 text-sm">
            <span>{value.map(key => sourceNames[key]).join(' → ')}</span>
            <Button size="sm" intent="gray-basic" onClick={() => onChange([...value].reverse())}>交换优先级</Button>
        </div>}
        {inherit && !value.length && <p className="text-sm text-[--muted]">沿用默认来源</p>}
    </fieldset>
}

function FormatConditions({ value, onChange }) {
    function update(index, detail) {
        onChange(value.map((row, i) => i === index ? { ...row, ...detail } : row))
    }
    return <details className="rounded-[--radius] border border-[--border] p-3">
        <summary className="cursor-pointer text-sm font-medium">格式条件</summary>
        <div className="mt-3 space-y-3">
            {value.map((row, index) => <div key={index} className="grid items-end gap-2 rounded-md bg-[--subtle] p-2 sm:grid-cols-[minmax(0,1fr)_7rem_5rem_auto]">
                <TextField label="匹配词" value={row.term} maxLength={100} onChange={e => update(index, { term: e.target.value })} />
                <SelectField label="操作" value={row.action} onChange={e => update(index, { action: e.target.value })}>
                    <option value="score">计分</option><option value="require">必须匹配</option><option value="block">匹配则排除</option>
                </SelectField>
                {row.action === 'score' && <TextField label="分值" type="number" min="-1000" max="1000" value={row.score}
                    onChange={e => update(index, { score: Number(e.target.value) })} />}
                <IconButton intent="alert-basic" size="sm" title="删除条件" aria-label="删除条件" icon={<BiTrash />}
                    onClick={() => onChange(value.filter((_, i) => i !== index))} />
                <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={row.regex}
                    onChange={e => update(index, { regex: e.target.checked })} />正则表达式</label>
            </div>)}
            <Button size="sm" intent="gray-basic" leftIcon={<LuPlus />} disabled={value.length >= 20}
                onClick={() => onChange([...value, { term: '', action: 'score', score: 0, regex: false }])}>添加条件</Button>
        </div>
    </details>
}

function FilterFields({ form, update, groups, allGroups, inherited = {}, profile }) {
    const effective = { ...initialRules, ...inherited, ...form.rules }
    function updateRules(next) {
        const changed = Object.fromEntries(Object.entries(next).filter(([key, item]) => item !== effective[key] && key !== 'season'))
        update({ rules: { ...form.rules, ...changed } })
    }
    return <>
        <SourceField value={form.providers || []} onChange={providers => update({ providers })} />
        <details className="rounded-[--radius] border border-[--border] p-3">
            <summary className="cursor-pointer text-sm font-medium">字幕组、质量和关键词</summary>
            <div className="mt-2"><RulesEditor value={effective} onChange={updateRules} groups={groups} allGroups={allGroups} automation profile={profile} /></div>
        </details>
        <fieldset className="rounded-[--radius] border border-[--border] px-3 pb-3">
            <legend className="px-1 text-sm font-medium">大小和分数</legend>
            <div className={grid}>
                <TextField label="最小大小" maxLength={30} placeholder="500 MB" value={form.min_size ?? ''} onChange={e => update({ min_size: e.target.value })} />
                <TextField label="最大大小" maxLength={30} placeholder="2 GiB" value={form.max_size ?? ''} onChange={e => update({ max_size: e.target.value })} />
                <TextField label="最少做种数" title="仅已标注做种数的资源可通过该条件" type="number" min="0" max="100000"
                    value={form.min_seeders ?? ''} onChange={e => update({ min_seeders: Number(e.target.value) })} />
                <TextField label="最低格式分" type="number" min="0" max="100000" value={form.minimum_score ?? ''}
                    onChange={e => update({ minimum_score: Number(e.target.value) })} />
                <TextField label="跳过等待所需分数" type="number" min="0" max="100000" value={form.skip_delay_score ?? ''}
                    onChange={e => update({ skip_delay_score: Number(e.target.value) })} />
            </div>
        </fieldset>
        <FormatConditions value={form.conditions || []} onChange={conditions => update({ conditions })} />
    </>
}

function NamingFields({ value, update, form, updateForm, targets, downloadsToVps }) {
    return <details className="rounded-[--radius] border border-[--border] p-3">
        <summary className="cursor-pointer text-sm font-medium">目录和文件名</summary>
        <div className="mt-3 space-y-3">
            <SelectField label="115 媒体库目录" value={form.cloud_directory_id || ''}
                onChange={e => updateForm({ cloud_directory_id: e.target.value })}>
                <option value="">沿用全局目录</option>
                {(targets?.cloud || []).map(root => <option key={root.id} value={root.id}>{root.name}</option>)}
            </SelectField>
            {downloadsToVps && <SelectField label="VPS 媒体库目录" value={form.vps_root_id || ''}
                onChange={e => updateForm({ vps_root_id: e.target.value })}>
                <option value="">沿用全局目录</option>
                {(targets?.vps || []).map(root => <option key={root.id} value={root.id}>{root.name}</option>)}
            </SelectField>}
            <Switch label="自定义整理方式" value={!!value} onValueChange={enabled => update(enabled ? { mode: 'default', directory_mode: 'series' } : null)} />
            {value && <>
                <div className={grid}>
                    <SelectField label="文件名" value={value.mode || 'default'} onChange={e => update({ ...value, mode: e.target.value })}>
                        <option value="default">默认</option><option value="standard">标准</option><option value="full">完整</option>
                        <option value="original">原名</option><option value="custom">自定义模板</option>
                    </SelectField>
                    <SelectField label="专用作品目录" value={value.directory_mode || 'series'} onChange={e => update({ ...value, directory_mode: e.target.value })}>
                        <option value="series">作品目录</option><option value="season">按季建子目录</option><option value="custom">自定义子目录</option>
                    </SelectField>
                </div>
                {value.mode === 'custom' && <TextField label="文件名模板" placeholder="{series_zh} - {season_number}{episode}" maxLength={240}
                    value={value.template || ''} onChange={e => update({ ...value, template: e.target.value })} />}
                {value.directory_mode === 'custom' && <TextField label="子目录模板" placeholder="{season_number}" maxLength={160}
                    value={value.directory_template || ''} onChange={e => update({ ...value, directory_template: e.target.value })} />}
            </>}
            {downloadsToVps && <TextField label="VPS 下载子目录" maxLength={80} value={form.vps_subdirectory || ''}
                placeholder="留空时沿用已整理的作品和季度目录" onChange={e => updateForm({ vps_subdirectory: e.target.value })} />}
        </div>
    </details>
}

function WorkPicker({ selected, update, multiple, locked }) {
    const [text, setText] = useState('')
    const [term, setTerm] = useState('')
    const { data, isFetching, error } = useQuery({
        queryKey: ['auto-downloader-work-search', term], enabled: !!term && !locked,
        queryFn: ({ signal }) => api('/subscriptions/search?' + new URLSearchParams({ q: term }), { signal }),
    })
    return <section className="space-y-2" aria-label="选择动漫">
        {selected.length > 0 && <div className="flex flex-wrap gap-2">
            {selected.map(item => <Badge size="md" key={seriesId(item)} intent="gray">
                {seriesTitle(item)}{!locked && <button type="button" className="ml-2 p-0.5" aria-label={'移除 ' + seriesTitle(item)}
                    onClick={() => update(selected.filter(work => seriesId(work) !== seriesId(item)))}>×</button>}
            </Badge>)}
        </div>}
        {!locked && (multiple || selected.length === 0) && <>
            <form className="flex min-w-0 items-end gap-2" onSubmit={e => { e.preventDefault(); setTerm(text.trim()) }}>
                <div className="min-w-0 flex-1"><TextField label="搜索动漫" type="search" maxLength={100} value={text}
                    onChange={e => setText(e.target.value)} required /></div>
                <Button type="submit" intent="gray-basic" loading={isFetching}>搜索</Button>
            </form>
            {error && <Notice error={error.message} />}
            {term && !isFetching && !error && !(data?.results || []).length && <p className="text-sm text-[--muted]">没有匹配的动漫</p>}
            <div className="grid max-h-56 gap-1 overflow-y-auto">
                {(data?.results || []).filter(work => seriesId(work) && !work.needs_season && !selected.some(item => seriesId(item) === seriesId(work))).map(work =>
                    <Button size="sm" intent="gray-basic" key={seriesId(work)} className="justify-start text-left"
                        disabled={selected.length >= 20} onClick={() => update(multiple ? [...selected, work] : [work])}>
                        <span className="truncate">{seriesTitle(work)}</span>{work.tmdb_season > 1 && <span>第 {work.tmdb_season} 季</span>}
                    </Button>)}
            </div>
        </>}
    </section>
}

function PreviewResults({ series }) {
    return <section className="space-y-3" aria-label="匹配结果">
        {series.map(work => <div key={work.work_id} className="space-y-2 rounded-[--radius] border border-[--border] p-3">
            <div className="flex flex-wrap items-center gap-2"><strong>{work.title}</strong>
                <Badge size="sm" intent="gray">匹配 {work.items.filter(item => item.admitted).length} / {work.items.length}</Badge>
            </div>
            {work.source_errors?.map(row => <Notice key={row.provider} error={sourceNames[row.provider] + '：' + row.message} />)}
            {work.items.length === 0 && <p className="text-sm text-[--muted]">暂无资源</p>}
            <div className="max-h-64 space-y-2 overflow-y-auto">
                {work.items.slice(0, 50).map(item => <article key={item.key} className="min-w-0 space-y-1 border-t border-[--border] pt-2 text-sm">
                    <div className="break-words font-medium">{item.title}</div><ReleaseInfo release={item.release} />
                    <div className="text-[--muted]">{item.reason || (item.baseline ? '符合规则 · 创建前资源' : '符合规则')} · {item.score} 分{item.provider && ' · ' + sourceNames[item.provider]}</div>
                </article>)}
            </div>
        </div>)}
    </section>
}

function RuleDialog({ editor, profiles, allGroups, targets, close, saved }) {
    const { item, kind } = editor
    const isEdit = kind === 'edit'
    const [form, setForm] = useState(() => ({ enabled: true, mode: 'default', episode_mode: 'recent', rules: {},
        ...item?.input, ...(kind === 'copy' ? { enabled: false, include_existing: false, name: item.input.name ? item.input.name + '（副本）' : '' } : {}) }))
    const [selected, setSelected] = useState(() => item ? [{ id: item.work_id, title: item.title }] : [])
    const [episodeText, setEpisodeText] = useState((form.episodes || []).join(', '))
    const [preview, setPreview] = useState(null)
    const [lastPreview, setLastPreview] = useState(null)
    const [busy, setBusy] = useState('')
    const [error, setError] = useState('')
    const [revision, setRevision] = useState(0)
    const previewRef = useRef(null)
    const work = selected.length === 1 ? seriesId(selected[0]) : ''
    const { data: sourceOptions } = useQuery({
        queryKey: ['auto-downloader-work-groups', work], enabled: !!work,
        queryFn: ({ signal }) => api('/subscriptions/options?' + new URLSearchParams({ work_id: work }), { signal }),
    })

    const selectedProfile = profiles.find(profile => profile.id === form.profile_id)
    const inherited = Object.assign({}, ...profiles.filter(profile => profile.global && profile !== selectedProfile).map(p => p.rules), selectedProfile?.rules)
    const groups = new Map((sourceOptions?.groups || []).map(group => [String(group.id), group]))
    for (const series of lastPreview?.series ?? []) {
        for (const releaseItem of series.items) {
            const { group_id: id, group: name } = releaseItem.release
            if (id && name && !groups.has(id)) groups.set(id, { id, name })
        }
    }

    function invalidate() { setRevision(value => value + 1); setPreview(null) }
    function update(detail) { setForm(current => ({ ...current, ...detail })); invalidate() }
    function updateWorks(works) { setSelected(works); setLastPreview(null); invalidate() }

    async function run(save) {
        const tokens = episodeText.trim().split(/[\s,，、]+/).filter(Boolean)
        if (form.episode_mode === 'selected' && (!tokens.length || tokens.some(token => !/^\d{1,4}$/.test(token)))) {
            setError('请输入指定集数，使用逗号分隔')
            return
        }
        const options = { ...form, work_ids: selected.map(seriesId), episodes: form.episode_mode === 'selected' ? tokens.map(Number) : [] }
        const extra = { data: options, ...(isEdit ? { id: item.id } : {}) }
        setBusy(save ? 'save' : 'preview')
        setError('')
        try {
            if (save) {
                await action('save', { ...extra, token: preview.result.token })
                saved()
            } else {
                const result = await action('preview', extra)
                setPreview({ result, revision })
                setLastPreview(result)
                requestAnimationFrame(() => previewRef.current?.scrollIntoView({ block: 'nearest' }))
            }
        } catch (err) {
            setError(err.message)
        } finally {
            setBusy('')
        }
    }

    return <Modal title={isEdit ? '编辑规则' : kind === 'batch' ? '批量新建规则' : kind === 'copy' ? '复制规则' : '新建规则'} close={close}
        footer={<div className="flex flex-wrap justify-end gap-2">
            <Button intent="gray-basic" disabled={!!busy || !selected.length} loading={busy === 'preview'} onClick={() => run(false)}>预览匹配</Button>
            <Button intent="primary" disabled={!!busy || !preview || preview.revision !== revision} loading={busy === 'save'} onClick={() => run(true)}>保存规则</Button>
        </div>}>
        <div className="space-y-3" inert={!!busy}>
            {error && <Notice error={error} />}
            <Switch label="启用该规则" value={form.enabled} onValueChange={enabled => update({ enabled })} />
            <WorkPicker selected={selected} update={updateWorks} locked={isEdit} multiple={kind === 'batch'} />
            <div className={grid}>
                <TextField label="规则名称" value={form.name || ''} maxLength={100} placeholder="可选" onChange={e => update({ name: e.target.value })} />
                <SelectField label="保存位置" value={form.rules.storage_target ?? inherited.storage_target ?? ''}
                    onChange={e => update({ rules: { ...form.rules, storage_target: e.target.value || null, download_to_vps: e.target.value === 'vps' } })}>
                    <option value="">默认（115 网盘）</option><option value="cloud">115 网盘</option><option value="vps">115 网盘 → VPS</option>
                </SelectField>
                <SelectField label="下载方式" value={form.mode} onChange={e => update({ mode: e.target.value })}>
                    <option value="default">沿用默认</option><option value="review">确认后转存</option><option value="auto">自动转存</option>
                </SelectField>
                <TextField label="规则优先级" type="number" min="-100" max="100" value={form.priority ?? 0}
                    onChange={e => update({ priority: Number(e.target.value) })} />
            </div>
            <NamingFields value={form.naming_template} update={naming_template => update({ naming_template })}
                form={form} updateForm={update} targets={targets}
                downloadsToVps={(form.rules.storage_target ?? inherited.storage_target) === 'vps'} />
            <fieldset className="rounded-[--radius] border border-[--border] px-3 pb-3">
                <legend className="px-1 text-sm font-medium">标题与集数</legend>
                <div className={grid}>
                    <TextField label="标题须包含" placeholder="按已关联作品匹配" maxLength={150} value={form.comparison_title || ''}
                        onChange={e => update({ comparison_title: e.target.value })} />
                    <SelectField label="剧集范围" value={form.episode_mode} onChange={e => update({ episode_mode: e.target.value })}>
                        <option value="recent">未看过的新剧集</option><option value="selected">指定集数</option>
                    </SelectField>
                    {form.episode_mode === 'selected' && <TextField label="指定集数" placeholder="1, 3, 5" value={episodeText}
                        onChange={e => { setEpisodeText(e.target.value); invalidate() }} />}
                </div>
                <label className="mt-2 flex items-center gap-2 text-sm"><input type="checkbox" checked={!!form.include_existing}
                    onChange={e => update({ include_existing: e.target.checked })} />同时检查现有资源</label>
            </fieldset>
            <SelectField label="配置方案" value={form.profile_id || ''} onChange={e => update({ profile_id: e.target.value })}>
                <option value="">默认方案</option>{profiles.map(profile => <option key={profile.id} value={profile.id}>{profile.name}</option>)}
            </SelectField>
            <FilterFields form={form} update={update} groups={[...groups.values()]} allGroups={allGroups} inherited={inherited} />
            {preview && <div ref={previewRef}><PreviewResults series={preview.result.series} /></div>}
        </div>
    </Modal>
}

function ProfileDialog({ profile, allGroups, close, saved }) {
    const [form, setForm] = useState(() => {
        if (!profile) return { name: '', global: false, rules: {} }
        const { id, ...data } = profile
        return data
    })
    const [busy, setBusy] = useState(false)
    const [error, setError] = useState('')
    const update = detail => setForm(value => ({ ...value, ...detail }))
    async function save() {
        setBusy(true)
        setError('')
        try { await action('profile', { ...(profile ? { id: profile.id } : {}), data: form }); saved() }
        catch (err) { setError(err.message) }
        finally { setBusy(false) }
    }
    return <Modal title={profile ? '编辑配置方案' : '新建配置方案'} close={close}
        footer={<Button intent="primary" loading={busy} disabled={busy || !form.name.trim()} onClick={save}>保存方案</Button>}>
        <div className="space-y-3" inert={busy}>
            {error && <Notice error={error} />}
            <TextField label="方案名称" value={form.name} maxLength={100} onChange={e => update({ name: e.target.value })} />
            <Switch label="应用到所有规则" value={form.global} onValueChange={global => update({ global })} />
            <FilterFields form={form} update={update} groups={allGroups} allGroups={allGroups} profile />
        </div>
    </Modal>
}

function SettingsPanel({ settings, save, busy }) {
    const [value, setValue] = useState(settings)
    const set = detail => setValue(current => ({ ...current, ...detail }))
    return <form className="space-y-3" onSubmit={e => { e.preventDefault(); save(value) }}>
        <SettingsCard>
            <Switch label="启用自动下载" size="lg" value={value.enabled} onValueChange={enabled => set({ enabled })} />
            <SourceField value={value.providers} label="默认来源" inherit={false} onChange={providers => set({ providers })} />
            <div className={grid}>
                <SelectField label="默认下载方式" value={value.mode} onChange={e => set({ mode: e.target.value })}>
                    <option value="review">确认后转存</option><option value="auto">自动转存</option>
                </SelectField>
                <TextField label="检查间隔（分钟）" type="number" min="15" max="1440" required value={value.interval}
                    onChange={e => set({ interval: e.target.value === '' ? '' : Number(e.target.value) })} />
            </div>
            <Switch label="仅接受标注季号的资源" value={value.strict_season} onValueChange={strict_season => set({ strict_season })} />
        </SettingsCard>
        <Button type="submit" intent="primary" disabled={busy || !value.providers.length} loading={busy}>保存设置</Button>
    </form>
}

function QueueRow({ item, busy, active, perform, go }) {
    const confirm = item.state === 'REVIEW' && item.enabled
    const remove = item.enabled && ['WAITING', 'REVIEW', 'APPROVED_ERROR', 'ERROR'].includes(item.state)
    const retry = item.retry && item.enabled
    return <div className="flex flex-wrap items-start justify-between gap-3 rounded-[--radius] bg-[--subtle] p-3">
        <div className="min-w-0 flex-1 basis-[15rem] space-y-1">
            <h3 className="break-words text-sm font-medium">{item.title}</h3>
            <div className="flex flex-wrap items-center gap-2 text-xs text-[--muted]">
                <Badge size="sm" intent={item.state.endsWith('READY') ? 'success' : item.state.includes('ERROR') || item.state === 'FAILED' ? 'alert' : 'gray'}>
                    {statuses[item.state] || '待处理'}
                </Badge>
                <span>{item.rule_name || item.work_title}</span>
                {item.provider && <span>{(item.providers?.length ? item.providers : [item.provider]).map(id => sourceNames[id]).join(' · ')}</span>}
                <span>{date(item.updated_at)}</span>
            </div>
            <ReleaseInfo release={item.release} />
            {item.reason && <p className="break-words text-sm text-[--muted]">{item.reason}</p>}
        </div>
        <div className="flex flex-wrap items-center gap-2">
            {confirm && <Button size="sm" intent="primary-subtle" leftIcon={<BiDownload />} disabled={busy || !active}
                onClick={() => perform('approve', item)}>转存</Button>}
            {retry && <Button size="sm" intent="primary-subtle" disabled={busy || !active} onClick={() => perform('retry', item)}>重试</Button>}
            {remove && <Button size="sm" intent="alert-basic" leftIcon={<BiTrash />} disabled={busy} onClick={() => perform('dismiss', item)}>移除</Button>}
            {item.transfer_id && !historyStates.has(item.state) && <Button size="sm" intent="gray-basic" onClick={() => go('/requests')}>查看任务</Button>}
        </div>
    </div>
}

function RuleCard({ rule, work, profile, active, busy, toggle, check, edit, copy, remove, go }) {
    const name = rule.input.name || rule.title
    return <div className="flex flex-wrap items-center gap-3 rounded-[--radius] border border-[--border] bg-[--subtle] p-3 transition-colors hover:bg-[--paper-lighter]">
        {work && <button type="button" aria-label={'查看 ' + rule.title} onClick={() => go('/detail/' + encodeURIComponent(rule.work_id))}
            className="relative hidden size-10 shrink-0 overflow-hidden rounded-full bg-[--paper] focus-visible:ring-2 focus-visible:ring-white/50 lg:block">
            <MediaPoster work={work} />
        </button>}
        <div className="min-w-0 flex-1 basis-[12rem] space-y-1">
            <h3 className="break-words text-base font-medium"><button type="button" onClick={edit}
                className="max-w-full text-left hover:underline focus-visible:outline focus-visible:outline-1">{name}</button></h3>
            {rule.input.name && <p className="text-sm text-[--muted]">{rule.title}</p>}
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-gray-600 dark:text-gray-400">
                <FaSquareRss aria-hidden="true" className={rule.input.enabled ? 'text-sm text-green-500' : 'text-sm text-gray-500'} />
                <span>{rule.providers.map(source => sourceNames[source]).join(' · ')}</span>
                <span>{targetNames[rule.target]}</span>
                <span>{rule.mode === 'auto' ? '自动转存' : '确认后转存'}</span>
                {profile && <span>{profile.name}</span>}
                {rule.input.rules?.resolutions?.length > 0 && <span>{rule.input.rules.resolutions.join(' · ')}</span>}
                {rule.last_polled > 0 && <span>{date(rule.last_polled)}</span>}
            </div>
            {rule.last_error && <p className="break-words text-sm text-red-700 dark:text-red-200">{rule.last_error}</p>}
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
            <Switch aria-label={(rule.input.enabled ? '暂停 ' : '启用 ') + name} value={rule.input.enabled} disabled={busy} onValueChange={toggle} />
            <DropdownMenu align="end" trigger={<IconButton size="sm" intent="gray-basic" icon={<BiDotsVerticalRounded />}
                aria-label={name + '的操作'} title={name + '的操作'} disabled={busy} />}>
                <DropdownMenuItem onSelect={edit}><LuPencil /> 编辑</DropdownMenuItem>
                <DropdownMenuItem onSelect={copy}><LuCopy /> 复制</DropdownMenuItem>
                <DropdownMenuItem onSelect={check} disabled={!active || !rule.input.enabled}><FaSquareRss /> 检查 RSS</DropdownMenuItem>
                <DropdownMenuItem onSelect={remove} className="text-[--red]"><BiTrash /> 删除</DropdownMenuItem>
            </DropdownMenu>
        </div>
    </div>
}

export function AutoDownloaderPage({ go, user }) {
    const [tab, setTab] = useState('rules')
    const [queueTab, setQueueTab] = useState('current')
    const [state, setState] = useState(null)
    const [error, setError] = useState('')
    const [notice, setNotice] = useState('')
    const [pending, setPending] = useState('')
    const [editor, setEditor] = useState(null)
    const [confirmation, setConfirmation] = useState(null)
    const focus = useRef(null)
    const newRuleButton = useRef(null)
    const { data: groupDirectory } = useQuery({ queryKey: ['auto-downloader-groups', user?.id], enabled: !!user && !!editor,
        queryFn: ({ signal }) => api('/subtitle-groups', { signal }) })
    const { data: works } = useCatalogueCards(user && tab === 'rules' ? (state?.rules || []).map(rule => rule.work_id) : [])
    const reload = usePolling(async signal => {
        if (!user) return
        try { setState(await api(endpoint, { signal })) }
        catch (err) { if (err.name !== 'AbortError') setError(err.message) }
    }, 5000, user?.id)

    function openEditor(next) { focus.current = document.activeElement; setEditor(next) }
    function openConfirmation(next) { focus.current = document.activeElement; setConfirmation(next) }
    function restore() {
        const trigger = focus.current
        requestAnimationFrame(() => (trigger?.isConnected && trigger !== document.body ? trigger : newRuleButton.current)?.focus())
    }
    function closeEditor() { setEditor(null); restore() }
    function closeConfirmation() { setConfirmation(null); restore() }
    function saved() { closeEditor(); reload() }

    async function perform(name, parameters = {}) {
        setPending(name)
        setError('')
        setNotice('')
        try {
            const result = await action(name, parameters)
            if (name === 'check') setNotice(result.queued ? '已安排检查 ' + result.queued + ' 条规则' : '暂无启用的规则')
            if (name === 'clean_ended') setNotice(result.removed ? '已移除 ' + result.removed + ' 条规则' : '暂无已完结的规则')
            await reload()
            return true
        } catch (err) {
            setError(err.message)
            return false
        } finally { setPending('') }
    }

    if (!user) return <Card className="m-4 space-y-3 p-4"><h1 className="text-xl font-semibold">自动下载</h1>
        <Button onClick={() => go('/login?next=%2Fauto-downloader')}>登录</Button></Card>
    if (!state) return <div className="p-4">{error ? <Notice error={error} /> : <Notice>加载中…</Notice>}</div>

    const active = state.settings.enabled && !state.global_paused
    const queue = state.items.filter(item => !historyStates.has(item.state)).sort((a, b) =>
        (priority[a.state] ?? 3) - (priority[b.state] ?? 3) || b.updated_at - a.updated_at)
    const history = state.items.filter(item => historyStates.has(item.state))
    const allGroups = groupDirectory?.groups || []
    const artwork = new Map((works || []).map(work => [work.id, work]))
    const disabled = !!pending
    return <div className="mx-auto w-full min-w-0 max-w-[1500px] space-y-4 px-3 pb-8 pt-4 sm:px-4 md:px-6">
        <h1 className="text-xl font-bold sm:text-2xl">自动下载</h1>
        {error && <Notice error={error} />}
        {notice && <Notice>{notice}</Notice>}
        <Tabs variant="pill" value={tab} onValueChange={setTab}>
            <TabsList className="grid grid-cols-4" aria-label="自动下载">
                <TabsTrigger value="rules" className="w-full px-1 sm:px-3">规则</TabsTrigger>
                <TabsTrigger value="profiles" className="w-full px-1 sm:px-3">方案</TabsTrigger>
                <TabsTrigger value="queue" className="w-full px-1 sm:px-3">队列{queue.length > 0 && <Badge className="ml-1" size="sm" intent="alert">{queue.length}</Badge>}</TabsTrigger>
                <TabsTrigger value="settings" className="w-full px-1 sm:px-3">设置</TabsTrigger>
            </TabsList>
            <TabsContent value="rules" className={tabContent}>
                {!active && <div className="flex flex-wrap items-center gap-2 rounded-[--radius] border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-sm">
                    <span>{state.global_paused ? '追新已全局暂停' : '自动下载已关闭'}</span>
                    <Button size="sm" intent="gray-basic" onClick={() => state.global_paused ? go('/settings') : setTab('settings')}>前往设置</Button>
                </div>}
                {active && !state.connection_ready && <Notice>连接 115 后可转存已匹配的资源。</Notice>}
                <Card className="space-y-3 p-3 sm:p-4">
                    <div className="flex flex-wrap items-center gap-2">
                        <DropdownMenu trigger={<Button ref={newRuleButton} className="rounded-full" intent="white-subtle" leftIcon={<LuPlus />}>新建规则</Button>}>
                            <DropdownMenuItem onSelect={() => openEditor({ kind: 'one' })}>单部动漫</DropdownMenuItem>
                            <DropdownMenuItem onSelect={() => openEditor({ kind: 'batch' })}>多部动漫</DropdownMenuItem>
                        </DropdownMenu>
                        <div className="flex-1" />
                        <Button intent="gray-basic" leftIcon={<FaSquareRss />} disabled={!active || disabled}
                            loading={pending === 'check'} onClick={() => perform('check')}>检查 RSS</Button>
                        <DropdownMenu align="end" trigger={<IconButton intent="gray-basic" icon={<BiDotsVerticalRounded />} aria-label="更多规则操作" disabled={disabled} />}>
                            <DropdownMenuItem className="text-[--red]" disabled={!state.rules.length} onSelect={() => openConfirmation({
                                title: '移除已完结作品的规则', message: '移除所有已完结作品的自动下载规则？', action: 'clean_ended',
                            })}><BiTrash /> 移除已完结规则</DropdownMenuItem>
                        </DropdownMenu>
                    </div>
                    {state.rules.length === 0 && <p className="py-4 text-center text-sm text-[--muted]">暂无规则</p>}
                    {state.rules.map(rule => <RuleCard key={rule.id} rule={rule} work={artwork.get(rule.work_id)}
                        profile={state.profiles.find(profile => profile.id === rule.input.profile_id)} active={active} busy={disabled} go={go}
                        edit={() => openEditor({ kind: 'edit', item: rule })} copy={() => openEditor({ kind: 'copy', item: rule })}
                        toggle={enabled => perform('toggle', { id: rule.id, data: { enabled } })} check={() => perform('check', { id: rule.id })}
                        remove={() => openConfirmation({ title: '删除规则', message: '删除「' + (rule.input.name || rule.title) + '」的自动下载规则？', action: 'delete', id: rule.id })} />)}
                </Card>
            </TabsContent>
            <TabsContent value="profiles" className={tabContent}>
                <Card className="space-y-3 p-3 sm:p-4">
                    <Button className="rounded-full" intent="white-subtle" leftIcon={<LuPlus />} onClick={() => openEditor({ kind: 'profile' })}>新建方案</Button>
                    {state.profiles.length === 0 && <p className="py-4 text-center text-sm text-[--muted]">暂无方案</p>}
                    {state.profiles.map(profile => <div key={profile.id} className="flex flex-wrap items-center gap-3 rounded-[--radius] border border-[--border] bg-[--subtle] p-3">
                        <h3 className="min-w-0 grow break-words text-sm font-semibold">{profile.name}</h3>
                        <Switch label="全局" value={profile.global} disabled={disabled}
                            onValueChange={global => { const { id, ...data } = profile; perform('profile', { id, data: { ...data, global } }) }} />
                        <Button size="sm" intent="gray-basic" onClick={() => openEditor({ kind: 'profile', item: profile })}>编辑</Button>
                        <IconButton size="sm" intent="alert-basic" icon={<BiTrash />} title="删除方案" aria-label={'删除 ' + profile.name}
                            disabled={disabled} onClick={() => openConfirmation({ action: 'delete_profile', id: profile.id, title: '删除方案',
                                message: '删除「' + profile.name + '」？使用此方案的规则会改用默认方案。' })} />
                    </div>)}
                </Card>
            </TabsContent>
            <TabsContent value="queue" className={tabContent}>
                <Card className="space-y-3 p-3 sm:p-4">
                    <Tabs value={queueTab} onValueChange={setQueueTab}>
                        <TabsList aria-label="队列记录" className="justify-start"><TabsTrigger value="current">待处理</TabsTrigger><TabsTrigger value="history">处理记录</TabsTrigger><TabsTrigger value="checks">检查记录</TabsTrigger></TabsList>
                        {[['current', queue], ['history', history]].map(([name, items]) => <TabsContent key={name} value={name} className="space-y-2 pt-3">
                            {!items.length && <p className="py-4 text-center text-sm text-[--muted]">{name === 'current' ? '队列为空' : '暂无记录'}</p>}
                            {items.map(item => <QueueRow key={item.rule_id + item.id} item={item} busy={disabled} active={active} go={go}
                                perform={(name, row) => perform(name, { id: row.rule_id, item_id: row.id })} />)}
                        </TabsContent>)}
                        <TabsContent value="checks" className="space-y-2 pt-3">
                            {!state.checks?.length && <p className="py-4 text-center text-sm text-[--muted]">暂无检查记录</p>}
                            {state.checks?.map(check => <article key={check.id} className="space-y-1 rounded-[--radius] bg-[--subtle] p-3 text-sm">
                                <div className="flex flex-wrap items-center gap-x-3 gap-y-1"><strong>{check.title}</strong>
                                    <span className="text-[--muted]">{date(check.checked_at)} · 新增 {check.found} 项</span>
                                </div>
                                {check.error && <p className="break-words text-red-700 dark:text-red-200">{check.error}</p>}
                            </article>)}
                        </TabsContent>
                    </Tabs>
                </Card>
            </TabsContent>
            <TabsContent value="settings" className={tabContent}>
                <SettingsPanel key={JSON.stringify(state.settings)} settings={state.settings} busy={disabled} save={data => perform('settings', { data })} />
            </TabsContent>
        </Tabs>
        {editor && (editor.kind === 'profile' ? <ProfileDialog profile={editor.item} allGroups={allGroups} close={closeEditor} saved={saved} /> :
            <RuleDialog editor={editor} profiles={state.profiles} allGroups={allGroups} targets={state.targets} close={closeEditor} saved={saved} />)}
        {confirmation && <Modal title={confirmation.title} close={closeConfirmation} footer={<Button intent="alert" disabled={disabled} loading={disabled}
            onClick={async () => { if (await perform(confirmation.action, confirmation.id ? { id: confirmation.id } : {})) closeConfirmation() }}>确认移除</Button>}>
            <p>{confirmation.message}</p>{error && <Notice error={error} />}
        </Modal>}
    </div>
}
