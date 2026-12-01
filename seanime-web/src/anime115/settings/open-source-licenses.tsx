import { Card } from '@/components/ui/card'

const notices = [
  { name: 'Seanime 前端组件', license: 'GPL-3.0', source: 'https://github.com/5rahim/seanime' },
  { name: 'React', license: 'MIT', source: 'https://github.com/facebook/react/blob/main/LICENSE' },
  { name: 'Radix UI', license: 'MIT', source: 'https://github.com/radix-ui/primitives/blob/main/LICENSE' },
  { name: 'React Icons', license: '图标集许可', source: 'https://react-icons.github.io/react-icons/' },
  { name: 'Inter、Noto Sans SC 字体', license: 'OFL-1.1', source: 'https://openfontlicense.org/' },
  { name: 'Bangumi、TMDB 等资料', license: '数据与素材署名', source: 'https://github.com/yywyao/anime-115/blob/main/NOTICE-Catalog-Data.md' },
]

/** Compact, user-facing license list. Full notices remain in the repository. */
export function OpenSourceLicenses() {
  return <Card className="space-y-3 p-4" aria-label="开源许可">
    <h2 className="text-base font-semibold">开源许可</h2>
    <div className="divide-y divide-[--border]">
      {notices.map(item => <div key={item.name} className="flex flex-wrap items-center justify-between gap-2 py-2 text-sm">
        <span>{item.name}</span><span className="text-[--muted]">{item.license} · <a className="underline" href={item.source} target="_blank" rel="noreferrer">来源</a></span>
      </div>)}
    </div>
    <div className="flex items-center gap-3 text-xs text-[--muted]">
      <a href="https://www.themoviedb.org/" target="_blank" rel="noreferrer"><img src="/provider-logos/tmdb-official.svg" alt="TMDB" className="h-7 w-auto" /></a>
      <p>This product uses the TMDB API but is not endorsed or certified by TMDB.</p>
    </div>
  </Card>
}
