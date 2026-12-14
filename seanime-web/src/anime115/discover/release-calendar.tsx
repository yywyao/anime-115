// Seanime v3.10.5 schedule/_components/schedule-calendar.tsx, GPL-3.0.
// Anime115 adaptation 2026-11-30, connected to its dated episode catalogue.
import { ArtworkImage } from '../artwork'
import { SeaLink } from '@/components/shared/sea-link'
import { Button, IconButton } from '@/components/ui/button'
import { cn } from '@/components/ui/core/styling'
import { Modal } from '@/components/ui/modal'
import { Popover } from '@/components/ui/popover'
import { RadioGroup } from '@/components/ui/radio-group'
import { useQuery } from '@tanstack/react-query'
import React from 'react'
import { AiOutlineArrowLeft, AiOutlineArrowRight } from 'react-icons/ai'
import { BiCog } from 'react-icons/bi'
import { LuChevronDown, LuImage } from 'react-icons/lu'
import { api } from '../api.js'

type Event = { work_id: string; title: string; date: string; time: string | null; episode: number | null; event_type?: 'episode' | 'premiere'; background?: string; backdrop_candidates?: string[]; background_focus?: { x: number; y: number }; upcoming: boolean }
type CalendarData = { month: string; timezone: string; today: string; events: Event[]; complete?: boolean; refreshing?: boolean; retry_after?: number | null }
type View = 'collection' | 'following' | 'all'
type Day = { date: string; current: boolean; events: Event[] }
const weekdays = ['周一','周二','周三','周四','周五','周六','周日']
const MAX_EVENT_COUNT = 4

function monthAt(start: string, offset: number) {
    const [year, month] = start.split('-').map(Number)
    return new Date(Date.UTC(year, month - 1 + offset, 1)).toISOString().slice(0, 7)
}

function monthDays(month: string, events: Event[]) {
    const start = new Date(month + '-01T00:00:00Z')
    const end = new Date(monthAt(month, 1) + '-01T00:00:00Z')
    const first = new Date(start)
    first.setUTCDate(first.getUTCDate() - (first.getUTCDay() + 6) % 7)
    end.setUTCDate(end.getUTCDate() + (8 - end.getUTCDay()) % 7)
    const byDate = new Map<string, Event[]>()
    for (const event of events) {
        const dates = byDate.get(event.date) || []
        dates.push(event)
        byDate.set(event.date, dates)
    }
    const result: Day[] = []
    for (const cursor = first; cursor < end; cursor.setUTCDate(cursor.getUTCDate() + 1)) {
        const date = cursor.toISOString().slice(0, 10)
        result.push({ date, current: date.startsWith(month), events: byDate.get(date) || [] })
    }
    return result
}

function CalendarArtwork({ item }: { item: Event }) {
    const pictures = [item.background, ...(item.backdrop_candidates || [])].flatMap(url =>
        url?.startsWith('https://image.tmdb.org/t/p/w1280/') ? [url.replace('/w1280/', '/w780/'), url] : [url])
    const focus = item.background_focus
    const position = focus && [focus.x, focus.y].every(n => Number.isFinite(n) && n >= 0 && n <= 1)
        ? `${focus.x * 100}% ${focus.y * 100}%` : 'center'
    return <span className="absolute inset-0 block overflow-hidden bg-gradient-to-br from-[--subtle] to-[--paper]" data-calendar-artwork>
        <LuImage aria-hidden="true" className="absolute inset-0 m-auto size-5 text-[--muted] opacity-40" />
        {(item.background || !!item.backdrop_candidates?.length) && <ArtworkImage landscape candidates={pictures} alt="" fill loading="lazy"
            style={{ objectPosition: position }} className="object-cover opacity-0"
            onLoad={event => { event.currentTarget.style.opacity = '1' }} />}
    </span>
}

