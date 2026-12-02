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
import { api } from '../api.js'

type Event = { work_id: string; title: string; date: string; time: string | null; episode: number | null; background?: string; backdrop_candidates?: string[]; upcoming: boolean }
type CalendarData = { month: string; timezone: string; today: string; events: Event[] }
type View = 'all' | 'collection' | 'following'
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

function CalendarEvent({ item, compact }: { item: Event; compact?: boolean }) {
    const extra = [item.episode == null ? '' : `第 ${item.episode} 集`, item.time, item.upcoming ? '预计' : ''].filter(Boolean).join(' · ')
    return <SeaLink href={'/detail/' + encodeURIComponent(item.work_id)} className={cn(
        'relative isolate block overflow-hidden rounded-[--radius] border bg-[--paper] transition-colors hover:bg-[--subtle]/30 focus-visible:ring-2 focus-visible:ring-[--brand]',
        compact ? 'px-2 py-1.5 text-xs' : 'min-h-14 px-3 py-2 text-sm',
    )}>
        {Boolean(item.background || item.backdrop_candidates?.length) && <>
            <ArtworkImage candidates={[item.backdrop_candidates, item.background]} alt="" fill loading="lazy" className="-z-20 object-cover opacity-40" />
            <span className="absolute inset-0 -z-10 bg-gradient-to-r from-[--paper] via-[--paper]/75 to-[--paper]/30" />
        </>}
        <span className={cn('block font-semibold', compact && 'truncate')} title={item.title}>{item.title}</span>
        {extra && <span className="block truncate leading-snug text-[--muted]">{extra}</span>}
    </SeaLink>
}

