import { useCallback, useEffect, useState } from 'react'
import { ClipboardCheck, RefreshCw } from 'lucide-react'
import { AppShell } from '@/components/AppShell'
import { Button } from '@/components/Button'
import { ErrorBanner } from '@/components/ErrorBanner'
import { GlassCard } from '@/components/GlassCard'
import { LoadingNotice } from '@/components/LoadingNotice'
import { MailNowCard } from '@/components/MailNowCard'
import { trackerReceipt } from '@/lib/receipts'
import { ProgressPanel, type JobState } from '@/components/ProgressPanel'
import { get, post } from '@/lib/api'
import { useAuth } from '@/lib/auth-context'
import { PUBLIC_ISSUE_MESSAGE } from '@/lib/error-visibility'
import { formatIndianDateTime, formatIndianNumber } from '@/lib/regional'
import { cn } from '@/utils/cn'
import { segmentClass } from '@/utils/segment'
import { HistoryPanel } from './invoice-tracker/HistoryPanel'
import { LatestTable, type LatestTracker } from './invoice-tracker/LatestTable'
import { QueuesPanel } from './invoice-tracker/QueuesPanel'
import { SettingsPanel } from './invoice-tracker/SettingsPanel'
import { BASE, Badge, Flash, errorText, formatIsoDmy, type CheckResult, type FlashMessage, type Status } from './invoice-tracker/shared'

const TITLE = 'Ultrafine Invoice Booking Tracker'
const ACCOUNT_IN_USE_MESSAGE = 'The DMS account is already logged in. Please update the tracker after the current DMS user signs out.'

type Tab = 'tracker' | 'mail' | 'history' | 'settings' | 'queues'

const TABS: { key: Tab; label: string; adminOnly?: boolean }[] = [
  { key: 'tracker', label: 'Tracker' },
  { key: 'mail', label: 'Send mail' },
  { key: 'history', label: 'History' },
  { key: 'settings', label: 'Settings', adminOnly: true },
  { key: 'queues', label: 'Work queues', adminOnly: true },
]

