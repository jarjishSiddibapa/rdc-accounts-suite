import { useCallback, useEffect, useMemo, useState } from 'react'
import { AlertTriangle, BellRing, CheckCircle2, Mail } from 'lucide-react'
import { Link } from 'react-router-dom'
import { GlassCard } from '@/components/GlassCard'
import { Button } from '@/components/Button'
import { ErrorBanner } from '@/components/ErrorBanner'
import {
  AsOnChoice, MonthChoice, PeriodChoice, ReportsChoice, ScheduleTag, monthProblem, periodProblem, type AsOnMode,
  type AsOnSetting, type MonthMode, type MonthSetting, type PeriodMode, type PeriodSetting, type ReportOption,
  ErpSourceChoice, type ErpSourceSetting,
} from '@/components/ScheduleChoices'
import { ApiError, get, put } from '@/lib/api'
import { useAuth } from '@/lib/auth-context'
import { formatIndianDate, formatIndianDateTime } from '@/lib/regional'
import { cn } from '@/utils/cn'
import { segmentClass } from '@/utils/segment'

interface LastRun {
  at: string | null
  trigger: string | null
  status: string | null
  error: string | null
  detail: Record<string, unknown> | null
}

interface AutoMailSettings {
  /** The schedule's name, when this is one of an application's mail schedules. */
  name?: string
  /** The date the report is as on (only for a report that can be). */
  as_on?: AsOnSetting
  /** The days the report covers (only for a report whose days can be chosen: the Sales Register). */
  period?: PeriodSetting
  /** The month the report is of (only for a report of a month: the Ultrafine Cashflow). */
  month?: MonthSetting
  /** Which reports the mail carries (the Debtors Reports). */
  reports?: ReportOption[]
  /** How far back the ERP is read and the Expense PO's organization (only for the reports read that way). */
  erp_source?: ErpSourceSetting
  enabled: boolean
  mode: 'weekly' | 'monthly'
  /** The days / times schedule is on (it can be off for a report sent only every few hours). */
  times_enabled: boolean
  /** A second schedule that runs alongside the days / times: a mail every this many hours (2-23), day and night. */
  every_hours: number | null
  /** The time of day of the first every-few-hours mail. */
  every_start: string | null
  /** Whether "every few hours" is offered for this report. */
  allow_hourly?: boolean
  /** The sender is fixed to the system email and cannot be changed. */
  sender_fixed?: boolean
  days: number[]
  month_days: number[]
  time: string
  times: string[]
  to: string[]
  cc: string[]
  subject_template: string
  intro_template: string
  signature: string
  send_when_unmapped: boolean
  /** Who is alerted when a scheduled run finds a missing mapping; null or absent: this mail has no mappings. */
  mapping_alert?: { to: string[]; cc: string[] } | null
  placeholders: string[]
  default_subject: string
  default_intro: string
  sender_user_id: number | null
  sender_options: { user_id: number; name: string; email: string }[]
  sender_email: string | null
  sender_configured: boolean
  sender_problem: string | null
  system_sender_email: string | null
  no_reply_sender_email: string | null
  no_reply_configured: boolean
  next_run: string | null
  running: boolean
  last: LastRun
}

interface LogMessage {
  subject: string
  sent_at: string | null
  attachments: { name: string; bytes: number | null }[]
}

interface LogEntry {
  id: number
  trigger: string
  requested_by: string | null
  status: string
  started_at: string | null
  finished_at: string | null
  to: string[]
  cc: string[]
  messages: LogMessage[]
  detail: Record<string, unknown>
  error: string | null
}

interface LogPage {
  total: number
  items: LogEntry[]
}

const LOG_PAGE_SIZE = 10

/** What happened to the missing-mapping alert of a scheduled run. */
interface AlertOutcome {
  status: 'sent' | 'already_sent_today' | 'not_set_up' | 'failed'
  to?: string[]
  cc?: string[]
  problem?: string
}

function MappingAlertNote({ people }: { people: { to: string[]; cc: string[] } }) {
  const { user } = useAuth()
  const nobody = people.to.length === 0
  return (
    <p
      className={cn(
        'flex items-start gap-2 rounded-xl border px-3.5 py-2.5 text-sm',
        nobody ? 'border-amber-500/40 bg-amber-500/10' : 'border-stroke/60 bg-surface/50',
      )}
    >
      <BellRing className="mt-0.5 h-4 w-4 shrink-0 text-accent" />
      <span className="min-w-0 break-words text-ink">
        {nobody ? (
          <>If a scheduled run finds a missing mapping, <b>nobody is alerted yet</b>.</>
        ) : (
          <>
            If a scheduled run finds a missing mapping, an alert goes to <b>{people.to.join(', ')}</b>
            {people.cc.length > 0 && <> (Cc {people.cc.join(', ')})</>}. Sending by hand alerts nobody.
          </>
        )}{' '}
        {user?.role === 'admin' ? (
          <Link to="/admin/email" className="font-semibold text-accent underline">Change who is alerted</Link>
        ) : (
          'An administrator sets who is alerted.'
        )}
      </span>
    </p>
  )
}

