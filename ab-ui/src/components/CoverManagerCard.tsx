import { useCallback, useEffect, useState } from 'react'
import { api, artSrc } from '../api'
import { useToast } from '../App'

const LANGS: { key: string; label: string }[] = [
  { key: 'none', label: '无语言' },
  { key: 'zh', label: '中文' },
  { key: 'ja', label: '日本語' },
  { key: 'en', label: 'English' },
]
const LANGS_KEYS: Record<string, string> = { none: '', zh: 'zh', ja: 'ja', en: 'en' }

const DEFAULT_RANKS = {
  poster: { none: 1, zh: 1, ja: 1, en: 1 },
  backdrop: { none: 1, zh: 1, ja: 1, en: 1 },
}

export default function CoverManagerCard() {
  const toast = useToast()
  const [prefs, setPrefs] = useState<any>(null)
  const [ranks, setRanks] = useState<any>(DEFAULT_RANKS)
  const [busy, setBusy] = useState(false)
  const [schemeName, setSchemeName] = useState('')
  const [picked, setPicked] = useState('')
  const [bgmQuery, setBgmQuery] = useState('')
  const [cand, setCand] = useState<any>(null)
  const [loadingCand, setLoadingCand] = useState(false)

  const loadPrefs = useCallback(() => {
    api.coverPrefs()
      .then((r) => {
        setPrefs(r.prefs)
        setRanks(r.prefs?.ranks || DEFAULT_RANKS)
      })
      .catch(() => {})
  }, [])

  useEffect(loadPrefs, [loadPrefs])

  async function run(fn: () => Promise<any>, okMsg: string) {
    if (busy) return
    setBusy(true)
    try {
      const r = await fn()
      if (r?.prefs) {
        setPrefs(r.prefs)
        setRanks(r.prefs.ranks || DEFAULT_RANKS)
      }
      toast.push(okMsg, 'ok')
      return r
    } catch (e: any) {
      toast.push(e?.message || '操作失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  async function loadCandidates() {
    const bgm = Number(picked || bgmQuery)
    if (!Number.isInteger(bgm) || bgm <= 0) {
      toast.push('请输入有效的 bgm 编号', 'err')
      return
    }
    setLoadingCand(true)
    try {
      const r = await api.coverCandidates(bgm)
      setCand(r)
      setPicked(String(bgm))
    } catch (e: any) {
      setCand(null)
      toast.push(e?.message || '读取候选失败', 'err')
    } finally {
      setLoadingCand(false)
    }
  }

  async function chooseOverride(cat: 'poster' | 'backdrop', path: string) {
    if (!cand) return
    const next = cand.override?.[cat] === path ? '' : path
    const r = await run(
      () => api.setCoverOverride(cand.bgm, { [cat]: next }),
      next ? `已替换该作品${cat === 'poster' ? '竖封面' : '横图'}` : '已清除该作品覆盖',
    )
    if (r) {
      setCand({ ...cand, override: r.override || {}, prefs: r.prefs })
    }
  }

  const schemes = Object.keys(prefs?.schemes || {})

  return (
    <section className="card mb-4">
      <div className="mb-1 flex items-center justify-between">
        <h2 className="section-title">封面管理与方案</h2>
        <span className="text-[11px] text-fg-4">{prefs?.active_scheme ? `当前方案：${prefs.active_scheme}` : '默认配置'}</span>
      </div>
      <p className="mb-4 text-[11.5px] leading-5 text-fg-3">
        采集器为中文、日文、英文、无语言分别保留票数/尺寸排名前 3 的候选图。全局默认按语言选择第 1–3 张（应用全部作品），也可以按作品单独替换；同类型同尺寸回退，不裁切。
      </p>

      <div className="rounded-xl bg-surface-0/50 p-3">
        <div className="mb-2 text-[12px] font-medium text-fg-1">全局默认候选排名</div>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[420px] text-left text-[12px]">
            <thead className="text-fg-4">
              <tr>
                <th className="py-1.5 font-normal">语言</th>
                <th className="py-1.5 font-normal">竖封面</th>
                <th className="py-1.5 font-normal">横图</th>
              </tr>
            </thead>
            <tbody>
              {LANGS.map((l) => (
                <tr key={l.key} className="border-t border-white/[0.05]">
                  <td className="py-1.5 text-fg-2">{l.label}</td>
                  {(['poster', 'backdrop'] as const).map((cat) => (
                    <td key={cat} className="py-1.5 pr-3">
                      <select
                        aria-label={`${l.label}${cat === 'poster' ? '竖封面' : '横图'}排名`}
                        className="input h-8 min-h-0 w-24 py-1 text-[12px]"
                        value={ranks?.[cat]?.[l.key] || 1}
                        onChange={(e) =>
                          setRanks({
                            ...ranks,
                            [cat]: { ...(ranks?.[cat] || {}), [l.key]: Number(e.target.value) },
                          })
                        }
                      >
                        <option value={1}>第 1 张</option>
                        <option value={2}>第 2 张</option>
                        <option value={3}>第 3 张</option>
                      </select>
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="mt-3 flex flex-wrap gap-2">
          <button
            className="btn-primary btn-sm"
            disabled={busy}
            onClick={() => run(() => api.saveCoverRanks(ranks), '已应用到全部作品')}
          >
            应用全部作品
          </button>
          <button
            className="btn-ghost btn-sm"
            disabled={busy}
            onClick={() => run(() => api.resetCoverPrefs(), '已恢复默认封面配置')}
          >
            恢复默认
          </button>
        </div>
      </div>

      <div className="mt-3 rounded-xl bg-surface-0/50 p-3">
        <div className="mb-2 text-[12px] font-medium text-fg-1">保存为方案</div>
        <div className="flex flex-wrap gap-2">
          <input
            className="input h-9 w-48 text-[12px]"
            value={schemeName}
            onChange={(e) => setSchemeName(e.target.value)}
            placeholder="方案名称，如：日文海报 + 无字横图"
            maxLength={40}
          />
          <button
            className="btn-secondary btn-sm"
            disabled={busy || !schemeName.trim()}
            onClick={async () => {
              const r = await run(() => api.saveCoverScheme(schemeName.trim()), '方案已保存')
              if (r) setSchemeName('')
            }}
          >
            保存当前配置
          </button>
        </div>
        {schemes.length > 0 && (
          <div className="mt-3 flex flex-wrap gap-2">
            {schemes.map((name) => (
              <span
                key={name}
                className={`inline-flex items-center gap-2 rounded-full px-3 py-1.5 text-[12px] ring-1 ring-white/10 ${
                  prefs?.active_scheme === name ? 'bg-brand-500/20 text-white' : 'bg-white/5 text-fg-2'
                }`}
              >
                <button
                  className="hover:text-white"
                  disabled={busy}
                  title="应用方案"
                  onClick={() => run(() => api.applyCoverScheme(name), `已应用方案：${name}`)}
                >
                  {name}
                </button>
                <button
                  className="text-fg-4 hover:text-state-err"
                  disabled={busy}
                  title="删除方案"
                  onClick={() => run(() => api.deleteCoverScheme(name), '方案已删除')}
                >
                  ×
                </button>
              </span>
            ))}
          </div>
        )}
      </div>

      <div className="mt-3 rounded-xl bg-surface-0/50 p-3">
        <div className="mb-2 text-[12px] font-medium text-fg-1">单作品替换</div>
        <div className="flex flex-wrap gap-2">
          <input
            className="input h-9 w-40 text-[12px]"
            inputMode="numeric"
            value={picked || bgmQuery}
            onChange={(e) => {
              setBgmQuery(e.target.value)
              setPicked(e.target.value)
            }}
            placeholder="输入 bgm 编号"
          />
          <button className="btn-secondary btn-sm" disabled={loadingCand} onClick={loadCandidates}>
            {loadingCand ? '读取中…' : '读取封面候选'}
          </button>
        </div>
        {cand && (
          <div className="mt-3">
            <div className="mb-2 text-[12px] text-fg-2">
              {cand.name}（bgm {cand.bgm}）
              {(cand.override?.poster || cand.override?.backdrop) && (
                <button
                  className="ml-2 text-[11.5px] text-fg-3 underline-offset-2 hover:text-white hover:underline"
                  disabled={busy}
                  onClick={() =>
                    run(
                      () => api.setCoverOverride(cand.bgm, { poster: '', backdrop: '' }),
                      '已清除该作品覆盖',
                    ).then((r) => r && setCand({ ...cand, override: {}, prefs: r.prefs }))
                  }
                >
                  清除该作品覆盖
                </button>
              )}
            </div>
            {(['poster', 'backdrop'] as const).map((cat) => (
              <div key={cat} className="mb-3">
                <div className="mb-1.5 text-[11.5px] text-fg-4">{cat === 'poster' ? '竖封面候选' : '横图候选'}</div>
                <div className="space-y-2">
                  {LANGS.map((l) => {
                    const arr = cand.candidates?.[cat]?.[LANGS_KEYS[l.key]] || []
                    if (!arr.length) return null
                    return (
                      <div key={l.key} className="flex flex-wrap items-center gap-2">
                        <span className="w-14 shrink-0 text-[11px] text-fg-4">{l.label}</span>
                        {arr.slice(0, 10).map((x: any, i: number) => {
                          const active = cand.override?.[cat] === x.path
                          const src = artSrc(x.path, cat === 'poster' ? 185 : 300)
                          return (
                            <button
                              key={x.path}
                              type="button"
                              disabled={busy}
                              title={`第 ${i + 1} 张 · ${x.votes || 0} 票`}
                              onClick={() => chooseOverride(cat, x.path)}
                              className={`relative overflow-hidden rounded-md ring-2 transition-all ${
                                cat === 'poster' ? 'h-[84px] w-[63px]' : 'h-[63px] w-[112px]'
                              } ${active ? 'ring-brand-400' : 'ring-white/10 hover:ring-white/40'}`}
                            >
                              {src ? (
                                <img src={src} alt="" className="h-full w-full object-cover" loading="lazy" />
                              ) : (
                                <span className="grid h-full w-full place-items-center bg-surface-2 text-[10px] text-fg-4">
                                  {i + 1}
                                </span>
                              )}
                              <span className="absolute left-1 top-1 rounded bg-black/65 px-1 text-[9px] text-white">
                                #{i + 1}
                              </span>
                            </button>
                          )
                        })}
                      </div>
                    )
                  })}
                  {!Object.values(cand.candidates?.[cat] || {}).some((a: any) => Array.isArray(a) && a.length) && (
                    <div className="text-[11.5px] text-fg-4">暂无候选（可先到设置页确认 TMDB Key 与采集器状态）</div>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </section>
  )
}