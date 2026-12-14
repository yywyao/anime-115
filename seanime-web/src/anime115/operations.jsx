import React from "react"
import { codecs, subtitleModes, subtitleVersions } from "./business/release-selection.js"
import { api, post, errorText, usePolling } from "./api.js"
import { ConnectionSettings } from "./business/connection-settings.jsx"
import { FollowManager as BusinessFollowing, FollowingRuntimeSettings, RenameButton } from "./business/tracking.jsx"
import { MediaSettings } from "./business/media-settings.jsx"
import { ResourceLimitsSettings } from "./business/resource-limits-settings.jsx"
import { ServiceSettings, StorageBackendSettings } from "./business/service-settings.jsx"
import { SupportSettings } from "./business/support-settings.jsx"
import { UpdateSettings } from "./business/update-settings.jsx"
import { MetadataSettings } from "./business/metadata-settings.jsx"
import { ArtworkSettings } from "./business/artwork-settings.jsx"
import { OpenSourceLicenses } from "./settings/open-source-licenses"
import { TimezoneSettings } from "./business/timezone-settings.jsx"
import { MagnetImportForm } from "./business/magnet-import.jsx"
import { Card } from "@/components/ui/card"
import { Button } from "@/components/ui/button"
import { Badge } from "@/components/ui/badge"
import { Drawer } from "@/components/ui/drawer"
import { PageHeader } from "@/components/ui/page-header"
import { ProgressBar } from "@/components/ui/progress-bar"
import { Skeleton } from "@/components/ui/skeleton"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { PageWrapper } from "@/components/shared/page-wrapper"
import { SettingsCard, SettingsNavCard } from "./settings/settings-card"
import { ReleaseCalendar } from "./discover/release-calendar"

const STATUS = { NEW: "等待中", SUBMITTING: "提交中", SUBMIT_UNKNOWN: "待核实", CLOUD_DOWNLOADING: "转存中", WAITING_FILES: "同步中", FILES_READY: "已完成", AUTH_REQUIRED: "需更新 CK", FAILED: "失败", CANCELED: "已停止", PAUSED: "已暂停" }
const statusIntent = state => state === "FILES_READY" ? "success" : ["FAILED", "AUTH_REQUIRED"].includes(state) ? "alert" : "gray"
const titleOf = item => item?.title || item?.name || item?.series_title || "未命名作品"
const formatSize = value => { const n = Number(value) || 0; if (!n) return "0 B"; const units = ["B", "KiB", "MiB", "GiB", "TiB"]; const i = Math.min(4, Math.floor(Math.log(n) / Math.log(1024))); return `${(n / 1024 ** i).toFixed(i ? 1 : 0)} ${units[i]}` }
const formatDate = value => value ? new Date(Number(value) * 1000).toLocaleString() : "时间未知"

function StatusBadge({ state, children }) {
    return <Badge size="sm" intent={statusIntent(state)}>{children || STATUS[state] || state || "未知"}</Badge>
}

const STRM_HEALTH = { OK: "正常", MISSING_LINK: "链接缺失", ALTERED: "链接已变化", SOURCE_CHANGED: "云端文件已变化", UNAVAILABLE: "暂不可用", DISABLED: "已停用" }