function AlertOutcomeNote({ alert }: { alert?: AlertOutcome }) {
  if (!alert) return null
  const who = [...(alert.to ?? []), ...(alert.cc ?? [])].join(', ')
  const text = {
    sent: `Missing-mapping alert sent to ${who}.`,
    already_sent_today: `Missing-mapping alert already sent today to ${who}, so not repeated.`,
    not_set_up: 'Values are missing a mapping. No alert: nobody is set up to get it.',
    failed: `Missing-mapping alert could not be sent: ${alert.problem ?? 'unknown problem'}`,
  }[alert.status]
  return (
    <p className={cn('mt-1 break-words text-xs', alert.status === 'failed' ? 'text-red-500' : 'text-ink-faint')}>
      {text}
    </p>
  )
}

const STATUS_STYLE: Record<string, { label: string; className: string }> = {
  sent: { label: 'Sent', className: 'bg-emerald-500/15 text-emerald-600' },
  failed: { label: 'Failed', className: 'bg-red-500/15 text-red-500' },
  held: { label: 'Held back', className: 'bg-amber-500/15 text-amber-600' },
  skipped: { label: 'Skipped', className: 'bg-slate-500/15 text-ink-dim' },
  running: { label: 'Running', className: 'bg-sky-500/15 text-sky-600' },
  interrupted: { label: 'Interrupted', className: 'bg-red-500/15 text-red-500' },
}

/** Date and time to the second, in IST - the log is about exactly when. */
function formatLogTime(value: string | null): string {
  if (!value) return '-'
  return formatIndianDate(value, {
    day: '2-digit', month: 'short', year: 'numeric',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: true,
  })
}

function formatBytes(bytes: number | null): string {
  if (bytes === null) return ''
  return bytes >= 1024 * 1024 ? `${(bytes / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`
}

const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
const PRESETS: { label: string; days: number[] }[] = [
  { label: 'Every day', days: [0, 1, 2, 3, 4, 5, 6] },
  { label: 'Mon – Fri', days: [0, 1, 2, 3, 4] },
  { label: 'Mon – Sat', days: [0, 1, 2, 3, 4, 5] },
]

function chipClass(on: boolean): string {
  return cn(
    'rounded-xl border px-3.5 py-2 text-sm font-semibold transition duration-200',
    on
      ? 'border-transparent bg-accent-soft text-accent-soft-ink'
      : 'border-stroke/70 text-ink-dim hover:bg-surface/70 hover:text-ink',
  )
}

const MONTH_DAYS = Array.from({ length: 31 }, (_, index) => index + 1)
const LAST_DAY = 0    // in month_days: the last day of the month, whatever its length
const MAX_TIMES = 6
const MONTH_PRESETS: { label: string; days: number[] }[] = [
  { label: '1st', days: [1] },
  { label: '1st and 15th', days: [1, 15] },
  { label: 'Last day', days: [LAST_DAY] },
]

function ordinal(day: number): string {
  const tens = day % 100
  if (tens >= 11 && tens <= 13) return `${day}th`
  return `${day}${({ 1: 'st', 2: 'nd', 3: 'rd' } as Record<number, string>)[day % 10] ?? 'th'}`
}

const NO_REPLY_SENDER = -1    // sender_user_id meaning the no-reply address
const EVERY_DAY = [0, 1, 2, 3, 4, 5, 6]

type Repeat = 'daily' | 'weekly' | 'monthly'

const MIN_EVERY_HOURS = 2
const MAX_EVERY_HOURS = 23
const EVERY_HOURS_CHOICES = Array.from({ length: MAX_EVERY_HOURS - MIN_EVERY_HOURS + 1 }, (_, index) => index + MIN_EVERY_HOURS)

/** What the schedule sentences are worked out from (a mail schedule's summary has these too). */
export type ScheduleFields = Pick<
  AutoMailSettings,
  'mode' | 'days' | 'month_days' | 'times' | 'times_enabled' | 'every_hours' | 'every_start'
>

export function repeatOf(settings: Pick<AutoMailSettings, 'mode' | 'days'>): Repeat {
  if (settings.mode === 'monthly') return 'monthly'
  return settings.days.length === EVERY_DAY.length ? 'daily' : 'weekly'
}

function clockTime(value: string): string {
  const [hour, minute] = value.split(':').map(Number)
  if (Number.isNaN(hour) || Number.isNaN(minute)) return value
  return `${hour % 12 === 0 ? 12 : hour % 12}:${String(minute).padStart(2, '0')} ${hour < 12 ? 'AM' : 'PM'}`
}

function listOf(items: string[]): string {
  return items.length <= 1 ? (items[0] ?? '') : `${items.slice(0, -1).join(', ')} and ${items[items.length - 1]}`
}

/** The schedule in a sentence, so what will happen is plain without reading the controls. */
function describeEvery(settings: ScheduleFields): string {
  const start = settings.every_start
  const hours = settings.every_hours
  if (!start) return 'Choose the time of the first mail.'
  if (!hours) return 'Choose how many hours apart the mails go out.'
  const [hour, minute] = start.split(':').map(Number)
  const shown = Math.min(Math.ceil(24 / hours), 6)
  const clock = Array.from({ length: shown }, (_, index) => {
    const total = hour * 60 + minute + index * hours * 60
    const at = total % (24 * 60)
    return clockTime(`${Math.floor(at / 60)}:${String(at % 60).padStart(2, '0')}`)
  })
  return `Every ${hours} hours, day and night, every day: ${clock.join(', ')}${shown < Math.ceil(24 / hours) ? ' and so on' : ''} (IST), starting at ${clockTime(start)}.`
}

