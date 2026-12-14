import { useQuery } from '@tanstack/react-query'
import React from 'react'
import { api } from '../api.js'
import { mapWork, type BrowseData, type BrowseWork, type WorkRecord } from '../browse-data'
import { standardGenres } from '../catalogue-genres.js'
import { DiscoverTrending } from './discover-trending'
import { MediaGenreSelector } from './media-genre-selector'


export function DiscoveryRows({data, compact = false}: {data: BrowseData; compact?: boolean}) {
    const [genre, setGenre] = React.useState('')
    const query = useQuery({
        queryKey: ['anilist-ranking','now'], retry: false, staleTime: 300_000,
        queryFn: ({signal}) => api('/catalog/anilist/ranking?category=now&page=1', {signal}) as Promise<{works: WorkRecord[]}>,
    })
    const local = new Map([...data.seasonal,...data.previous,...data.upcoming,...data.recent].map(w=>[w.id,w]))
    const ranked = new Map<string,BrowseWork>()
    for (const row of query.data?.works || []) {
        const w = mapWork(row)
        if (!w || !local.has(w.id)) continue
        const card = local.get(w.id)!
        ranked.set(w.id,{...card, genres: card.genres.length ? card.genres : w.genres})
    }
    // A partial external ranking can boost a card but never restrict the local rail.
    for (const work of data.trending) if (!ranked.has(work.id)) ranked.set(work.id,work)
    const now = [...ranked.values()]
    const rows: [string,BrowseWork[]][] = [['现在热门',now]]
    if (!compact) rows.push(['最近更新',data.recent],['本季热门',data.popular],['上季高分',data.previous],
        ['即将开播',data.upcoming],['热门剧场版',data.movies])
    const items = rows.flatMap(([,works])=>works)
    const genres = new Set(items.flatMap(w=>w.genres))
    const select = (name:string,id:string,value:string,action:(id:string)=>void) =>
        ({name,isCurrent:id===value,onClick:()=>action(id)})
    const filtered = rows.map(([title,works])=>({title,items:works.filter(w=>
        (!genre || w.genres.includes(genre)))})).filter(row=>row.items.length)
    if (!items.length) return null
    return <div className="min-w-0 space-y-6" data-anilist-ranking>
        {!!genres.size && <div className="min-w-0 overflow-hidden">
            {!!genres.size && <MediaGenreSelector items={[select('全部题材','',genre,setGenre),
                ...standardGenres.filter((g:string)=>genres.has(g)).map((g:string)=>select(g,g,genre,setGenre))]} />}
        </div>}
        {filtered.map(row=><DiscoverTrending key={row.title} {...row} />)}
        {!filtered.length && <p role="status">没有符合筛选条件的作品</p>}
    </div>
}