function VpsDownloadPanel({ taskId, files = [] }) {
    const [status, setStatus] = React.useState(null)
    const [selection, setSelection] = React.useState(null)
    const [error, setError] = React.useState("")
    const [busy, setBusy] = React.useState(false)
    const revision = React.useRef(0)
    const current = status?.status
    const activeStatuses = new Set(["queued", "paused", "downloading", "waiting_cloud", "waiting_organize"])
    const read = usePolling(async signal => {
        const version = revision.current
        try {
            const value = await api(`/tasks/${taskId}/vps-download`, { signal })
            if (!signal.aborted && version === revision.current) { setStatus(value); setError("") }
        } catch (e) { if (e.name !== "AbortError" && version === revision.current) setError(e.message) }
    }, activeStatuses.has(current) ? 5000 : 0, taskId)
    const completed = new Set((status?.files || []).filter(file => file.status === "COMPLETE").map(file => file.file_id))
    const available = files.map(file => file.id).filter(id => !completed.has(id))
    const selected = available.filter(id => !selection || selection.has(id))
    async function start() {
        if (busy || (!selected.length && current !== "failed" && current !== "idle")) return
        revision.current += 1; setBusy(true); setError("")
        try {
            const value = current === "failed" && status?.task_id
                ? await post(`/tasks/${status.task_id}/vps-download/retry`)
                : await post(`/tasks/${taskId}/vps-download`, selected.length ? { file_ids: selected } : {})
            setStatus(value)
            read()
        } catch (e) { setError(e.message) } finally { setBusy(false) }
    }
    return <><Card className="space-y-3 p-3">
        <div className="flex flex-wrap items-center justify-between gap-2"><strong className="text-sm">本地入库</strong><StatusBadge state={current}>{current === "complete" ? "已下载" : ({ queued: "等待下载", paused: "已暂停", downloading: "下载中", waiting_cloud: "等待转存", waiting_organize: "等待整理", failed: "失败" }[current] || (status ? "可下载" : "检查中…"))}</StatusBadge></div>
        {files.length > 0 && current !== "failed" && !activeStatuses.has(current) && available.length > 0 && <fieldset className="space-y-2 rounded-lg border border-[--border] p-3"><legend className="px-1 text-xs text-[--muted]">下载文件</legend><label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={selected.length === available.length} onChange={event => setSelection(event.target.checked ? new Set(available) : new Set())} />全选</label>{files.map(file => <label key={file.id} className="flex items-start gap-2 text-xs"><input type="checkbox" disabled={completed.has(file.id)} checked={selected.includes(file.id)} onChange={event => setSelection(previous => { const next = new Set(previous || available); event.target.checked ? next.add(file.id) : next.delete(file.id); return next })} /><span className="break-all">{file.name}{completed.has(file.id) ? " · 已下载" : ""}</span></label>)}</fieldset>}
        {current === "complete" && <p className="text-xs text-green-600 dark:text-green-300">本地实体写入完成 · {status?.sonarr_registered ? "Sonarr 已登记" : "Sonarr 登记未确认"}</p>}
        {current === "idle" && !status?.available && <Button size="sm" loading={busy} onClick={start}>申请本地入库</Button>}
        {(current === "failed" || (status?.available && !activeStatuses.has(current) && available.length > 0)) && <Button size="sm" intent="gray-outline" loading={busy} disabled={current !== "failed" && !selected.length} onClick={start}>{current === "failed" ? "重试 VPS 下载" : "本地入库"}</Button>}
        {status?.error && <p role="alert" className="text-xs text-red-300">{status.error}</p>}
        {error && <div className="flex flex-wrap items-center gap-2"><p role="alert" className="text-xs text-red-300">{error}</p><Button size="xs" intent="gray-basic" onClick={read}>刷新状态</Button></div>}
    </Card>{current === "complete" && status.task_id && <MediaProbePanel taskId={status.task_id} files={files} />}</>
}

function StrmPanel({ taskId }) {
    const [items, setItems] = React.useState([]); const [enabled, setEnabled] = React.useState(false); const [pending, setPending] = React.useState(false); const [error, setError] = React.useState(""); const [busy, setBusy] = React.useState(false)
    const refresh = usePolling(async signal => { try { const data = await api(`/strm?transfer_id=${encodeURIComponent(taskId)}`, { signal }); if (!signal.aborted) { setEnabled(Boolean(data.enabled)); setPending(Boolean(data.queue?.some(row => row.state === "WAITING"))); setItems(data.items || []); setError("") } } catch (e) { if (e.name !== "AbortError") setError(e.message) } }, pending ? 5000 : 0, taskId)
    async function action(id, kind) { setBusy(true); setError(""); try { await post(id ? `/strm/${id}/${kind}` : `/transfers/${taskId}/strm`); refresh() } catch (e) { setError(e.message) } finally { setBusy(false) } }
    if (!enabled && !items.length && !error) return null
    return <Card className="space-y-3 p-3"><div className="flex flex-wrap items-center justify-between gap-2"><strong className="text-sm">STRM</strong><span className="text-xs text-[--muted]">{items.some(item => item.status === "ACTIVE" && item.health === "OK") ? "已入库" : pending ? "待生成" : ""}</span></div>{enabled && <Button size="sm" intent="gray-outline" loading={busy} onClick={() => action()}>生成 STRM</Button>}{items.map(item => <div className="flex flex-wrap items-center gap-2 border-t border-[--border] pt-2 text-xs" key={item.id}><span className="min-w-0 flex-1 break-all">{item.name}</span>{item.status === "ACTIVE" ? <><span className="text-[--muted]">{STRM_HEALTH[item.health] || "待检查"}</span>{item.url && enabled && item.health === "OK" && <a className="text-[--brand] underline" href={item.url} target="_blank" rel="noreferrer">播放</a>}<Button size="xs" intent="gray-basic" loading={busy} onClick={() => action(item.id, "check")}>检查</Button>{item.health === "MISSING_LINK" && <Button size="xs" intent="gray-basic" loading={busy} onClick={() => action(item.id, "repair")}>修复</Button>}<Button size="xs" intent="gray-basic" loading={busy} onClick={() => action(item.id, "revoke")}>撤销</Button></> : <span className="text-[--muted]">已撤销</span>}</div>)}{error && <p role="alert" className="text-xs text-red-300">{error}</p>}</Card>
}