export function describeSchedule(settings: ScheduleFields, repeat: Repeat): string {
  const parts: string[] = []
  if (settings.times_enabled || settings.every_hours === null) parts.push(describeTimes(settings, repeat))
  if (settings.every_hours !== null) parts.push(describeEvery(settings))
  return parts.join(' Also: ')
}

function describeTimes(settings: ScheduleFields, repeat: Repeat): string {
  const times = [...settings.times].filter(Boolean).sort().map(clockTime)
  if (times.length === 0) return 'Choose at least one send time.'
  const at = `at ${listOf(times)} IST`
  if (repeat === 'monthly') {
    if (settings.month_days.length === 0) return 'Choose at least one day of the month.'
    const days = settings.month_days.map((day) => (day === LAST_DAY ? 'the last day' : ordinal(day)))
    return `Every month, on ${listOf(days)} of the month, ${at}.`
  }
  if (settings.days.length === 0) return 'Choose at least one day of the week.'
  if (repeat === 'daily' || settings.days.length === EVERY_DAY.length) return `Every day, ${at}.`
  const names = settings.days.map((day) => WEEKDAYS[day])
  return `Every week, on ${listOf(names)}, ${at}.`
}

function splitEmails(value: string): string[] {
  return value.split(/[,;\n]/).map((item) => item.trim()).filter(Boolean)
}

/**
 * Controls for an application's automatic report mail (who may use them is
 * decided by the application's routes):
 * the weekdays and time it goes out, who receives it, the wording, and an
 * send history. The server does the scheduling; this only edits the settings
 * and shows what happened. Mailing a report by hand, with a preview first, is
 * ReportMailPanel.
 */
/** The wording of the "if something is not mapped" choice. */
export interface UnmappedText {
  label: string
  send: string
  hold: string
}

const DEFAULT_UNMAPPED_TEXT: UnmappedText = {
  label: 'If a location or incharge has no mapping',
  send: 'Send anyway (the missing values show as -)',
  hold: 'Hold the mail until they are mapped',
}

