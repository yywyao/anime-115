import { useState } from 'react'
import { api } from '../api'
import RulesPanel from '../components/RulesPanel'
import HelpTip from '../components/HelpTip'
import { useToast } from '../App'

export default function RulesPage() {
  const toast = useToast()
  const [titles, setTitles] = useState('')
  const [tested, setTested] = useState<any[]>([])
  const [io, setIo] = useState('')
  const [busy, setBusy] = useState(false)
  const [rev, setRev] = useState(0)

  async function testRules() {
    const lines = titles.split('\n').map(x => x.trim()).filter(Boolean).slice(0, 50)
    if (!lines.length) { toast.push('请先粘贴至少一条标题样例', 'err'); return }
    setBusy(true)
    try {
      const r = await api.testRules(lines)
      setTested(r.items || [])
    } catch (e: any) {
      toast.push(e?.message || '规则测试失败', 'err')
    } finally { setBusy(false) }
  }

  async function exportRules() {
    setBusy(true)
    try {
      const r = await api.exportRules()
      setIo(JSON.stringify(r, null, 2))
      toast.push('规则已生成，可复制保存', 'ok')
    } catch (e: any) {
      toast.push(e?.message || '导出失败', 'err')
    } finally { setBusy(false) }
  }

  async function importRules(replace: boolean) {
    setBusy(true)
    try {
      const parsed = JSON.parse(io || '{}')
      const rules = Array.isArray(parsed) ? parsed : parsed.rules
      if (!Array.isArray(rules)) throw new Error('JSON 中缺少 rules 数组')
      const r = await api.importRules(rules, replace)
      toast.push(`已导入 ${r.imported} 条规则`, 'ok')
      setRev(x => x + 1)
    } catch (e: any) {
      toast.push(e?.message || '导入失败，请检查 JSON 格式', 'err')
    } finally { setBusy(false) }
  }

  return (
    <div className="page-shell">
      <header className="page-head">
        <div className="flex items-center gap-1">
          <h1 className="page-title">订阅规则</h1>
          <HelpTip topic="rules" />
        </div>
      </header>
      <RulesPanel key={rev} />

      <section className="card mt-6 !p-4" aria-label="规则测试与导入导出">
        <h2 className="section-title mb-3">规则测试与导入导出</h2>
        <label className="mb-2 block text-xs text-fg-3" htmlFor="rule-test-titles">粘贴片源标题样例（每行一条，最多 50 条）</label>
        <textarea id="rule-test-titles" rows={4} value={titles} onChange={e => setTitles(e.target.value)}
          placeholder="[雪飘工作室] 名侦探光之美少女！ - 46 [1080p][简繁日外挂]" className="input mb-2 w-full" />
        <div className="mb-3 flex flex-wrap gap-2">
          <button className="btn-secondary min-h-10" disabled={busy} onClick={testRules}>测试规则</button>
          <button className="btn-secondary min-h-10" disabled={busy} onClick={exportRules}>导出规则 JSON</button>
          <button className="btn-secondary min-h-10" disabled={busy || !io.trim()} onClick={() => importRules(false)}>导入并合并</button>
          <button className="btn-secondary min-h-10" disabled={busy || !io.trim()} onClick={() => importRules(true)}>导入替换</button>
        </div>
        {tested.length > 0 && (
          <div className="mb-4 divide-y divide-line-1 text-[13px]">
            {tested.map((row, i) => (
              <div key={i} className="py-2">
                <p className="break-all text-fg-1">{row.title}</p>
                <p className="mt-1 text-xs text-fg-3">
                  {row.group || '未识别字幕组'} · {row.resolution || '未知分辨率'} · 第 {row.episode ?? '—'} 集 ·{' '}
                  {row.matched ? <span className="text-state-ok">命中：{row.matched.name}</span> : <span className="text-state-warn">无规则命中</span>}
                </p>
              </div>
            ))}
          </div>
        )}
        <label className="mb-2 block text-xs text-fg-3" htmlFor="rule-io">规则 JSON（导出结果或导入内容）</label>
        <textarea id="rule-io" rows={4} value={io} onChange={e => setIo(e.target.value)}
          placeholder="点击“导出规则 JSON”生成，或粘贴待导入的 JSON" className="input w-full font-mono text-xs" />
      </section>
    </div>
  )
}