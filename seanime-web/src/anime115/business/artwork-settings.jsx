import React from "react"
import { api, post } from "../api.js"
import { Card } from "@/components/ui/card"
import { Button } from "@/components/ui/button"
import { Modal } from "@/components/ui/modal"

const labels = { episode: "剧集图", poster: "海报", backdrop: "背景", person: "人物", other: "其他" }

export function ArtworkReview({ candidates, busy, onApprove }) {
    const [loaded, setLoaded] = React.useState(()=>new Set())
    return <div className="grid gap-3 sm:grid-cols-2">
        {candidates.map(item => <div className="space-y-2 rounded-lg border p-2 text-xs" key={item.candidate_id}>
            <img className={`w-full rounded bg-[--subtle] object-contain ${item.kind==='poster'?'h-40':'aspect-video'}`}
                src={item.source_url} alt={labels[item.kind] || '候选图片'} loading="lazy"
                onLoad={()=>setLoaded(previous=>new Set([...previous,item.candidate_id]))}
                onError={()=>setLoaded(previous=>new Set([...previous].filter(id=>id!==item.candidate_id)))} />
            <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-[--muted]">{labels[item.kind] || '图片'} · {item.cache_key.split(':').slice(1).join(' · ')}</span>
                <Button size="xs" intent="gray-outline" loading={busy===item.candidate_id}
                    disabled={!!busy||!loaded.has(item.candidate_id)} onClick={()=>onApprove(item)}>确认无字</Button>
            </div>
        </div>)}
    </div>
}

/** Administrator-only bounded artwork cache controls. */
export function ArtworkSettings() {
    const [data, setData] = React.useState(null)
    const [candidates, setCandidates] = React.useState([])
    const [error, setError] = React.useState("")
    const [busy, setBusy] = React.useState("")
    const [confirm, setConfirm] = React.useState(false)
    const [draft, setDraft] = React.useState({})
    async function load() {
        try {
            const [cache, review] = await Promise.all([api("/artwork/cache"), api("/artwork/review-candidates")])
            setData(cache); setCandidates(review.candidates || []); setError("")
            setDraft(Object.fromEntries(Object.entries(cache.stats || {}).map(([kind, row]) => [kind, Math.round(Number(row.budget || 0) / 1048576)])))
        } catch (e) { setError(e.message) }
    }
    React.useEffect(() => { void load() }, [])
    async function save(kind) {
        setBusy(kind); setError("")
        try { await post("/artwork/cache/budget", { kind, mib: Number(draft[kind]) }); await load() }
        catch (e) { setError(e.message) } finally { setBusy("") }
    }
    async function clear(kind) {
        setBusy("clear:" + kind); setError("")
        try { await post("/artwork/cache/clear", { kind: kind === "all" ? "" : kind }); await load() }
        catch (e) { setError(e.message) } finally { setBusy("") }
    }
    async function approve(item) {
        setBusy(item.candidate_id); setError("")
        try { await post("/artwork/candidates/approve", { candidate_id: item.candidate_id }); await load() }
        catch (e) { setError(e.message) } finally { setBusy("") }
    }
    return <div className="space-y-4">
        {error && <p role="alert" className="text-sm text-red-500">{error}</p>}
        <Card className="space-y-3 p-4">
            <h2 className="text-base font-semibold">图片缓存</h2>
            {Object.entries(data?.stats || {}).map(([kind, row]) => <div key={kind} className="flex flex-wrap items-center gap-2 border-t border-[--border] pt-2 text-sm">
                <span className="w-16">{labels[kind] || kind}</span><span className="text-[--muted]">{row.items} 项 · {(Number(row.bytes || 0) / 1048576).toFixed(2)} MiB</span>
                <input aria-label={`${labels[kind] || kind}容量`} className="form-input ml-auto w-24" type="number" min="1" max="32768" value={draft[kind] ?? ""} onChange={e => setDraft(v => ({ ...v, [kind]: e.target.value }))} />
                <span className="text-xs text-[--muted]">MiB</span><Button size="xs" intent="gray-outline" loading={busy === kind} onClick={() => save(kind)}>保存</Button>
            </div>)}
            <Button size="sm" intent="gray-basic" loading={busy === "clear:all"} onClick={() => setConfirm(true)}>清理缓存</Button>
        </Card>
        <Card className="space-y-3 p-4">
            <h2 className="text-base font-semibold">待核对图片</h2>
            {!candidates.length && <p className="text-sm text-[--muted]">暂无候选</p>}
            <ArtworkReview candidates={candidates} busy={busy} onApprove={approve} />
        </Card>
        <Modal title="清理图片缓存？" open={confirm} onOpenChange={setConfirm}>
            <div className="flex justify-end gap-2">
                <Button intent="gray-basic" onClick={()=>setConfirm(false)}>取消</Button>
                <Button intent="alert" onClick={()=>{setConfirm(false);void clear('all')}}>清理</Button>
            </div>
        </Modal>
    </div>
}