function MediaProbePanel({ taskId, files }) {
    const [rows, setRows] = React.useState([]); const [provider, setProvider] = React.useState(null); const [busy, setBusy] = React.useState(false); const [error, setError] = React.useState("")
    const read = usePolling(async signal => { try { const result = await api(`/tasks/${taskId}/probe`, { signal }); if (!signal.aborted) { setRows(result.items || []); setProvider(result.ffprobe) } } catch (e) { if (e.name !== "AbortError") setError(e.message) } }, 0, taskId)
    async function run() { setBusy(true); setError(""); try { await post(`/tasks/${taskId}/probe`, {}); read() } catch (e) { setError(e.message) } finally { setBusy(false) } }
    if (!rows.length && !provider?.enabled && !error) return null
    const labels = { video: "视频", audio: "音频", subtitle: "字幕" }
    return <Card className="space-y-2 p-3"><div className="flex flex-wrap items-center justify-between gap-2"><strong className="text-sm">媒体检测</strong>{provider?.enabled && provider.available && <Button size="xs" intent="gray-basic" loading={busy} onClick={run}>检测媒体</Button>}</div>{provider?.enabled && provider.available === false && <p className="text-xs text-[--muted]">FFprobe 不可用</p>}{rows.map(row => <div className="break-words border-t border-[--border] pt-2 text-xs" key={row.file_id}><strong>{row.name || files.find(file => file.id === row.file_id)?.name}</strong>
        <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
            <div><strong>文件名声明</strong>
                <p className="text-[--muted]">{[
                    row.declared?.resolution, codecs[row.declared?.codec],
                    subtitleVersions[row.declared?.version], subtitleModes[row.declared?.subtitle_mode],
                ].filter(label => label && label !== "unknown" && label !== "未标注").join(" · ") || "未知"}</p>
            </div>
            <div><strong>实际媒体</strong>
            {row.status === "READY" ? <>
                {!row.payload?.streams?.length && <p>未知</p>}<p className="text-[--muted]">{[Number(row.payload?.format?.duration) > 0 ? `${Math.round(Number(row.payload.format.duration))} 秒` : "", Number(row.payload?.format?.bit_rate) > 0 ? `${Math.round(Number(row.payload.format.bit_rate) / 1000)} kb/s` : ""].filter(Boolean).join(" · ")}</p>{(row.payload?.streams || []).map((stream, index) => <p className="text-[--muted]" key={index}>{[labels[stream.type], stream.codec, stream.width && stream.height ? `${stream.width} × ${stream.height}` : "", stream.bit_depth || stream.bits_per_raw_sample ? `${stream.bit_depth || stream.bits_per_raw_sample} bit` : "", stream.pix_fmt, stream.language, stream.channels ? `${stream.channels} 声道` : ""].filter(Boolean).join(" · ")}</p>)}</> : row.status === "UNKNOWN" ? <p className="text-[--muted]">未知</p> : <p className="text-red-300">{row.error || "检测失败"}</p>}</div>
        </div></div>)}{error && <p role="alert" className="text-xs text-red-300">{error}</p>}</Card>
}