function CalendarEvent({ item, compact }: { item: Event; compact?: boolean }) {
    const extra = [item.event_type === 'premiere' ? '首映' : item.episode == null ? '' : `第 ${item.episode} 集`, item.time, item.upcoming ? '预计' : ''].filter(Boolean).join(' · ')
    return <SeaLink href={'/detail/' + encodeURIComponent(item.work_id)} title={[item.title, extra].filter(Boolean).join(' · ')} className={cn(
        'relative flex min-w-0 items-center gap-2 rounded-[--radius] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[--brand]',
        compact ? 'px-1 py-0.5 text-xs hover:bg-[--subtle]/50 focus-visible:bg-[--subtle]/50' : 'min-h-14 border bg-[--paper] p-2 text-sm hover:bg-[--subtle]/30',
    )}>
        {!compact && <span className="relative aspect-video w-1/3 max-w-32 shrink-0 overflow-hidden rounded-md"><CalendarArtwork item={item} /></span>}
        <span className="min-w-0 flex-1">
            <span className={cn('block font-semibold', compact ? 'truncate' : 'line-clamp-2')}>{item.title}</span>
            {!compact && extra && <span className="block text-xs text-[--muted]">{extra}</span>}
        </span>
        {compact && <span className="shrink-0 text-[10px] text-[--muted]" aria-label={extra}>{item.time && <span className="mr-1 hidden xl:inline">{item.time}</span>}{item.episode != null ? `第${item.episode}集` : '首映'}</span>}
    </SeaLink>
}

type SelectDay = (day: Day, event: React.MouseEvent<HTMLButtonElement>) => void

function DayArtwork({ day, choose, today, mobile, active }: {
    day: Day; choose: SelectDay; today: boolean; mobile?: boolean; active?: string
}) {
    const works = new Map<string, Event>()
    for (const item of day.events) {
        if (!works.has(item.work_id)) works.set(item.work_id, item)
    }
    const tiles = Array.from(works.values()).slice(0, 4)
    const more = works.size - tiles.length
    return <button type="button" aria-label={day.date + ' 播出详情' + (more ? `，另有 ${more} 部作品` : '')}
        aria-haspopup="dialog" aria-current={today ? 'date' : undefined} data-calendar-mosaic={day.date}
        onClick={event => choose(day, event)}
        className={cn('relative isolate grid aspect-video shrink-0 overflow-hidden bg-[--background] text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[--brand]',
            mobile ? 'w-[44%] max-w-48 rounded-lg' : 'w-full',
            tiles.length > 1 && 'grid-cols-2 gap-px', tiles.length > 2 && 'grid-rows-2')}>
        {tiles.map((item, index) => <span key={item.work_id} data-calendar-tile={item.work_id}
            className={cn('relative min-h-0 min-w-0 overflow-hidden', tiles.length === 3 && index === 0 && 'row-span-2')}>
            <CalendarArtwork item={item} />
            {active === item.work_id && <span className="absolute inset-0 ring-2 ring-inset ring-[--brand]" />}
        </span>)}
        {!mobile && <span className={cn('absolute left-1 top-1 grid size-6 place-items-center rounded-full text-xs font-semibold',
            today ? 'bg-[--brand] text-white' : tiles.length && 'bg-black/65 text-white')}>{Number(day.date.slice(-2))}</span>}
        {more > 0 && <span data-calendar-more className="absolute bottom-1 right-1 rounded-md bg-black/80 px-1.5 py-0.5 text-xs font-semibold tabular-nums text-white">+{more}</span>}
    </button>
}

function DesktopDay({ day, today, choose }: { day: Day; today: boolean; choose: SelectDay }) {
    const [active, setActive] = React.useState<string>()
    return <section aria-label={day.date} className={cn('min-w-0 overflow-hidden rounded-lg border bg-[--paper]',
        !day.current && 'opacity-55', today && 'border-[--brand]')}>
        <DayArtwork day={day} today={today} choose={choose} active={active} />
        {day.events.length > 0 && <div className="space-y-0.5 p-1">
            {day.events.slice(0,MAX_EVENT_COUNT).map(item => <div key={`${item.work_id}:${item.episode}`}
                onMouseEnter={() => setActive(item.work_id)} onMouseLeave={() => setActive(undefined)}
                onFocus={() => setActive(item.work_id)} onBlur={() => setActive(undefined)}>
                <CalendarEvent item={item} compact />
            </div>)}
            {day.events.length>MAX_EVENT_COUNT && <button type="button" className="px-1 text-xs text-[--muted] hover:underline" onClick={event => choose(day,event)}>还有 {day.events.length-MAX_EVENT_COUNT} 项</button>}
        </div>}
    </section>
}

