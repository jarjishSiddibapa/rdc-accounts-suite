import { useEffect, useState } from 'react'
import { DatabaseBackup, Download, FlaskConical, HardDriveDownload, Mail, PlayCircle, TreePine } from 'lucide-react'
import { AppShell } from '@/components/AppShell'
import { GlassCard } from '@/components/GlassCard'
import { Button } from '@/components/Button'
import { LoadingNotice } from '@/components/LoadingNotice'
import { ApiError, apiUrl, get, put, post } from '@/lib/api'
import { formatIndianDate, formatIndianDateTime, formatIndianNumber } from '@/lib/regional'
import { useChristmas } from '@/lib/christmas'
import { setDevMode, useDevMode } from '@/lib/devMode'

interface BackupSettings {
  enabled: boolean
  backup_time: string
  max_backups: number
  scratch_cleanup_minutes: number
  mail_recipients: string[]
}

interface BackupFile {
  filename: string
  size_bytes: number
  created_at: string
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  const kb = bytes / 1024
  if (kb < 1024) return `${formatIndianNumber(Math.round(kb))} KB`
  const mb = kb / 1024
  if (mb < 1024) return `${(Math.round(mb * 10) / 10).toLocaleString('en-IN')} MB`
  const gb = mb / 1024
  return `${(Math.round(gb * 100) / 100).toLocaleString('en-IN')} GB`
}

/** The dev mode tickbox: saved the moment it is ticked or unticked. */
function DevModeCard() {
  const status = useDevMode(true)
  // The tick shows at once; if saving fails it goes back and says why.
  const [pending, setPending] = useState<boolean | null>(null)
  const [error, setError] = useState<string | null>(null)

  async function toggle(on: boolean) {
    setPending(on)
    setError(null)
    try {
      await setDevMode(on)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not change dev mode.')
    } finally {
      setPending(null)
    }
  }

  return (
    <GlassCard padding="lg" data-testid="dev-mode-card">
      <div className="flex items-start gap-3">
        <span className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-amber-500/10 text-amber-600">
          <FlaskConical className="h-4 w-4" />
        </span>
        <div className="min-w-0 flex-1">
          <h3 className="font-display text-lg font-semibold text-ink">Dev mode</h3>
          <p className="mt-1 text-sm text-ink-dim">
            For a test or development server that runs on a copy of the real database. While it is on, this server
            sends no automatic alerts or scheduled mails: no IOCL balance alerts or daily balance mail, no invoice
            booking tracker mail, no scheduled report mails, and the daily backup is not mailed. The automatic IOCL
            and DMS portal checks stop too. A mail you send yourself still goes.
          </p>
          {!status ? (
            <LoadingNotice className="mt-4 justify-start py-1" />
          ) : (
            <>
              <label className="mt-4 flex items-center gap-3 text-sm">
                <input
                  type="checkbox"
                  checked={pending ?? status.on}
                  disabled={pending !== null}
                  onChange={(e) => void toggle(e.target.checked)}
                  className="h-4 w-4 accent-accent"
                />
                <span className="font-medium text-ink">Dev mode: stop all automatic alerts on this server</span>
              </label>
              <p className="mt-2 text-xs text-ink-faint">
                Saved at once, for this server only: it is not kept in the database, so restoring a backup does not
                change it and it never travels to another server.
                {status.changed_by && status.changed_at && (
                  <> Last changed by {status.changed_by} on {formatIndianDateTime(status.changed_at)}.</>
                )}
              </p>
            </>
          )}
          {error && <p className="mt-2 text-sm text-red-500">{error}</p>}
        </div>
      </div>
    </GlassCard>
  )
}