function TaskDetail({ task, onUpdate, close, restoreFocus }) {
    const [detail, setDetail] = React.useState(null)
    const [error, setError] = React.useState("")
    const [busy, setBusy] = React.useState("")

    async function load() {
        setBusy("load"); setError("")
        try { const result = await api(`/transfers/${task.id}`); setDetail(result.task || result) }
        catch (e) { setError(e.message) }
        finally { setBusy("") }
    }
    async function action(path, body = {}) {
        setBusy(path); setError("")
        try { await post(path, body); await load(); onUpdate?.() }
        catch (e) { setError(e.message) }
        finally { setBusy("") }
    }
    React.useEffect(() => { void load() }, [task.id])

    const current = detail || task
    const organization = detail?.organization
    const naming = detail?.naming

    return <Drawer open onOpenChange={open => { if (!open) close() }} onCloseAutoFocus={event => { event.preventDefault(); restoreFocus?.() }} title={titleOf(current)} size="xl">
        <div className="space-y-4">
            {error && <p role="alert" className="rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-200">{error}</p>}
            {!detail && !error && <Skeleton className="h-32" />}
            {detail && <>
                <div className="flex flex-wrap items-center gap-2"><StatusBadge state={current.state}>{({ NEW: "115 待提交", SUBMITTING: "115 提交中", SUBMIT_UNKNOWN: "115 提交结果待核实", CLOUD_DOWNLOADING: "115 转存中 " + Math.min(99, Number(current.progress) || 0) + "%", WAITING_FILES: "115 文件待核验", FILES_READY: "115 文件已就绪" })[current.state]}</StatusBadge><span className="text-sm text-[--muted]">{formatDate(current.created_at)}</span>{current.size && <span className="text-sm text-[--muted]">{formatSize(current.size)}</span>}{current.work_id && <span className="text-xs text-[--muted]">作品 {current.work_id}</span>}</div>
                {(organization || naming) && <Card className="space-y-2 p-3 text-sm"><div className="flex flex-wrap gap-2"><strong>整理</strong>{organization?.status && <StatusBadge state={organization.status}>{organization.status === "PUBLISHED" ? "115 已整理" : organization.status === "REVIEW" ? "待核对" : organization.status}</StatusBadge>}{naming?.status && <span className="text-xs text-[--muted]">改名：{({ DONE: "已完成", REVIEW: "待核对", PENDING: "待处理", SKIPPED_UNLINKED: "未整理" })[naming.status] || naming.status}</span>}</div>{organization?.series_name && <p className="break-all text-xs text-[--muted]">目录：{organization.series_name}</p>}{(organization?.error || naming?.error) && <p role="alert" className="text-xs text-red-300">{current.error_code === "TMDB_CHINESE_TITLE_REQUIRED" ? "请核对 TMDB 作品和正式片名，原文片名也可使用。资料确认后点击下方「改名」重新预览。" : organization?.error || naming?.error}</p>}</Card>}
                <div className="flex flex-wrap gap-2">
                    {current.state === "FILES_READY" && current.work_id && <RenameButton task={current} onUpdate={() => { void load(); onUpdate?.() }} />}
                    {["FAILED", "AUTH_REQUIRED"].includes(current.state) && <Button size="sm" intent="warning-outline" loading={busy === `/transfers/${task.id}/retry`} onClick={() => action(`/transfers/${task.id}/retry`)}>重试</Button>}
                    {["NEW", "SUBMITTING", "SUBMIT_UNKNOWN", "CLOUD_DOWNLOADING", "WAITING_FILES"].includes(current.state) && <Button size="sm" intent="gray-outline" loading={busy === `/transfers/${task.id}/refresh`} onClick={() => action(`/transfers/${task.id}/refresh`)}>核对转存</Button>}
                </div>
                <VpsDownloadPanel taskId={task.id} files={detail.files || []} />
                {detail.organization?.status === "PUBLISHED" && <StrmPanel taskId={task.id} />}
                {detail.files?.length ? <Card className="overflow-hidden"><ul className="divide-y divide-[--border]">{detail.files.map(file => <li key={file.id} className="flex flex-wrap items-center justify-between gap-3 p-3"><div className="min-w-0"><strong className="block break-all text-sm">{file.name}</strong><span className="text-xs text-[--muted]">{formatSize(file.size)}</span></div>{file.download_url && <a className="inline-flex h-8 items-center rounded-lg border border-[--border] px-2.5 text-xs" href={file.download_url}>下载</a>}</li>)}</ul></Card> : <p className="text-sm text-[--muted]">暂无文件</p>}
                <div className="flex flex-wrap gap-2"><Button size="sm" intent="gray-basic" loading={busy === "load"} onClick={load}>刷新</Button></div>
                {detail.events?.length > 0 && <details><summary className="cursor-pointer text-sm text-[--muted]">记录</summary><ol className="mt-2 space-y-1 pl-5 text-xs text-[--muted]">{detail.events.map((event, index) => <li key={index}>{event.created_at && <time dateTime={new Date(Number(event.created_at) * 1000).toISOString()}>{formatDate(event.created_at)} · </time>}{event.kind || event.message}</li>)}</ol></details>}
            </>}
        </div>
    </Drawer>
}

