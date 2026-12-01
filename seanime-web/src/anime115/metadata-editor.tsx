import React from 'react'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Drawer } from '@/components/ui/drawer'
import { TextInput } from '@/components/ui/text-input'
import { Select } from '@/components/ui/select'
import { api, post } from './api.js'
import { Notice, Skeleton } from './ui.jsx'
import { ArtworkReview } from './business/artwork-settings.jsx'

type MappingRow = {
  bangumi_subject_id?: string
  bangumi_episode_id?: string
  bangumi_episode_number?: number
  tmdb_id?: string
  tmdb_season_number?: number
  tmdb_episode_number?: number
  source?: string
  confidence?: string
  manual?: number
}

type MetadataView = {
  work_id: string
  provider_ids?: Record<string, string>
  tmdb_mapping?: Record<string, unknown>
  episodes?: MappingRow[]
  override?: Record<string, unknown>
  provenance?: string
}

type Props = { workId: string; open: boolean; onClose: () => void; onSaved?: () => void }
const emptyEpisode = { id: '', number: '', season: '', episode: '' }
const idFields = ['bangumi', 'tmdb', 'mal', 'anilist'] as const

/** Admin-only metadata correction drawer. IDs are edited explicitly; no title search is performed. */
export function MetadataEditor({ workId, open, onClose, onSaved }: Props) {
  const [draft, setDraft] = React.useState<MetadataView | null>(null)
  const [original, setOriginal] = React.useState<MetadataView | null>(null)
  const [season, setSeason] = React.useState('')
  const [kind, setKind] = React.useState('tv')
  const [specific, setSpecific] = React.useState('')
  const [episode, setEpisode] = React.useState(emptyEpisode)
  const [candidates, setCandidates] = React.useState<Array<{ candidate_id: string }>>([])
  const [busy, setBusy] = React.useState('')
  const [error, setError] = React.useState('')
  const [message, setMessage] = React.useState('')

  React.useEffect(() => {
    if (!open || !workId) return
    const controller = new AbortController()
    setDraft(null); setOriginal(null); setCandidates([]); setEpisode(emptyEpisode); setError(''); setMessage('')
    api('/catalog/work/' + encodeURIComponent(workId) + '/metadata', { signal: controller.signal })
      .then((value: MetadataView) => {
        if (controller.signal.aborted) return
        setDraft(value); setOriginal(value); setSeason(String(value.tmdb_mapping?.season ?? ''))
        setKind(String(value.tmdb_mapping?.type || 'tv')); setSpecific(String(value.tmdb_mapping?.episode ?? ''))
      })
      .catch((value: Error) => { if (value.name !== 'AbortError') setError(value.message) })
    return () => controller.abort()
  }, [open, workId])

  function setId(name: string, value: string) {
    setDraft(previous => previous ? { ...previous, provider_ids: { ...(previous.provider_ids || {}), [name]: value.replace(/\D/g, '') } } : previous)
  }

  async function save() {
    if (!draft || !original) return
    setBusy('save'); setError(''); setMessage('')
    try {
      const tmdb = draft.provider_ids?.tmdb || ''
      const changes = Object.fromEntries(idFields.filter(name => draft.provider_ids?.[name] !== original.provider_ids?.[name])
        .map(name => [name, draft.provider_ids?.[name] || '']))
      const mappingChanged = Boolean(changes.tmdb || kind !== (original.tmdb_mapping?.type || 'tv') ||
        season !== String(original.tmdb_mapping?.season ?? '') || specific !== String(original.tmdb_mapping?.episode ?? ''))
      const editingEpisode = Object.values(episode).some(Boolean)
      if (!Object.keys(changes).length && !mappingChanged && !editingEpisode) return
      if (editingEpisode && Object.values(episode).some(value => !/^\d+$/.test(value))) throw new Error('请填写完整的剧集映射')
      const value = await post('/catalog/work/' + encodeURIComponent(workId) + '/metadata', {
        provider_ids: changes,
        ...(mappingChanged ? {tmdb_mapping: {id: Number(tmdb), type: kind, ...(kind==='tv' ? {
          season: season === '' ? null : Number(season), ...(specific ? {episode:Number(specific)} : {}),
        } : {})}} : {}),
        ...(editingEpisode ? {episodes:[{bangumi_episode_id:episode.id,bangumi_episode_number:Number(episode.number),
          tmdb_id:tmdb,tmdb_season_number:Number(episode.season),tmdb_episode_number:Number(episode.episode)}]} : {}),
      }) as MetadataView
      setDraft(value); setOriginal(value); setEpisode(emptyEpisode); setMessage('已保存'); onSaved?.()
    } catch (value) { setError((value as Error).message) } finally { setBusy('') }
  }

  async function refreshEpisodes() {
    setBusy('refresh'); setError(''); setMessage('')
    try {
      await post('/catalog/work/' + encodeURIComponent(workId) + '/episodes/refresh', season === '' ? {} : { season: Number(season) })
      setMessage('剧集资料已刷新'); onSaved?.()
    } catch (value) { setError((value as Error).message) } finally { setBusy('') }
  }

  async function findArtwork(imageKind: 'poster' | 'backdrop') {
    setBusy(imageKind); setError(''); setMessage('')
    try {
      const result = await post('/artwork/candidates/discover', { work_id:workId, kind:imageKind })
      const found = result.items?.candidates || []
      setCandidates(found)
      if (!found.length) setMessage('暂无可核对的图片')
    } catch (value) { setError((value as Error).message) } finally { setBusy('') }
  }

  async function approveArtwork(item: { candidate_id: string }) {
    setBusy(item.candidate_id); setError(''); setMessage('')
    try {
      await post('/artwork/candidates/approve',{candidate_id:item.candidate_id})
      setCandidates(previous=>previous.filter(candidate=>candidate.candidate_id!==item.candidate_id))
      setMessage('已更新图片'); onSaved?.()
    } catch (value) { setError((value as Error).message) } finally { setBusy('') }
  }

  return <Drawer open={open} onOpenChange={value => { if (!value) onClose() }} title="元数据" size="xl">
    <div className="space-y-4">
      {error && <Notice error={error} />}
      {message && <p role="status" className="rounded-lg border border-green-500/30 bg-green-500/10 p-3 text-sm text-green-200">{message}</p>}
      {!draft && !error && <Skeleton count={4} />}
      {draft && <>
        <Card className="space-y-3 p-3">
          <h2 className="text-sm font-semibold">作品 ID</h2>
          {idFields.map(name => <TextInput key={name} label={name === 'bangumi' ? 'Bangumi' : name.toUpperCase()} inputMode="numeric" value={draft.provider_ids?.[name] || ''} onValueChange={value => setId(name, value)} />)}
          <Select label="TMDB 类型" value={kind} onValueChange={setKind} options={[{value:'tv',label:'剧集'},{value:'movie',label:'电影'}]} />
          {kind==='tv'&&<div className="grid grid-cols-2 gap-2">
            <TextInput label="TMDB 季度" inputMode="numeric" value={season} onValueChange={setSeason} />
            <TextInput label="单集条目（可选）" inputMode="numeric" value={specific} onValueChange={setSpecific} />
          </div>}
        </Card>
        <Card className="space-y-3 p-3">
          <h2 className="text-sm font-semibold">剧集映射</h2>
          <div className="max-h-80 space-y-2 overflow-auto">{(draft.episodes || []).map(row => <div key={`${row.bangumi_episode_id}-${row.tmdb_season_number}-${row.tmdb_episode_number}`} className="grid grid-cols-2 gap-2 rounded border border-[--border] p-2 text-xs"><span>Bangumi E{row.bangumi_episode_number} · {row.bangumi_episode_id || '无 ID'}</span><span>TMDB S{row.tmdb_season_number}E{row.tmdb_episode_number} · {row.tmdb_id || '无 ID'}</span><span className="text-[--muted]">{row.manual ? '手动' : row.source || 'catalog'}</span><span className="text-[--muted]">{row.confidence || '未知'}</span></div>)}</div>
          {!draft.episodes?.length && <p className="text-sm text-[--muted]">暂无已确认映射</p>}
          <details className="space-y-2">
            <summary className="cursor-pointer text-sm">添加或修正映射</summary>
            <div className="grid gap-2 sm:grid-cols-2">
              {([{ key:'id', label:'Bangumi 剧集 ID' },{ key:'number', label:'Bangumi 集号' },
                { key:'season', label:'TMDB 季号' },{ key:'episode', label:'TMDB 集号' }] as const)
                .map(({key,label})=><TextInput key={key} label={label} inputMode="numeric" value={episode[key]}
                  onValueChange={value=>setEpisode(previous=>({...previous,[key]:value.replace(/\D/g,'')}))} />)}
            </div>
          </details>
        </Card>
        <div className="flex flex-wrap gap-2"><Button intent="primary" loading={busy === 'save'} disabled={Boolean(busy)} onClick={save}>保存</Button><Button intent="gray-outline" loading={busy === 'refresh'} disabled={Boolean(busy)} onClick={refreshEpisodes}>刷新剧集图</Button></div>
        <Card className="space-y-3 p-3">
          <h2 className="text-sm font-semibold">作品图片</h2>
          <div className="flex flex-wrap gap-2">
            <Button intent="gray-outline" loading={busy==='poster'} disabled={!!busy} onClick={()=>findArtwork('poster')}>获取海报</Button>
            <Button intent="gray-outline" loading={busy==='backdrop'} disabled={!!busy} onClick={()=>findArtwork('backdrop')}>获取背景</Button>
          </div>
          <ArtworkReview candidates={candidates} busy={busy} onApprove={approveArtwork} />
        </Card>
      </>}
    </div>
  </Drawer>
}