function ChristmasCard() {
  const { enabled, loaded, saving, toggle, error } = useChristmas()
  return (
    <GlassCard className="flex items-center gap-3 sm:gap-4">
      <span className="icon-tile hidden h-11 w-11 rounded-2xl sm:grid" aria-hidden="true">
        <TreePine className="h-5 w-5" />
      </span>
      <div className="min-w-0 flex-1">
        <p className="text-sm font-semibold text-accent">Appearance</p>
        <h2 id="christmas-label" className="mt-1 font-display text-xl font-semibold tracking-tight">Christmas theme</h2>
        <p id="christmas-hint" role="status" className="mt-1 text-sm text-ink-dim">
          Applies to everyone, including the sign-in page. Your choice stays in effect until an administrator changes it.
        </p>
        {error && <p role="alert" className="mt-1 text-sm text-red-600">{error}</p>}
      </div>
      <button disabled={!loaded || saving} type="button" role="switch" aria-checked={enabled} aria-labelledby="christmas-label"
        aria-describedby="christmas-hint" onClick={toggle}
        className="flex min-h-11 shrink-0 items-center gap-2 rounded-xl text-sm font-semibold">
        <span aria-hidden="true">{saving ? 'Saving…' : !loaded ? (error ? 'Unavailable' : 'Checking…') : enabled ? 'On' : 'Off'}</span>
        <span className="christmas-switch" aria-hidden="true" />
      </button>
    </GlassCard>
  )
}