function TaskRow({ task, filesOnly, selected, onSelect, onUpdate }) {
    const [open, setOpen] = React.useState(false)
    const detailButtonRef = React.useRef(null)
    const progress = Math.max(0, Math.min(100, Number(task.progress) || 0))
    return <Card className="p-3 transition-colors hover:bg-[--subtle]/40"><div className="flex items-start gap-3">
        {task.state === "FILES_READY" && <input type="checkbox" aria-label={`选择 ${titleOf(task)}`} checked={selected} onChange={event => onSelect(task.id, event.target.checked)} className="mt-1" />}
        <div className="min-w-0 flex-1"><div className="flex flex-wrap items-start justify-between gap-2"><strong className="break-all text-sm">{titleOf(task)}</strong><StatusBadge state={task.state} /></div><div className="mt-1 flex flex-wrap gap-3 text-xs text-[--muted]"><span>{formatDate(task.created_at)}</span>{task.size && <span>{formatSize(task.size)}</span>}{task.target && <span>{String(task.target).toUpperCase()}</span>}</div>{!filesOnly && task.state !== "FILES_READY" && <ProgressBar value={progress} size="xs" className="mt-3" />}{task.error_message && <p className="mt-2 rounded-md bg-red-500/10 p-2 text-xs text-red-200">{errorText(task.error_code, task.error_message)}</p>}<div className="mt-3"><Button ref={detailButtonRef} size="sm" intent="gray-basic" onClick={() => setOpen(true)}>查看详情</Button></div></div>
    </div>{open && <TaskDetail task={task} onUpdate={onUpdate} close={() => setOpen(false)} restoreFocus={() => detailButtonRef.current?.focus()} />}</Card>
}