export function ReleaseCalendar({ user }: { user?: { id: number } | null }) {
    const [month, setMonth] = React.useState('')
    const [view, setView] = React.useState<View>('all')
    const [selected, setSelected] = React.useState<Day | null>(null)
    const trigger = React.useRef<HTMLButtonElement | null>(null)
    const query = useQuery({ queryKey: ['release-calendar', user?.id, month, view], refetchOnWindowFocus: false,
        queryFn: ({signal}) => api('/calendar/month?' + new URLSearchParams({month,view}), {signal}) as Promise<CalendarData> })
    const currentMonth = month || query.data?.month || new Date().toISOString().slice(0, 7)
    const days = monthDays(currentMonth, query.data?.events || [])
    const [year, numeral] = currentMonth.split('-').map(Number)
    const today = query.data?.today

    function choose(day: Day, event: React.MouseEvent<HTMLButtonElement>) {
        trigger.current = event.currentTarget
        setSelected(day)
    }

    return <div className="flex h-full flex-col rounded-xl border" data-schedule-calendar>
        <header className="relative flex flex-none items-center justify-center gap-2 rounded-t-xl border-b bg-[--background] px-2 py-3 sm:gap-4 sm:px-6" data-schedule-calendar-header>
            <IconButton aria-label="上个月" icon={<AiOutlineArrowLeft />} rounded intent="gray-outline" size="sm" onClick={() => setMonth(monthAt(currentMonth,-1))} />
            <h1 className="flex-1 text-center text-base font-semibold sm:text-lg"><time dateTime={currentMonth}>{year} 年 {numeral} 月</time></h1>
            <IconButton aria-label="下个月" icon={<AiOutlineArrowRight />} rounded intent="gray-outline" size="sm" onClick={() => setMonth(monthAt(currentMonth,1))} />
            <Popover trigger={<IconButton aria-label="日历设置" icon={<BiCog />} intent="gray-basic" size="sm" />} className="w-56 max-w-[calc(100vw-2rem)] space-y-3">
                <RadioGroup label="显示" value={view} onValueChange={value => setView(value as View)} options={[
                    { label: '全部动漫', value: 'all' },
                    ...(user ? [{ label: '我的收藏', value: 'collection' },{ label: '正在追番', value: 'following' }] : []),
                ]} />
                <p className="text-xs text-[--muted]">{query.data?.timezone}</p>
                <Button size="sm" intent="gray-outline" onClick={() => setMonth('')}>回到本月</Button>
            </Popover>
        </header>
        {query.isError && <div className="flex items-center justify-center gap-2 p-3" role="alert">{query.error.message}<Button size="sm" onClick={() => query.refetch()}>重试</Button></div>}
        {query.isPending && <p className="px-3 py-2 text-sm text-[--muted]" role="status">加载中…</p>}
        <div className="hidden overflow-hidden rounded-b-xl md:block" data-schedule-calendar-desktop>
            <div className="grid grid-cols-7 gap-2 border-b px-2 text-center text-sm font-semibold">
                {weekdays.map(day => <span key={day} className="py-2">{day}</span>)}
            </div>
            <div className="grid grid-cols-7 gap-2 p-2" data-schedule-calendar-desktop-grid>
                {days.map(day => <section key={day.date} className={cn('min-h-24 min-w-0 space-y-1 rounded-lg border bg-[--background] p-1.5', !day.current && 'opacity-55')} aria-label={day.date}>
                    <button type="button" aria-label={day.date + ' 播出详情'} aria-current={day.date === today ? 'date' : undefined}
                        className={cn('grid size-7 place-items-center rounded-full text-xs font-semibold',day.date === today && 'bg-[--foreground] text-[--background]')}
                        onClick={event => choose(day,event)}>{Number(day.date.slice(-2))}</button>
                    {day.events.slice(0,MAX_EVENT_COUNT).map(item => <CalendarEvent key={`${item.work_id}:${item.episode}`} item={item} compact />)}
                    {day.events.length>MAX_EVENT_COUNT && <button type="button" className="px-1 text-xs text-[--muted] hover:underline" onClick={event => choose(day,event)}>还有 {day.events.length-MAX_EVENT_COUNT} 项</button>}
                </section>)}
            </div>
        </div>
        <div className="divide-y md:hidden" data-schedule-calendar-mobile-list-days>
            {days.filter(day => day.current && (day.events.length || day.date === today)).map(day => <section key={day.date} className="space-y-2 p-3">
                <button type="button" className="flex w-full items-center gap-2 text-sm font-semibold" aria-current={day.date===today ? 'date':undefined} onClick={event => choose(day,event)}>
                    <span className={cn('grid size-8 place-items-center rounded-full bg-[--subtle]/30',day.date===today && 'bg-[--foreground] text-[--background]')}>{Number(day.date.slice(-2))}</span>
                    <span>{weekdays[(new Date(day.date+'T00:00:00Z').getUTCDay()+6)%7]}</span><span className="ml-auto text-[--muted]">{day.events.length} 项</span>
                </button>
                {day.events.slice(0,MAX_EVENT_COUNT).map(item => <CalendarEvent key={`${item.work_id}:${item.episode}`} item={item} />)}
                {day.events.length>MAX_EVENT_COUNT && <Button size="sm" intent="gray-basic" onClick={event => choose(day,event)}>还有 {day.events.length-MAX_EVENT_COUNT} 项</Button>}
            </section>)}
            {!query.isPending && !query.isError && !query.data?.events.length && <p className="p-4 text-center text-sm text-[--muted]">本月暂无播出记录</p>}
        </div>
        <Modal title={selected?.date} open={!!selected} onOpenChange={open => !open && setSelected(null)}
            onCloseAutoFocus={event => { event.preventDefault(); trigger.current?.focus() }}>
            <div className="max-h-[65dvh] space-y-2 overflow-y-auto">{selected?.events.length
                ? selected.events.map(item => <CalendarEvent key={`${item.work_id}:${item.episode}`} item={item} />)
                : <p className="text-sm text-[--muted]">当天暂无播出记录</p>}</div>
        </Modal>
    </div>
}