export default function InvoiceBookingTracker() {
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const [tab, setTab] = useState<Tab>('tracker')
  const [status, setStatus] = useState<Status | null>(null)
  const [latest, setLatest] = useState<LatestTracker | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [jobId, setJobId] = useState<string | null>(null)
  const [starting, setStarting] = useState(false)
  const [message, setMessage] = useState<FlashMessage>(null)
  const [unsaved, setUnsaved] = useState(false)
  const [settingsVersion, setSettingsVersion] = useState(0)
  const [historyVersion, setHistoryVersion] = useState(0)

  const refresh = useCallback(async () => {
    try {
      const [nextStatus, nextLatest] = await Promise.all([get<Status>(`${BASE}/status`), get<LatestTracker>(`${BASE}/latest`)])
      setStatus(nextStatus); setLatest(nextLatest); setLoadError(null)
    } catch (error) { setLoadError(errorText(error, isAdmin)) }
  }, [isAdmin])

  useEffect(() => { void refresh() }, [refresh])

  async function checkNow() {
    setStarting(true); setMessage(null)
    try { setJobId((await post<{ job_id: string }>(`${BASE}/check-now`)).job_id) }
    catch (error) { setMessage({ ok: false, text: errorText(error, isAdmin) }) }
    finally { setStarting(false) }
  }

  function finished(next: FlashMessage) {
    setJobId(null); setMessage(next); setHistoryVersion((value) => value + 1); void refresh()
  }

  if (!status) {
    return (
      <AppShell title={TITLE}>
        {loadError
          ? <div className="flex flex-col items-start gap-4"><ErrorBanner>{loadError}</ErrorBanner><Button variant="secondary" onClick={() => { setLoadError(null); void refresh() }}>Try again</Button></div>
          : <LoadingNotice className="glass rounded-2xl" />}
      </AppShell>
    )
  }

  const daily = status.enabled && status.scheduled_email_enabled
  const tiles = [
    { label: 'Pending invoices', value: status.last_total_pending == null ? '—' : formatIndianNumber(status.last_total_pending), note: null },
    { label: 'Last check', value: status.last_checked_at ? formatIndianDateTime(status.last_checked_at) : 'Not checked yet', note: status.last_check_status ? <Badge status={status.last_check_status} /> : null },
    { label: 'Daily mail', value: daily ? `${status.scheduled_email_time} IST` : 'Off', note: <span className="text-xs text-ink-faint">{status.last_scheduled_sent_date ? `Last sent ${formatIsoDmy(status.last_scheduled_sent_date)}` : 'Not sent yet'}</span> },
  ]

  return (
    <AppShell title={TITLE}>
      <div className="flex flex-col gap-6">
        <GlassCard padding="md" className="flex flex-col gap-4 sm:flex-row sm:items-center">
          <div className="flex flex-1 items-center gap-4">
            <span className="icon-tile grid h-12 w-12 shrink-0 place-items-center rounded-xl"><ClipboardCheck className="h-5 w-5" /></span>
            <p className="text-sm leading-6 text-ink-dim">Invoices still waiting to be booked, across every DMS work queue.</p>
          </div>
          <Button icon={<RefreshCw className="h-4 w-4" />} loading={starting || Boolean(jobId)} onClick={() => void checkNow()}>Check tracker now</Button>
        </GlassCard>

        {jobId && (
          <ProgressPanel<CheckResult>
            jobId={jobId}
            cancelOnTabClose={false}
            receipt={trackerReceipt}
            poller={(id) => get<JobState<CheckResult>>(`${BASE}/jobs/${id}`)}
            onCancel={() => post(`${BASE}/jobs/${jobId}/cancel`)}
            onStatusChange={(job) => { if (job.status === 'cancelled') finished({ ok: true, text: 'Check cancelled.' }) }}
            onDone={(result) => finished({ ok: true, text: result?.skipped ? result.message ?? 'A tracker check is already running. Please wait a few minutes for it to finish, then try again.' : `Checked ${formatIndianNumber(result?.total_pages_scanned ?? 0)} pages and found ${formatIndianNumber(result?.total_pending ?? 0)} pending invoices.` })}
            onError={(error) => finished({ ok: false, text: isAdmin || error === ACCOUNT_IN_USE_MESSAGE ? error : PUBLIC_ISSUE_MESSAGE })}
          />
        )}
        <Flash message={message} />
        {loadError && <ErrorBanner>{loadError}</ErrorBanner>}
        {status.last_error && !(message && !message.ok) && !jobId && (
          <ErrorBanner className="whitespace-pre-wrap break-words">Last check failed: {status.last_error}</ErrorBanner>
        )}
        {isAdmin && !daily && tab !== 'settings' && (
          <div className="flex flex-col gap-3 rounded-2xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm text-amber-700 sm:flex-row sm:items-center sm:justify-between">
            <span><strong>The daily mail is off.</strong> Turn it on under Settings and save.</span>
            <Button variant="secondary" onClick={() => setTab('settings')}>Open settings</Button>
          </div>
        )}

        <div className="segmented-control" role="tablist" aria-label="Tracker sections">
          {TABS.filter((item) => isAdmin || !item.adminOnly).map((item) => (
            <button key={item.key} type="button" role="tab" aria-selected={tab === item.key} onClick={() => setTab(item.key)} className={segmentClass(tab === item.key)}>
              {item.label}
              {item.key === 'settings' && unsaved && <><span aria-hidden="true" className="ml-2 inline-block h-2 w-2 rounded-full bg-amber-500" /><span className="sr-only"> (unsaved changes)</span></>}
            </button>
          ))}
        </div>

        {tab === 'tracker' && (
          <>
            <div className="grid gap-3 sm:grid-cols-3">
              {tiles.map((tile) => (
                <div key={tile.label} className="subpanel flex flex-col items-start gap-1 p-4">
                  <p className="text-xs font-medium text-ink-faint">{tile.label}</p>
                  <p className="break-words font-display text-lg font-semibold text-ink">{tile.value}</p>
                  {tile.note}
                </div>
              ))}
            </div>
            <LatestTable latest={latest} />
          </>
        )}
        {/* Mail and settings stay mounted so typed text survives a change of tab. */}
        <div className={cn(tab !== 'mail' && 'hidden')}>
          <MailNowCard
            baseUrl={BASE}
            title="Send the tracker mail now"
            description="Send the latest tracker to anyone, any time. The people the daily mail goes to are filled in; change them to send it to someone else."
            refreshKey={`${status.last_checked_at}|${settingsVersion}`}
            onSent={() => setHistoryVersion((value) => value + 1)}
          />
        </div>
        {tab === 'history' && <HistoryPanel isAdmin={isAdmin} refreshKey={historyVersion} />}
        {isAdmin && (
          <SettingsPanel
            hidden={tab !== 'settings'}
            checkedAt={status.last_checked_at}
            userEmail={user?.email ?? ''}
            onSaved={(next) => { setStatus(next); setSettingsVersion((value) => value + 1) }}
            onDirtyChange={setUnsaved}
          />
        )}
        {isAdmin && tab === 'queues' && <QueuesPanel />}
      </div>
    </AppShell>
  )
}
