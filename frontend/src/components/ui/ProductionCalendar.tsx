import { useEffect, useMemo, useState } from 'react'
import { api } from '../../lib/api'
import type { CalendarEvent } from '../../lib/api'

const DAY_NAMES = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']

// Published reads as done, scheduled as upcoming. The design keys chip colour to
// project; with one channel live that would render a single flat colour, so the
// useful axis here is delivery state instead.
const CHIP_STYLES: Record<CalendarEvent['kind'], string> = {
  published: 'bg-tertiary-container/80 text-on-tertiary-container',
  scheduled: 'bg-secondary-container/80 text-on-secondary-container',
}

interface Cell {
  date: Date
  inMonth: boolean
  key: string
}

function monthKey(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
}

function dayKey(d: Date): string {
  return `${monthKey(d)}-${String(d.getDate()).padStart(2, '0')}`
}

/** Six weeks starting from the Sunday on or before the 1st, so the grid never reflows. */
function buildCells(cursor: Date): Cell[] {
  const first = new Date(cursor.getFullYear(), cursor.getMonth(), 1)
  const start = new Date(first)
  start.setDate(first.getDate() - first.getDay())
  return Array.from({ length: 42 }, (_, i) => {
    const date = new Date(start)
    date.setDate(start.getDate() + i)
    return { date, inMonth: date.getMonth() === cursor.getMonth(), key: dayKey(date) }
  })
}

function groupByDay(events: CalendarEvent[]): Map<string, CalendarEvent[]> {
  const byDay = new Map<string, CalendarEvent[]>()
  for (const e of events) {
    const bucket = byDay.get(e.date)
    if (bucket) bucket.push(e)
    else byDay.set(e.date, [e])
  }
  return byDay
}

function EventChip({ event }: { event: CalendarEvent }) {
  return (
    <div
      title={`${event.title} — ${event.channel_name} (${event.platform})`}
      className={`${CHIP_STYLES[event.kind]} text-[10px] px-2 py-0.5 rounded truncate font-medium`}
    >
      {event.title}
    </div>
  )
}

function DayNumber({ day, inMonth, isToday }: { day: number; inMonth: boolean; isToday: boolean }) {
  if (isToday) {
    return (
      <>
        <div className="absolute top-1 left-1 w-5 h-5 bg-artsy-pink rounded-full flex items-center justify-center">
          <span className="text-xs text-linen font-medium">{day}</span>
        </div>
        <div className="mt-6" />
      </>
    )
  }
  return (
    <span
      className={
        inMonth
          ? 'text-xs text-ink font-medium ml-1 mt-1'
          : 'text-xs text-outline ml-1 mt-1 opacity-50'
      }
    >
      {day}
    </span>
  )
}

export default function ProductionCalendar() {
  const [cursor, setCursor] = useState(() => new Date())
  const [events, setEvents] = useState<CalendarEvent[]>([])
  const [error, setError] = useState<string | null>(null)

  const month = monthKey(cursor)

  useEffect(() => {
    let active = true
    api
      .calendar(month)
      .then(res => {
        if (active) setEvents(res.events)
      })
      .catch(err => {
        if (active) setError(String(err))
      })
    return () => {
      active = false
    }
  }, [month])

  const cells = useMemo(() => buildCells(cursor), [cursor])
  const byDay = useMemo(() => groupByDay(events), [events])
  const todayKey = dayKey(new Date())

  const shiftMonth = (delta: number) =>
    setCursor(prev => new Date(prev.getFullYear(), prev.getMonth() + delta, 1))

  return (
    <div className="mb-stack-lg">
      <div className="flex justify-between items-end mb-4">
        <h3 className="font-headline-md text-headline-md text-ink">Production Calendar</h3>
        <div className="flex items-center gap-4">
          <button
            onClick={() => shiftMonth(-1)}
            aria-label="Previous month"
            className="text-outline hover:text-ink transition-colors"
          >
            <span className="material-symbols-outlined">chevron_left</span>
          </button>
          <span className="font-body-lg text-body-lg text-ink font-medium">
            {cursor.toLocaleDateString(undefined, { month: 'long', year: 'numeric' })}
          </span>
          <button
            onClick={() => shiftMonth(1)}
            aria-label="Next month"
            className="text-outline hover:text-ink transition-colors"
          >
            <span className="material-symbols-outlined">chevron_right</span>
          </button>
        </div>
      </div>

      <div className="bg-parchment border border-outline-variant/50 rounded-lg overflow-hidden">
        <div className="grid grid-cols-7 border-b border-outline-variant/50 bg-linen/50">
          {DAY_NAMES.map(d => (
            <div key={d} className="p-2 text-center font-label-caps text-label-caps text-outline">
              {d}
            </div>
          ))}
        </div>

        {/* gap-[1px] over a tinted background is what draws the grid rules */}
        <div className="grid grid-cols-7 bg-outline-variant/20 gap-[1px]">
          {cells.map(cell => {
            const weekend = cell.date.getDay() === 0 || cell.date.getDay() === 6
            return (
              <div
                key={cell.key}
                className={`min-h-[100px] p-1 flex flex-col gap-1 relative ${
                  weekend ? 'bg-linen/30' : 'bg-parchment'
                }`}
              >
                <DayNumber
                  day={cell.date.getDate()}
                  inMonth={cell.inMonth}
                  isToday={cell.key === todayKey}
                />
                {(byDay.get(cell.key) ?? []).map(e => (
                  <EventChip key={`${e.video_id}-${e.platform}`} event={e} />
                ))}
              </div>
            )
          })}
        </div>
      </div>

      {error && <p className="text-xs text-error mt-2">Could not load calendar: {error}</p>}
    </div>
  )
}