export default function SystemMaintenance() {
  const [settings, setSettings] = useState<BackupSettings | null>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [runningNow, setRunningNow] = useState(false)
  const [testingMail, setTestingMail] = useState(false)
  // The addresses as typed; turned into a list when saved.
  const [recipientsText, setRecipientsText] = useState('')
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null)
  const [backups, setBackups] = useState<BackupFile[]>([])

  async function loadAll() {
    setLoading(true)
    try {
      const [s, b] = await Promise.all([
        get<BackupSettings>('/admin/backup-settings'),
        get<BackupFile[]>('/admin/backups'),
      ])
      setSettings(s)
      setRecipientsText(s.mail_recipients.join(', '))
      setBackups(b)
    } catch (err) {
      setMessage({ ok: false, text: err instanceof ApiError ? err.message : 'Failed to load backup settings.' })
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void loadAll()
  }, [])

  // Saves the schedule and the mail list together; returns whether it worked.
  async function saveSettings(): Promise<boolean> {
    if (!settings) return false
    try {
      const updated = await put<BackupSettings>('/admin/backup-settings', {
        ...settings,
        mail_recipients: recipientsText.split(/[\s,;]+/).filter(Boolean),
      })
      setSettings(updated)
      setRecipientsText(updated.mail_recipients.join(', '))
      return true
    } catch (err) {
      setMessage({ ok: false, text: err instanceof ApiError ? err.message : 'Failed to save settings.' })
      return false
    }
  }

  async function handleSave() {
    setSaving(true)
    setMessage(null)
    try {
      if (await saveSettings()) setMessage({ ok: true, text: 'Settings saved.' })
    } finally {
      setSaving(false)
    }
  }

  async function handleTestMail() {
    setTestingMail(true)
    setMessage(null)
    try {
      if (!(await saveSettings())) return
      const res = await post<{ ok: boolean; message: string }>('/admin/backup-settings/test-mail')
      setMessage({ ok: res.ok, text: res.message })
    } catch (err) {
      setMessage({ ok: false, text: err instanceof ApiError ? err.message : 'Could not send the test email.' })
    } finally {
      setTestingMail(false)
    }
  }

  async function handleRunNow() {
    setRunningNow(true)
    setMessage(null)
    try {
      const res = await post<{ ok: boolean; message: string; mailed: boolean; mail_message: string }>(
        '/admin/backup-settings/run-now',
      )
      const base = res.ok ? 'Backup completed.' : res.message
      setMessage({ ok: res.ok && (res.mailed || !res.mail_message), text: res.mail_message ? `${base} ${res.mail_message}` : base })
      await loadAll()
    } catch (err) {
      setMessage({ ok: false, text: err instanceof ApiError ? err.message : 'Backup failed.' })
    } finally {
      setRunningNow(false)
    }
  }

  function handleDownload(filename: string) {
    const a = document.createElement('a')
    a.href = apiUrl(`/admin/backups/${encodeURIComponent(filename)}/download`)
    a.download = filename
    document.body.appendChild(a)
    a.click()
    a.remove()
  }

  return (
    <AppShell title="System maintenance">
      <div className="flex flex-col gap-6">
        <GlassCard padding="lg" className="overflow-hidden">
          <div className="flex flex-col justify-between gap-5 md:flex-row md:items-center">
            <div className="max-w-2xl">
              <p className="text-sm font-semibold text-accent">Operations</p>
              <h2 className="mt-1.5 font-display text-2xl font-semibold tracking-[-0.035em] text-ink">
                Database backups &amp; scratch cleanup
              </h2>
              <p className="mt-2 text-sm leading-6 text-ink-dim">
                Every backup is a complete mysqldump with table structure, data, routines, triggers, and
                events in one .sql file. Restoring anywhere is a single import with no other setup needed.
              </p>
            </div>
            <div className="grid grid-cols-2 gap-2 sm:min-w-72">
              <div className="subpanel flex items-center gap-3 p-3">
                <span className="grid h-9 w-9 place-items-center rounded-xl bg-accent/10 text-accent">
                  <DatabaseBackup className="h-4 w-4" />
                </span>
                <span className="text-xs font-semibold text-ink">
                  {formatIndianNumber(backups.length)} backup{backups.length === 1 ? '' : 's'} stored
                </span>
              </div>
              <div className="subpanel flex items-center gap-3 p-3">
                <span className="grid h-9 w-9 place-items-center rounded-xl bg-emerald-500/10 text-emerald-600">
                  <HardDriveDownload className="h-4 w-4" />
                </span>
                <span className="text-xs font-semibold text-ink">Scratch auto-cleanup</span>
              </div>
            </div>
          </div>
        </GlassCard>

        <ChristmasCard />

        <DevModeCard />

        <GlassCard padding="lg">
          <h3 className="font-display text-lg font-semibold text-ink">Backup schedule</h3>
          <p className="mt-1 text-sm text-ink-dim">
            Runs once a day at the time below (IST). Older backups beyond the limit are deleted
            automatically after each run.
          </p>

          {loading || !settings ? (
            <LoadingNotice className="mt-4 justify-start py-1" />
          ) : (
            <div className="mt-5 flex flex-col gap-4">
              <label className="flex items-center gap-3 text-sm">
                <input
                  type="checkbox"
                  checked={settings.enabled}
                  onChange={(e) => setSettings({ ...settings, enabled: e.target.checked })}
                  className="h-4 w-4 accent-accent"
                />
                <span className="font-medium text-ink-dim">Automatic daily backups enabled</span>
              </label>

              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <label className="flex flex-col gap-1.5 text-sm">
                  <span className="font-medium text-ink-dim">Backup time (24h, IST)</span>
                  <input
                    type="time"
                    value={settings.backup_time}
                    onChange={(e) => setSettings({ ...settings, backup_time: e.target.value })}
                    className="field-control"
                  />
                </label>
                <label className="flex flex-col gap-1.5 text-sm">
                  <span className="font-medium text-ink-dim">Backups to keep</span>
                  <input
                    type="number"
                    min={1}
                    max={365}
                    value={settings.max_backups}
                    onChange={(e) => setSettings({ ...settings, max_backups: Number(e.target.value) })}
                    className="field-control"
                  />
                  <span className="text-xs text-ink-faint">The oldest backups beyond this count are deleted after each run.</span>
                </label>
              </div>

              <label className="flex flex-col gap-1.5 text-sm">
                <span className="flex items-center gap-2 font-medium text-ink-dim">
                  <Mail className="h-4 w-4" /> Email each new backup to
                </span>
                <input
                  type="text"
                  inputMode="email"
                  value={recipientsText}
                  onChange={(e) => setRecipientsText(e.target.value)}
                  placeholder="name@rdc.in, other@rdc.in"
                  className="field-control"
                  aria-label="Email addresses to send each new backup to"
                />
                <span className="text-xs text-ink-faint">
                  Up to 10 addresses, separated by commas. Each backup is mailed, zipped, from the system email as
                  soon as it is created, whether it ran on schedule or from the button below. If it is too big to
                  attach, the mail says so instead. A failed backup is mailed as a notice. Leave empty to send
                  nothing. A backup holds all of the suite&apos;s data, so use only addresses that should see it.
                </span>
              </label>

              {message && (
                <p className={message.ok ? 'text-sm text-emerald-600' : 'text-sm text-red-500'}>
                  {message.text}
                </p>
              )}

              <div className="flex flex-col-reverse gap-3 sm:flex-row sm:justify-end">
                <Button
                  variant="secondary"
                  icon={<Mail className="h-4 w-4" />}
                  loading={testingMail}
                  disabled={!recipientsText.trim()}
                  onClick={() => void handleTestMail()}
                >
                  Send test email
                </Button>
                <Button
                  variant="secondary"
                  icon={<PlayCircle className="h-4 w-4" />}
                  loading={runningNow}
                  onClick={() => void handleRunNow()}
                >
                  Run backup now
                </Button>
                <Button loading={saving} onClick={() => void handleSave()}>
                  Save schedule
                </Button>
              </div>
            </div>
          )}
        </GlassCard>

        <GlassCard padding="lg">
          <h3 className="font-display text-lg font-semibold text-ink">Scratch file cleanup</h3>
          <p className="mt-1 text-sm text-ink-dim">
            Every tool saves uploaded files and generated reports to a scratch folder while a job runs.
            Anything older than this, across every tool, is deleted automatically as a safety net.
            even if a job errored or its output was never downloaded.
          </p>
          {!loading && settings && (
            <div className="mt-5 flex flex-col gap-4">
              <label className="flex max-w-xs flex-col gap-1.5 text-sm">
                <span className="font-medium text-ink-dim">Delete scratch files older than (minutes)</span>
                <input
                  type="number"
                  min={5}
                  max={43_200}
                  value={settings.scratch_cleanup_minutes}
                  onChange={(e) => setSettings({ ...settings, scratch_cleanup_minutes: Number(e.target.value) })}
                  className="field-control"
                />
                <span className="text-xs text-ink-faint">
                  5 minutes to 43,200 minutes (30 days). For example, use 30 minutes to match the app’s own auto-logout
                  time. Checked every 5 minutes.
                </span>
              </label>
              <div className="flex justify-end">
                <Button loading={saving} onClick={() => void handleSave()}>
                  Save
                </Button>
              </div>
            </div>
          )}
        </GlassCard>

        <GlassCard padding="lg">
          <h3 className="font-display text-lg font-semibold text-ink">Stored backups</h3>
          {backups.length === 0 ? (
            <p className="mt-4 text-sm text-ink-faint">No backups yet. Run one now, or wait for the schedule.</p>
          ) : (
            <div className="mt-4 flex flex-col gap-2">
              {backups.map((b) => (
                <div
                  key={b.filename}
                  className="subpanel flex flex-col gap-2 px-3.5 py-3 text-sm sm:flex-row sm:items-center sm:justify-between"
                >
                  <div className="min-w-0">
                    <p className="truncate font-medium text-ink">{b.filename}</p>
                    <p className="mt-0.5 text-xs text-ink-faint">
                      {formatIndianDate(b.created_at)} | {formatBytes(b.size_bytes)}
                    </p>
                  </div>
                  <Button
                    variant="secondary"
                    icon={<Download className="h-4 w-4" />}
                    onClick={() => handleDownload(b.filename)}
                    className="sm:w-auto"
                  >
                    Download
                  </Button>
                </div>
              ))}
            </div>
          )}
        </GlassCard>
      </div>
    </AppShell>
  )
}