export function ReleaseCalendar({ user, go, searchParams }: {
    user?: { id: number } | null
    go: (url: string, options: { replace: boolean }) => void
    searchParams: string
}) {
    const params = new URLSearchParams(searchParams)
    const requested = params.get('month') || ''
    const month = /^(19[5-9][0-9]|20[0-9]{2})-(0[1-9]|1[0-2])$/.test(requested) ? requested : ''
    const scope = params.get('view')
    const view: View = !user || scope === 'all' ? 'all' : scope === 'following' ? 'following' : 'collection'
    const dateView = params.get('dates') === 'upcoming' ? 'upcoming' : 'all'
    function change(key: 'month' | 'view' | 'dates', value: string) {
        const next = new URLSearchParams({ month, view, dates: dateView })
        next.set(key, value)
        for (const field of ['month', 'view', 'dates']) {
            if (!next.get(field) || (field === 'dates' && next.get(field) === 'all')) next.delete(field)
        }
        go('/calendar' + (next.size ? '?' + next : ''), { replace: true })
    }
    const setMonth = (value: string) => change('month', value)
    const [dayOverrides, setDayOverrides] = React.useState<Record<string, boolean>>({})
    const [selected, setSelected] = React.useState<Day | null>(null)
    const trigger = React.useRef<HTMLButtonElement | null>(null)
    const query = useQuery<CalendarData>({ enabled: view === 'all' || !!user, queryKey: ['release-calendar', user?.id, month, view], refetchOnWindowFocus: true,
        refetchInterval: query => {
            const data = query.state.data
            if (data?.refreshing) return 2000
            return data?.retry_after && data.retry_after > 0 ? data.retry_after * 1000 : false
        },
        queryFn: ({signal}) => api('/calendar/month?' + new URLSearchParams({month,view}), {signal}) as Promise<CalendarData> })
    const currentMonth = month || query.data?.month || new Date().toISOString().slice(0, 7)
    const today = query.data?.today
    const visible = (query.data?.events || []).filter(item => dateView === 'all' || !today || item.date >= today)
    // The API includes adjacent dates for the desktop grid. Count only the requested month.
    const days = monthDays(currentMonth, visible)
    // Adjacent dates belong in the grid, but not in the month totals.
    const events = visible.filter(item => item.date.startsWith(currentMonth + '-'))
    const selectedDay = days.find(day => day.date === selected?.date)
    const [year, numeral] = currentMonth.split('-').map(Number)
    const works = new Set(events.map(item => item.work_id)).size
    const episodes = events.filter(item => item.event_type !== 'premiere' && item.episode != null).length
    const mobileDays = days.filter(day => day.current && (day.events.length || day.date === today)
        && (dateView === 'all' || !today || day.date >= today))
    React.useEffect(() => { setSelected(null); setDayOverrides({}) }, [month, view, user?.id])

    function choose(day: Day, event: React.MouseEvent<HTMLButtonElement>) {
        trigger.current = event.currentTarget
        setSelected(day)
    }

    return <div className="flex h-full flex-col rounded-xl border" data-schedule-calendar>
        <header className="relative flex flex-none items-center justify-center gap-2 rounded-t-xl border-b bg-[--background] px-2 py-3 sm:gap-4 sm:px-6" data-schedule-calendar-header>
            <IconButton aria-label="上个月" icon={<AiOutlineArrowLeft />} rounded intent="gray-outline" size="sm" className="min-h-11 min-w-11 md:min-h-0 md:min-w-0" onClick={() => setMonth(monthAt(currentMonth,-1))} />
            <h1 className="min-w-0 flex-1 whitespace-nowrap text-center text-sm font-semibold sm:text-lg"><time dateTime={currentMonth}>{year} 年 {numeral} 月</time></h1>
            <IconButton aria-label="下个月" icon={<AiOutlineArrowRight />} rounded intent="gray-outline" size="sm" className="min-h-11 min-w-11 md:min-h-0 md:min-w-0" onClick={() => setMonth(monthAt(currentMonth,1))} />
            <Popover trigger={<IconButton aria-label="日历设置" icon={<BiCog />} intent="gray-basic" size="sm" className="min-h-11 min-w-11 md:min-h-0 md:min-w-0" />} className="w-56 max-w-[calc(100vw-2rem)] space-y-3">
                <RadioGroup label="显示" value={view} onValueChange={value => change('view', value)} options={[
                    { label: '公共月历', value: 'all' },
                    ...(user ? [{ label: '我的收藏', value: 'collection' },{ label: '正在追番', value: 'following' }] : []),
                ]} />
                <RadioGroup label="日期" value={dateView} onValueChange={value => change('dates', value)} options={[
                    { label: '全部日期', value: 'all' },
                    { label: '今天及以后', value: 'upcoming' },
                ]} />
                <p className="text-xs text-[--muted]">{query.data?.timezone}</p>
                <Button size="sm" intent="gray-outline" onClick={() => setMonth('')}>回到本月</Button>
            </Popover>
        </header>
        {query.data && <p className="border-b px-3 py-2 text-center text-xs text-[--muted]" data-calendar-counts>
            {dateView === 'upcoming' ? '今天及以后' : '当月'} · {works} 部作品 · {episodes} 集
        </p>}
        {query.isError && <div className="flex items-center justify-center gap-2 p-3" role="alert">{query.error.message}<Button size="sm" onClick={() => query.refetch()}>重试</Button></div>}
        {!user && <p className="p-3 text-center text-sm">登录后查看收藏月历</p>}
        {user && query.isPending && <p className="px-3 py-2 text-sm text-[--muted]" role="status">加载中…</p>}
        {!query.isError && !!query.data?.events.length && query.data?.complete === false && !query.data.refreshing && (
            <p className="px-3 py-2 text-sm text-[--muted]" role="status">{query.data.events.length ? '部分放送日期尚未确认' : '放送资料暂不完整'}</p>
        )}
        <div className="hidden overflow-hidden rounded-b-xl md:block" data-schedule-calendar-desktop>
            <div className="grid grid-cols-7 gap-2 border-b px-2 text-center text-sm font-semibold">
                {weekdays.map(day => <span key={day} className="py-2">{day}</span>)}
            </div>
            <div className="grid grid-cols-7 gap-2 p-2" data-schedule-calendar-desktop-grid>
                {days.map(day => <DesktopDay key={day.date} day={day} today={day.date === today} choose={choose} />)}
            </div>
        </div>
        <div className="divide-y md:hidden" data-schedule-calendar-mobile-list-days>
            {mobileDays.map(day => {
                const expanded = dayOverrides[day.date] ?? day.date === today
                return <section key={day.date} className="space-y-2 p-3">
                <div className="flex items-center gap-2">
                    {day.events.length > 0 && <DayArtwork mobile day={day} today={day.date === today} choose={choose} />}
                    <button type="button" className="flex min-h-11 min-w-0 flex-1 items-center gap-1 text-sm font-semibold" aria-current={day.date===today ? 'date':undefined}
                        aria-expanded={expanded} aria-controls={'calendar-mobile-' + day.date}
                        onClick={() => setDayOverrides(previous => ({ ...previous, [day.date]: !expanded }))}>
                        <span className={cn('grid size-7 shrink-0 place-items-center rounded-full bg-[--subtle]/30',day.date===today && 'bg-[--foreground] text-[--background]')}>{Number(day.date.slice(-2))}</span>
                        <span>{weekdays[(new Date(day.date+'T00:00:00Z').getUTCDay()+6)%7]}</span>
                        <span className="ml-auto text-xs text-[--muted]">{day.events.length} 项</span>
                        <LuChevronDown aria-hidden="true" className={cn('size-4 shrink-0 transition-transform', expanded && 'rotate-180')} />
                    </button>
                </div>
                <div id={'calendar-mobile-' + day.date} hidden={!expanded} className="space-y-2">
                    {expanded && day.events.slice(0,MAX_EVENT_COUNT).map(item => <CalendarEvent key={`${item.work_id}:${item.episode}`} item={item} />)}
                    {expanded && day.events.length>MAX_EVENT_COUNT && <Button size="sm" className="min-h-11" intent="gray-basic" onClick={event => choose(day,event)}>还有 {day.events.length-MAX_EVENT_COUNT} 项</Button>}
                </div>
            </section>})}
            {!query.isPending && !query.isError && !mobileDays.length && (dateView === 'upcoming' || query.data?.refreshing || query.data?.complete !== false) && <p className="p-4 text-center text-sm text-[--muted]">{query.data?.refreshing ? '加载中…' : dateView === 'upcoming' ? '这段时间暂无播出记录' : '本月暂无播出记录'}</p>}
        </div>
        <Modal title={selected?.date} open={!!selected} onOpenChange={open => !open && setSelected(null)}
            onCloseAutoFocus={event => { event.preventDefault(); trigger.current?.focus() }}>
            <div className="max-h-[65dvh] space-y-2 overflow-y-auto">{selectedDay?.events.length
                ? selectedDay.events.map(item => <CalendarEvent key={`${item.work_id}:${item.episode}`} item={item} />)
                : <p className="text-sm text-[--muted]">当天暂无播出记录</p>}</div>
        </Modal>
    </div>
}