export function AutoMailCard({
  baseUrl,
  reportName,
  showUnmapped = true,
  unmappedText = DEFAULT_UNMAPPED_TEXT,
  description,
  onSaved,
}: {
  baseUrl: string
  reportName: string
  /** Replaces the sentence under the title. */
  description?: string
  /** Called after the settings were saved. */
  onSaved?: () => void
  /** The "if a location has no mapping" choice, for a report that uses mappings. */
  showUnmapped?: boolean
  unmappedText?: UnmappedText
}) {
  const [saved, setSaved] = useState<AutoMailSettings | null>(null)
  const [form, setForm] = useState<AutoMailSettings | null>(null)
  const [toText, setToText] = useState('')
  const [ccText, setCcText] = useState('')
  const [loadError, setLoadError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null)
  const [log, setLog] = useState<LogPage | null>(null)
  const [logPage, setLogPage] = useState(0)
  const [logError, setLogError] = useState<string | null>(null)
  // Daily and Weekly are both "weekly" on the server (Daily = all seven days); remembered here so
  // picking every weekday by hand does not flip the screen to Daily under the person's hands
  const [repeatChoice, setRepeatChoice] = useState<Repeat | null>(null)
  // what the schedule's report contains: the date it is as on and (Debtors Reports) which reports
  const [asOnMode, setAsOnMode] = useState<AsOnMode>('today')
  const [asOnDate, setAsOnDate] = useState('')
  const [reportKeys, setReportKeys] = useState<string[]>([])
  const [periodMode, setPeriodMode] = useState<PeriodMode>('auto')
  const [periodFrom, setPeriodFrom] = useState('')
  const [periodTo, setPeriodTo] = useState('')
  const [monthMode, setMonthMode] = useState<MonthMode>('current')
  const [monthValue, setMonthValue] = useState('')
  const [erpFromMode, setErpFromMode] = useState<'auto' | 'date'>('auto')
  const [erpFrom, setErpFrom] = useState('')
  const [organization, setOrganization] = useState('')

  const apply = useCallback((data: AutoMailSettings) => {
    setSaved(data)
    setForm(data)
    setAsOnMode(data.as_on?.mode ?? 'today')
    setAsOnDate(data.as_on?.as_on_date ?? '')
    setPeriodMode(data.period?.mode ?? 'auto')
    setPeriodFrom(data.period?.from ?? '')
    setPeriodTo(data.period?.to ?? '')
    setMonthMode(data.month?.mode ?? 'current')
    setMonthValue(data.month?.value ?? '')
    setErpFromMode(data.erp_source?.from ? 'date' : 'auto')
    setErpFrom(data.erp_source?.from ?? '')
    setOrganization(data.erp_source?.po_organization ?? '')
    setReportKeys((data.reports ?? []).filter((option) => option.selected).map((option) => option.key))
    setRepeatChoice(null)
    setToText(data.to.join(', '))
    setCcText(data.cc.join(', '))
  }, [])

  const load = useCallback(async () => {
    try {
      apply(await get<AutoMailSettings>(`${baseUrl}/auto-mail`))
      setLoadError(null)
    } catch (err) {
      setLoadError(err instanceof ApiError ? err.message : 'Could not load the automatic email settings.')
    }
  }, [apply, baseUrl])

  const loadLog = useCallback(async (page: number) => {
    try {
      setLog(await get<LogPage>(`${baseUrl}/auto-mail/log?limit=${LOG_PAGE_SIZE}&offset=${page * LOG_PAGE_SIZE}`))
      setLogPage(page)
      setLogError(null)
    } catch (err) {
      setLogError(err instanceof ApiError ? err.message : 'Could not load the send history.')
    }
  }, [baseUrl])

  useEffect(() => {
    void load()
    void loadLog(0)
  }, [load, loadLog])

  const current = useMemo(
    () => (form ? { ...form, to: splitEmails(toText), cc: splitEmails(ccText) } : null),
    [form, toText, ccText],
  )
  const dirty = useMemo(() => {
    if (!saved || !current) return false
    const keys = ['enabled', 'mode', 'times_enabled', 'every_hours', 'every_start', 'days', 'month_days', 'times', 'to', 'cc', 'subject_template', 'intro_template', 'signature', 'send_when_unmapped', 'sender_user_id'] as const
    const contentChanged =
      (saved.as_on !== undefined &&
        (asOnMode !== saved.as_on.mode || (asOnMode === 'date' && asOnDate !== (saved.as_on.as_on_date ?? '')))) ||
      (saved.period !== undefined &&
        (periodMode !== saved.period.mode ||
          (periodMode === 'range' && (periodFrom !== (saved.period.from ?? '') || periodTo !== (saved.period.to ?? ''))))) ||
      (saved.month !== undefined &&
        (monthMode !== saved.month.mode || (monthMode === 'month' && monthValue !== (saved.month.value ?? '')))) ||
      (saved.erp_source !== undefined &&
        ((erpFromMode === 'date' ? erpFrom : '') !== (saved.erp_source.from ?? '') ||
          (erpFromMode === 'date') !== Boolean(saved.erp_source.from) ||
          organization !== saved.erp_source.po_organization)) ||
      (saved.reports !== undefined &&
        JSON.stringify(reportKeys) !== JSON.stringify(saved.reports.filter((o) => o.selected).map((o) => o.key)))
    return contentChanged || keys.some((key) => JSON.stringify(saved[key]) !== JSON.stringify(current[key]))
  }, [saved, current, asOnMode, asOnDate, periodMode, periodFrom, periodTo, monthMode, monthValue, erpFromMode,
    erpFrom, organization, reportKeys])
  const contentIncomplete = (asOnMode === 'date' && !asOnDate && saved?.as_on !== undefined) ||
    (saved?.period !== undefined && periodProblem(periodMode, periodFrom, periodTo, saved.period) !== null) ||
    (saved?.month !== undefined && monthProblem(monthMode, monthValue, saved.month) !== null) ||
    (saved?.erp_source !== undefined && erpFromMode === 'date' && !erpFrom) ||
    (saved?.reports !== undefined && reportKeys.length === 0)

  if (loadError) return <ErrorBanner>{loadError}</ErrorBanner>
  if (!form || !saved || !current) return null

  const repeat = repeatChoice ?? repeatOf(current)

  function update(patch: Partial<AutoMailSettings>) {
    setForm((previous) => (previous ? { ...previous, ...patch } : previous))
    setMessage(null)
  }

  function toggleMonthDay(day: number) {
    const days = current!.month_days.includes(day)
      ? current!.month_days.filter((d) => d !== day)
      : [...current!.month_days, day]
    update({ month_days: days.sort((a, b) => a - b) })
  }

  // the earliest time stays in `time`, which older code and the server read as the (first) send time
  function setTimes(times: string[]) {
    const cleaned = times.map((value) => value)
    update({ times: cleaned, time: [...cleaned].filter(Boolean).sort()[0] ?? '' })
  }

  function toggleDay(day: number) {
    const days = current!.days.includes(day) ? current!.days.filter((d) => d !== day) : [...current!.days, day]
    update({ days: days.sort((a, b) => a - b) })
  }

  async function handleSave() {
    if (!current) return
    setSaving(true)
    setMessage(null)
    try {
      const next = await put<AutoMailSettings>(`${baseUrl}/auto-mail`, {
        enabled: current.enabled,
        mode: current.mode,
        times_enabled: current.times_enabled,
        every_hours: current.every_hours,
        every_start: current.every_hours === null ? null : (current.every_start ?? current.times[0] ?? current.time),
        days: current.days,
        month_days: current.month_days,
        time: [...current.times].sort()[0] ?? current.time,
        times: current.times,
        to: current.to,
        cc: current.cc,
        subject_template: current.subject_template,
        intro_template: current.intro_template,
        signature: current.signature,
        send_when_unmapped: current.send_when_unmapped,
        sender_user_id: current.sender_user_id,
        ...(saved?.as_on ? { as_on_mode: asOnMode, as_on_date: asOnMode === 'date' ? asOnDate || null : null } : {}),
        ...(saved?.period
          ? {
              period_mode: periodMode,
              period_from: periodMode === 'range' ? periodFrom || null : null,
              period_to: periodMode === 'range' ? periodTo || null : null,
            }
          : {}),
        ...(saved?.month
          ? { month_mode: monthMode, month_value: monthMode === 'month' ? monthValue || null : null }
          : {}),
        ...(saved?.erp_source
          ? {
              erp_from_mode: erpFromMode,
              erp_from: erpFromMode === 'date' ? erpFrom || null : null,
              po_organization: organization.trim(),
            }
          : {}),
        ...(saved?.reports ? { reports: reportKeys } : {}),
      })
      apply(next)
      setMessage({ ok: true, text: 'Saved.' })
      onSaved?.()
    } catch (err) {
      setMessage({ ok: false, text: err instanceof ApiError ? err.message : 'Could not save the settings.' })
    } finally {
      setSaving(false)
    }
  }

  const last = saved.last

  return (
    <GlassCard padding="lg" className="flex flex-col gap-5">
      <div className="flex flex-wrap items-start gap-4">
        <span className="icon-tile grid h-12 w-12 shrink-0 place-items-center rounded-xl">
          <Mail className="h-5 w-5" />
        </span>
        <div className="min-w-0 flex-1 basis-56">
          <p className="text-sm font-semibold text-accent">Automatic mail</p>
          <h2 className="mt-1.5 font-display text-xl font-semibold tracking-[-0.025em] text-ink">
            {saved.name ? 'Set up this schedule' : 'Automatic email'}
          </h2>
          <p className="mt-1 text-sm leading-6 text-ink-dim">
            {description ??
              `Mails the ${reportName} to the recipients below on the days and time you choose, using the latest data from the ERP. The report is built when the time arrives, so allow a few minutes before it lands.`}
          </p>
        </div>
        {saved.name && <span className="max-w-full sm:ml-auto"><ScheduleTag name={saved.name} /></span>}
      </div>

      {(saved.as_on || saved.period || saved.month || saved.reports) && (
        <div className="flex flex-col gap-4 rounded-2xl border border-stroke/70 bg-surface/40 p-4">
          <h3 className="text-sm font-semibold text-ink">What it sends</h3>
          {saved.reports && (
            <div className="flex flex-col gap-2">
              <span className="text-xs font-medium text-ink-faint">Reports</span>
              <ReportsChoice
                options={saved.reports}
                selected={reportKeys}
                onChange={(keys) => { setReportKeys(keys); setMessage(null) }}
              />
            </div>
          )}
          {saved.as_on && (
            <div className="flex flex-col gap-2">
              <span className="text-xs font-medium text-ink-faint">The date the report is as on</span>
              <AsOnChoice
                mode={asOnMode}
                date={asOnDate}
                setting={saved.as_on}
                onChange={(mode, date) => { setAsOnMode(mode); setAsOnDate(date); setMessage(null) }}
              />
            </div>
          )}
          {saved.period && (
            <div className="flex flex-col gap-2">
              <span className="text-xs font-medium text-ink-faint">The days the report covers</span>
              <PeriodChoice
                mode={periodMode}
                from={periodFrom}
                to={periodTo}
                setting={saved.period}
                onChange={(mode, from, to) => {
                  setPeriodMode(mode)
                  setPeriodFrom(from)
                  setPeriodTo(to)
                  setMessage(null)
                }}
              />
            </div>
          )}
          {saved.month && (
            <div className="flex flex-col gap-2">
              <span className="text-xs font-medium text-ink-faint">
                {saved.month.cutoff ? 'Cut-off month' : 'The month the cashflow is of'}
              </span>
              <MonthChoice
                mode={monthMode}
                value={monthValue}
                setting={saved.month}
                onChange={(mode, value) => { setMonthMode(mode); setMonthValue(value); setMessage(null) }}
              />
            </div>
          )}
          {saved.erp_source && (
            <ErpSourceChoice
              base={baseUrl.replace(/\/schedules\/\d+$/, '')}
              fromMode={erpFromMode}
              from={erpFrom}
              organization={organization}
              setting={saved.erp_source}
              showOrganization={!saved.reports || reportKeys.includes('po')}
              onChange={(mode, from, name) => {
                setErpFromMode(mode)
                setErpFrom(from)
                setOrganization(name)
                setMessage(null)
              }}
            />
          )}
        </div>
      )}

      {!saved.sender_configured && (
        <div className="flex items-start gap-3 rounded-2xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm text-amber-700">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
          <span>
            {saved.sender_problem ?? 'Nothing can be sent yet: the sender is not set up.'}
          </span>
        </div>
      )}

      {saved.sender_fixed ? (
        <div className="flex flex-col gap-1.5 text-sm">
          <span className="font-medium text-ink-dim">Sent from</span>
          <span className="field-control cursor-not-allowed opacity-80" aria-readonly="true">
            System email{saved.sender_email ? ` (${saved.sender_email})` : ' (not set up)'}
          </span>
          <span className="text-xs text-ink-faint">
            This report always goes out from the system email. It cannot be changed here; an administrator
            sets the account under Email administration.
          </span>
        </div>
      ) : (
      <label className="flex flex-col gap-1.5 text-sm">
        <span className="font-medium text-ink-dim">Send the automatic mail from</span>
        <select
          className="field-control"
          value={current.sender_user_id === null ? '' : String(current.sender_user_id)}
          onChange={(event) => update({ sender_user_id: event.target.value === '' ? null : Number(event.target.value) })}
        >
          <option value="">
            System email{saved.system_sender_email ? ` (${saved.system_sender_email})` : ' (not set up)'}
          </option>
          <option value={NO_REPLY_SENDER}>
            No-reply email ({saved.no_reply_sender_email ?? 'no-reply@rdc.in'}){saved.no_reply_configured ? '' : ' - not set up'}
          </option>
          {current.sender_options.map((option) => (
            <option key={option.user_id} value={option.user_id}>
              {option.name} ({option.email})
            </option>
          ))}
          {current.sender_user_id !== null
            && current.sender_user_id !== NO_REPLY_SENDER
            && !current.sender_options.some((option) => option.user_id === current.sender_user_id) && (
              <option value={current.sender_user_id}>Chosen person (no longer available)</option>
            )}
        </select>
        <span className="text-xs text-ink-faint">
          The mail goes out through this Gmail account. The system email and the no-reply email are set up under
          Email administration; the people listed have set up their own email under Settings.
        </span>
      </label>
      )}

      <label className="flex items-center gap-3 text-sm font-medium text-ink">
        <input
          type="checkbox"
          className="h-4 w-4 accent-accent"
          checked={current.enabled}
          onChange={(event) => update({ enabled: event.target.checked })}
        />
        Send this email automatically
      </label>

      {saved.allow_hourly && (
        <label className="flex items-center gap-3 text-sm font-medium text-ink">
          <input
            type="checkbox"
            className="h-4 w-4 accent-accent"
            checked={current.times_enabled}
            onChange={(event) => update({ times_enabled: event.target.checked })}
          />
          Send at set times (daily, weekly or monthly)
        </label>
      )}

      {current.times_enabled && (
        <>
      <div className="flex flex-col gap-2">
        <span className="text-sm font-medium text-ink-dim">Repeat</span>
        <div className="segmented-control max-w-full self-start">
          {([
            ['daily', 'Daily: every day'],
            ['weekly', 'Weekly: on days of the week'],
            ['monthly', 'Monthly: on days of the month'],
          ] as const).map(([choice, label]) => (
            <button
              key={choice}
              type="button"
              aria-pressed={repeat === choice}
              onClick={() => {
                setRepeatChoice(choice)
                if (choice === 'monthly') update({ mode: 'monthly' })
                else if (choice === 'daily') update({ mode: 'weekly', days: EVERY_DAY })
                else update({ mode: 'weekly' })
              }}
              className={segmentClass(repeat === choice)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {repeat === 'daily' ? null : repeat === 'weekly' ? (
        <div className="flex flex-col gap-2">
          <span className="text-sm font-medium text-ink-dim">Send on</span>
          <div className="flex flex-wrap gap-2">
            {WEEKDAYS.map((name, day) => {
              const on = current.days.includes(day)
              return (
                <button
                  key={name}
                  type="button"
                  aria-pressed={on}
                  onClick={() => toggleDay(day)}
                  className={chipClass(on)}
                >
                  {name}
                </button>
              )
            })}
          </div>
          <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
            {PRESETS.map((preset) => (
              <button
                key={preset.label}
                type="button"
                className="font-medium text-accent hover:underline"
                onClick={() => update({ days: preset.days })}
              >
                {preset.label}
              </button>
            ))}
          </div>
        </div>
      ) : (
        <div className="flex flex-col gap-2">
          <span className="text-sm font-medium text-ink-dim">Send on these days of the month</span>
          <div className="flex flex-wrap gap-2">
            {MONTH_DAYS.map((day) => {
              const on = current.month_days.includes(day)
              return (
                <button
                  key={day}
                  type="button"
                  aria-pressed={on}
                  aria-label={ordinal(day)}
                  onClick={() => toggleMonthDay(day)}
                  className={cn(chipClass(on), 'min-w-11 px-0 text-center')}
                >
                  {day}
                </button>
              )
            })}
            <button
              type="button"
              aria-pressed={current.month_days.includes(LAST_DAY)}
              onClick={() => toggleMonthDay(LAST_DAY)}
              className={chipClass(current.month_days.includes(LAST_DAY))}
            >
              Last day
            </button>
          </div>
          <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
            {MONTH_PRESETS.map((preset) => (
              <button
                key={preset.label}
                type="button"
                className="font-medium text-accent hover:underline"
                onClick={() => update({ month_days: preset.days })}
              >
                {preset.label}
              </button>
            ))}
          </div>
          <p className="text-xs text-ink-faint">
            A day a month does not have (the 31st in a 30-day month) is skipped; choose Last day to always
            send on the month’s final day.
          </p>
        </div>
      )}

      <div className="flex flex-col gap-2">
        <span className="text-sm font-medium text-ink-dim">
          Send at (IST){current.times.length > 1 ? `: ${current.times.length} times a day` : ''}
        </span>
        <div className="flex flex-wrap items-center gap-2">
          {current.times.map((value, index) => (
            <span key={index} className="inline-flex items-center gap-1.5">
              <input
                type="time"
                className="field-control w-36"
                aria-label={`Send time ${index + 1}`}
                value={value}
                onChange={(event) => setTimes(current.times.map((t, i) => (i === index ? event.target.value : t)))}
              />
              {current.times.length > 1 && (
                <button
                  type="button"
                  className="rounded-lg px-2 py-1 text-xs font-medium text-ink-dim hover:bg-surface/70 hover:text-red-500"
                  aria-label={`Remove send time ${index + 1}`}
                  onClick={() => setTimes(current.times.filter((_, i) => i !== index))}
                >
                  Remove
                </button>
              )}
            </span>
          ))}
          {current.times.length < MAX_TIMES && (
            <button
              type="button"
              className="rounded-xl border border-dashed border-stroke/70 px-3 py-2 text-sm font-medium text-accent hover:bg-surface/70"
              onClick={() => setTimes([...current.times, '14:00'])}
            >
              + Add another time
            </button>
          )}
        </div>
      </div>

        </>
      )}

      {saved.allow_hourly && (
        <div className="flex flex-col gap-3">
          <label className="flex items-center gap-3 text-sm font-medium text-ink">
            <input
              type="checkbox"
              className="h-4 w-4 accent-accent"
              checked={current.every_hours !== null}
              onChange={(event) => update(event.target.checked
                ? { every_hours: current.every_hours ?? 4, every_start: current.every_start ?? current.times[0] ?? current.time }
                : { every_hours: null, every_start: null })}
            />
            Also send every few hours
          </label>
          {current.every_hours !== null && (
            <div className="flex flex-wrap items-end gap-4">
              <label className="flex flex-col gap-1.5 text-sm">
                <span className="font-medium text-ink-dim">Send every</span>
                <select
                  className="field-control w-36"
                  value={current.every_hours}
                  onChange={(event) => update({ every_hours: Number(event.target.value) })}
                >
                  {EVERY_HOURS_CHOICES.map((hours) => (
                    <option key={hours} value={hours}>{hours} hours</option>
                  ))}
                </select>
              </label>
              <label className="flex flex-col gap-1.5 text-sm">
                <span className="font-medium text-ink-dim">First mail at (IST)</span>
                <input
                  type="time"
                  className="field-control w-36"
                  value={current.every_start ?? ''}
                  onChange={(event) => update({ every_start: event.target.value })}
                />
              </label>
            </div>
          )}
          <p className="text-xs text-ink-faint">
            Goes out every day, day and night, counting on from the first mail. It runs on its own, alongside
            the set times above when those are on.
          </p>
        </div>
      )}

      <p className="rounded-xl border border-stroke/60 bg-surface/50 px-3.5 py-2.5 text-sm text-ink">
        <span className="font-semibold">{current.enabled ? 'Schedule: ' : 'Schedule (automatic mail is off): '}</span>
        {describeSchedule(current, repeat)}
      </p>

      {showUnmapped && (
        <label className="flex flex-col gap-1.5 text-sm sm:max-w-md">
          <span className="font-medium text-ink-dim">{unmappedText.label}</span>
          <select
            className="field-control"
            value={current.send_when_unmapped ? 'send' : 'hold'}
            onChange={(event) => update({ send_when_unmapped: event.target.value === 'send' })}
          >
            <option value="send">{unmappedText.send}</option>
            <option value="hold">{unmappedText.hold}</option>
          </select>
        </label>
      )}

      {current.mapping_alert && <MappingAlertNote people={current.mapping_alert} />}

      <div className="grid gap-4 sm:grid-cols-2">
        <label className="flex flex-col gap-1.5 text-sm">
          <span className="font-medium text-ink-dim">To (comma-separated)</span>
          <input
            type="text"
            inputMode="email"
            className="field-control"
            value={toText}
            placeholder="name@rdc.in, other@rdc.in"
            onChange={(event) => { setToText(event.target.value); setMessage(null) }}
          />
        </label>
        <label className="flex flex-col gap-1.5 text-sm">
          <span className="font-medium text-ink-dim">Cc (comma-separated)</span>
          <input
            type="text"
            inputMode="email"
            className="field-control"
            value={ccText}
            placeholder="name@rdc.in"
            onChange={(event) => { setCcText(event.target.value); setMessage(null) }}
          />
        </label>
      </div>

      <label className="flex flex-col gap-1.5 text-sm">
        <span className="font-medium text-ink-dim">Subject</span>
        <input
          type="text"
          className="field-control"
          value={current.subject_template}
          onChange={(event) => update({ subject_template: event.target.value })}
        />
      </label>
      <label className="flex flex-col gap-1.5 text-sm">
        <span className="font-medium text-ink-dim">Mail text</span>
        <textarea
          rows={5}
          className="field-control"
          value={current.intro_template}
          onChange={(event) => update({ intro_template: event.target.value })}
        />
        <span className="text-xs text-ink-faint">
          The tables and the attachment follow this text. You can use{' '}
          {current.placeholders.map((name) => `{${name}}`).join(', ')} in the subject and the text.
        </span>
      </label>
      <label className="flex flex-col gap-1.5 text-sm">
        <span className="font-medium text-ink-dim">Signature (optional)</span>
        <textarea
          rows={3}
          className="field-control"
          value={current.signature}
          onChange={(event) => update({ signature: event.target.value })}
        />
      </label>

      <div className="flex flex-col gap-1 text-sm text-ink-dim">
        <p>
          {saved.enabled && saved.next_run
            ? `Next automatic mail: ${formatIndianDateTime(saved.next_run)} IST.`
            : 'Automatic mail is switched off.'}
        </p>
        {last.status && last.at && (
          <p className={cn(last.status === 'sent' ? 'text-emerald-600' : 'text-amber-600')}>
            Last run ({last.trigger === 'manual' ? 'sent by hand' : 'scheduled'}), {formatIndianDateTime(last.at)}:{' '}
            {last.status === 'sent' ? 'mail sent.' : last.status === 'held' ? 'held back.' : 'failed.'}
            {last.error ? ` ${last.error}` : ''}
          </p>
        )}
      </div>

      {message && (
        message.ok
          ? <p className="flex items-center gap-1.5 text-sm text-emerald-600"><CheckCircle2 className="h-4 w-4" />{message.text}</p>
          : <ErrorBanner className="whitespace-pre-wrap">{message.text}</ErrorBanner>
      )}

      <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center sm:justify-end">
        <Button loading={saving} disabled={!dirty || contentIncomplete} onClick={() => void handleSave()}>
          {saved.name ? 'Save this schedule' : 'Save'}
        </Button>
      </div>

      <div className="flex flex-col gap-3 border-t border-stroke/60 pt-5">
        <div className="flex items-center justify-between gap-3">
          <h3 className="font-display text-lg font-semibold text-ink">Send history</h3>
          <Button variant="secondary" onClick={() => void loadLog(logPage)}>Refresh</Button>
        </div>
        <p className="text-xs text-ink-faint">
          Every run, newest first: when it started and finished (IST), whether it was scheduled or sent
          by hand, who it went to, and each message actually sent.
        </p>
        {logError && <ErrorBanner>{logError}</ErrorBanner>}
        {log && log.items.length === 0 && <p className="text-sm text-ink-dim">Nothing has been sent yet.</p>}
        <div className="flex flex-col gap-3">
          {log?.items.map((entry) => {
            const style = STATUS_STYLE[entry.status] ?? { label: entry.status, className: 'bg-slate-500/15 text-ink-dim' }
            const note = typeof entry.detail?.attachment === 'string' ? entry.detail.attachment : null
            return (
              <div key={entry.id} className="rounded-xl border border-stroke/70 bg-surface/55 px-4 py-3 text-sm">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <span className={cn('rounded-full px-2.5 py-0.5 text-xs font-semibold', style.className)}>{style.label}</span>
                  <span className="font-medium text-ink">{formatLogTime(entry.started_at)}</span>
                  <span className="text-ink-dim">
                    {entry.trigger === 'manual' ? `Sent by hand${entry.requested_by ? ` by ${entry.requested_by}` : ''}` : 'Scheduled'}
                  </span>
                  {entry.finished_at && entry.status !== 'running' && (
                    <span className="text-xs text-ink-faint">finished {formatLogTime(entry.finished_at)}</span>
                  )}
                </div>
                {entry.messages.length > 0 && (
                  <ul className="mt-2 flex flex-col gap-1 text-ink-dim">
                    {entry.messages.map((message, index) => (
                      <li key={index}>
                        <span className="text-ink">{message.subject}</span>
                        {' - sent '}{formatLogTime(message.sent_at)}
                        {message.attachments.length > 0 && (
                          <span className="text-xs text-ink-faint">
                            {' '}({message.attachments.map((a) => `${a.name}${a.bytes !== null ? `, ${formatBytes(a.bytes)}` : ''}`).join('; ')})
                          </span>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
                {(entry.to.length > 0 || entry.cc.length > 0) && (
                  <p className="mt-1 text-xs text-ink-faint">
                    To: {entry.to.join(', ') || '-'}{entry.cc.length > 0 ? ` | Cc: ${entry.cc.join(', ')}` : ''}
                  </p>
                )}
                {note && <p className="mt-1 text-xs text-ink-faint">Attachment: {note}</p>}
                {entry.error && <p className="mt-1 whitespace-pre-wrap text-xs text-red-500">{entry.error}</p>}
                <AlertOutcomeNote alert={entry.detail?.alert as AlertOutcome | undefined} />
              </div>
            )
          })}
        </div>
        {log && log.total > LOG_PAGE_SIZE && (
          <div className="flex items-center justify-between text-sm text-ink-dim">
            <Button variant="secondary" disabled={logPage === 0} onClick={() => void loadLog(logPage - 1)}>Newer</Button>
            <span>
              Page {logPage + 1} of {Math.ceil(log.total / LOG_PAGE_SIZE)} ({log.total} runs)
            </span>
            <Button
              variant="secondary"
              disabled={(logPage + 1) * LOG_PAGE_SIZE >= log.total}
              onClick={() => void loadLog(logPage + 1)}
            >
              Older
            </Button>
          </div>
        )}
      </div>
    </GlassCard>
  )
}