export function Transfers({ user, go, filesOnly = false, embedded = false, workId = "" }) {
    const [page, setPage] = React.useState(1); const [tasks, setTasks] = React.useState([]); const [more, setMore] = React.useState(false); const [selected, setSelected] = React.useState(new Set()); const [error, setError] = React.useState(""); const [loaded, setLoaded] = React.useState(false)
    const [batchBusy, setBatchBusy] = React.useState(""); const [batchResult, setBatchResult] = React.useState(null); const [strmEnabled, setStrmEnabled] = React.useState(false)
    const hasSelection = selected.size > 0
    React.useEffect(() => {
        if (!hasSelection) return
        const request = new AbortController()
        api("/strm?availability=1", { signal: request.signal }).then(value => setStrmEnabled(Boolean(value.enabled))).catch(() => {})
        return () => request.abort()
    }, [hasSelection])
    React.useEffect(() => { setSelected(new Set()); setLoaded(false) }, [user?.id, filesOnly, page])
    const load = async signal => { try { const query = new URLSearchParams({page:String(page),ready:filesOnly?'1':'0',...(workId?{work_id:workId}:{})}); const result = await api('/transfers?' + query, { signal }); if (!signal.aborted) { setTasks(result.tasks || []); setMore(Boolean(result.more ?? result.has_more)); setLoaded(true); setError("") } } catch (e) { if (e.name !== "AbortError") { setError(e.message); setLoaded(true) } } }
    const reload = usePolling(load, 6000, `${user?.id || "anon"}:${filesOnly}:${workId}:${page}`)
    async function batch(destination) {
        if (batchBusy) return
        setBatchBusy(destination); setBatchResult(null)
        try {
            const result = await post(destination === "strm" ? "/strm/queue" : "/library/downloads", { task_ids: [...selected] })
            const failures = result.failed || []
            setSelected(new Set(failures.map(item => item.transfer_id)))
            setBatchResult({ count: (result.tasks || result.queued || []).length, failures })
            reload()
        } catch (e) { setBatchResult({ count: 0, failures: [{ message: e.message }] }) }
        finally { setBatchBusy("") }
    }
    const content = <div className="space-y-4">
        <PageHeader title={filesOnly ? "媒体库" : "转存任务"} action={!filesOnly && <Button intent="primary" onClick={() => go?.("/home")}>浏览动漫</Button>} />
        {!filesOnly && <Card className="p-4"><MagnetImportForm onCreated={reload} /></Card>}
        {error && <p role="alert" className="rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-200">{error}</p>}
        {batchResult && <Card className="space-y-2 p-3 text-sm"><p role="status">已加入队列 {batchResult.count} 项</p>{batchResult.failures.length > 0 && <div role="alert" className="text-red-300"><p>{batchResult.failures.length} 项未加入队列</p>{[...new Set(batchResult.failures.map(item => item.message).filter(Boolean))].map(message => <p key={message}>{message}</p>)}</div>}</Card>}
        {!loaded ? <div className="space-y-2"><Skeleton /><Skeleton /><Skeleton /></div> : tasks.length ? <div className="space-y-2">{tasks.map(task => <TaskRow key={task.id} task={task} filesOnly={filesOnly} selected={selected.has(task.id)} onSelect={(id, checked) => setSelected(previous => { const next = new Set(previous); checked ? next.add(id) : next.delete(id); return next })} onUpdate={reload} />)}</div> : <Card className="p-8 text-center text-sm text-[--muted]">{filesOnly ? "暂无已入库文件" : "暂无任务"}</Card>}
        {(page > 1 || more) && <div className="flex items-center justify-center gap-3"><Button size="sm" intent="gray-outline" disabled={page === 1} onClick={() => setPage(page - 1)}>上一页</Button><span className="text-sm text-[--muted]">第 {page} 页</span><Button size="sm" intent="gray-outline" disabled={!more} onClick={() => setPage(page + 1)}>下一页</Button></div>}
        {hasSelection && <div className="sticky bottom-4 z-10 flex flex-wrap items-center justify-end gap-2 rounded-xl border bg-[--paper]/95 p-3 shadow-xl"><span className="mr-auto text-sm">已选 {selected.size} 项</span>{strmEnabled && <Button size="sm" intent="gray-outline" disabled={Boolean(batchBusy) || selected.size > 25} loading={batchBusy === "strm"} onClick={() => batch("strm")}>STRM 入库</Button>}<Button size="sm" intent="primary" disabled={Boolean(batchBusy) || selected.size > 100} loading={batchBusy === "vps"} onClick={() => batch("vps")}>本地入库</Button></div>}
    </div>
    return embedded ? <PageWrapper><section>{content}</section></PageWrapper> : <PageWrapper className="mx-auto max-w-6xl p-4 sm:p-8">{content}</PageWrapper>
}

export function Library(props) { return <Transfers {...props} filesOnly /> }

export function Following({ user, go, embedded = false }) { return <PageWrapper className={embedded ? "" : "mx-auto max-w-6xl p-4 sm:p-8"}><BusinessFollowing user={user} go={go} embedded={embedded} /></PageWrapper> }

export function Calendar({ user, go, searchParams }) {
    return <PageWrapper className="space-y-6 p-4 sm:p-8">
        <ReleaseCalendar user={user} go={go} searchParams={searchParams} />
    </PageWrapper>
}

function SettingsSection({ children }) { return <SettingsCard>{children}</SettingsCard> }

function ServiceConnections({ connection, onConnection }) {
    const [backend, setBackend] = React.useState(connection?.storage_backend || "alist")

    async function changed(value) {
        setBackend(value.backend)
        try { onConnection(await api("/settings/connection")) }
        catch { onConnection(null) }
    }

    return <div className="space-y-4">
        <StorageBackendSettings onChange={changed} />
        <ServiceSettings key={backend + "-alist"} service="alist" onConnection={onConnection} />
        <ServiceSettings key={backend + "-openlist"} service="openlist" onConnection={onConnection} />
        <ServiceSettings service="sonarr" />
        <ConnectionSettings connection={connection} onChange={onConnection} />
        <MetadataSettings />
    </div>
}

export function Settings({ user, go }) {
    const isAdmin = Boolean(user?.is_admin)
    const [tab, setTab] = React.useState("account"); const [connection, setConnection] = React.useState(null); const [message, setMessage] = React.useState(""); const [error, setError] = React.useState(""); const [oldPassword, setOldPassword] = React.useState(""); const [newPassword, setNewPassword] = React.useState(""); const [busy, setBusy] = React.useState(false)
    React.useEffect(() => { if (!isAdmin) { setTab("account"); return } const controller = new AbortController(); api("/settings/connection", { signal: controller.signal }).then(setConnection).catch(() => {}); return () => controller.abort() }, [isAdmin])
    async function changePassword(event) { event.preventDefault(); setBusy(true); setError(""); try { await post("/auth/password/change", { old_password: oldPassword, new_password: newPassword }); setMessage("密码已更新，请重新登录"); setOldPassword(""); setNewPassword("") } catch (e) { setError(e.message) } finally { setBusy(false) } }
    const content = tab === "licenses" ? <OpenSourceLicenses /> : tab === "artwork" ? <ArtworkSettings /> : { account: <div className="space-y-4"><SettingsSection><h2 className="mb-4 text-lg font-semibold">账号</h2><p className="mb-4 text-sm text-[--muted]">{user?.username || ""}</p><form className="max-w-lg space-y-3" onSubmit={changePassword}><input className="w-full rounded-lg border bg-transparent p-2" type="password" value={oldPassword} onChange={event => setOldPassword(event.target.value)} placeholder="当前密码" required /><input className="w-full rounded-lg border bg-transparent p-2" type="password" minLength={12} value={newPassword} onChange={event => setNewPassword(event.target.value)} placeholder="新密码" required /><Button type="submit" size="sm" intent="gray-outline" loading={busy}>修改密码</Button></form></SettingsSection><TimezoneSettings /></div>, services: <ServiceConnections connection={connection} onConnection={setConnection} />, media: <div className="space-y-4"><MediaSettings /></div>, system: <div className="space-y-4"><FollowingRuntimeSettings /><ResourceLimitsSettings /><UpdateSettings /><SupportSettings /></div> }[tab]
    const tabs = isAdmin ? [["account", "账号"], ["services", "服务连接"], ["media", "媒体库"], ["artwork", "图片缓存"], ["system", "系统"], ["licenses", "开源许可"]] : [["account", "账号"], ["licenses", "开源许可"]]
    return <PageWrapper className="mx-auto max-w-6xl space-y-4 p-4 sm:p-8"><PageHeader title="设置" />{(error || message) && <p role={error ? "alert" : "status"} className="rounded-lg border p-3 text-sm">{error || message}</p>}<Tabs value={tab} onValueChange={setTab} variant="pill" className="grid gap-4 lg:grid-cols-[220px,1fr]"><TabsList className="h-fit flex-wrap justify-start lg:grid lg:content-start"><SettingsNavCard><div className="overflow-x-none overflow-y-hidden rounded-[--radius-md] space-y-1 lg:space-y-3 lg:block"><Card className="bg-transparent border-transparent"><div className="space-y-2 p-0 w-full"><h4 className="text-xl font-bold text-center">设置</h4></div></Card><Card className="block border-0 bg-transparent lg:border lg:bg-[--paper] overflow-clip p-1">{tabs.map(([value, label]) => <TabsTrigger key={value} value={value} className="group text-base font-medium w-fit lg:w-full border-0 data-[state=active]:bg-[--subtle] data-[state=active]:text-white py-0 h-9 lg:justify-start px-3 transition-all duration-200 hover:bg-[--subtle]/50 rounded-lg">{label}</TabsTrigger>)}</Card></div></SettingsNavCard></TabsList><div>{content}</div></Tabs></PageWrapper>
}

export function Admin({ user, go }) { return <PageWrapper className="mx-auto max-w-6xl space-y-4 p-4 sm:p-8"><PageHeader title="任务管理" /><Transfers user={user} go={go} embedded /></PageWrapper> }
