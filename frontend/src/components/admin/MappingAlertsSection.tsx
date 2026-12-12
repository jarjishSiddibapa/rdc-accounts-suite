import { useEffect, useState } from 'react'
import { BellRing } from 'lucide-react'
import { GlassCard } from '@/components/GlassCard'
import { Button } from '@/components/Button'
import { ErrorBanner } from '@/components/ErrorBanner'
import { ApiError, get, put } from '@/lib/api'

interface People {
  to: string[]
  cc: string[]
}

interface AlertSettings {
  default: People
  applications: { key: string; label: string; own: People | null; schedules_on: number }[]
  sender: { configured: boolean; email: string | null; problem: string | null }
}

/** What is typed: the two boxes as text. */
interface Boxes {
  to: string
  cc: string
}

const boxes = (people: People | null): Boxes => ({ to: people?.to.join(', ') ?? '', cc: people?.cc.join(', ') ?? '' })
const people = (typed: Boxes): People => ({
  to: typed.to.split(/[,;\n]/).map((item) => item.trim()).filter(Boolean),
  cc: typed.cc.split(/[,;\n]/).map((item) => item.trim()).filter(Boolean),
})

function PeopleBoxes({ value, disabled, onChange }: { value: Boxes; disabled: boolean; onChange: (next: Boxes) => void }) {
  return (
    <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
      {(['to', 'cc'] as const).map((field) => (
        <label key={field} className="flex min-w-0 flex-col gap-1.5 text-sm">
          <span className="font-medium text-ink-dim">{field === 'to' ? 'To' : 'Cc'} (comma-separated)</span>
          <input
            type="text"
            inputMode="email"
            className="field-control disabled:opacity-50"
            value={value[field]}
            disabled={disabled}
            placeholder="name@rdc.in, other@rdc.in"
            onChange={(event) => onChange({ ...value, [field]: event.target.value })}
          />
        </label>
      ))}
    </div>
  )
}

/**
 * Who is mailed when a scheduled mail finds values with no mapping: one list for the whole suite, and an application
 * can have its own instead. A mail built or sent by hand never alerts anyone - the page shows what to map.
 */
export function MappingAlertsSection() {
  const [settings, setSettings] = useState<AlertSettings | null>(null)
  const [everyone, setEveryone] = useState<Boxes>({ to: '', cc: '' })
  // an application that has its own people is in here
  const [own, setOwn] = useState<Record<string, Boxes>>({})
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState<string | null>(null)

  function fill(data: AlertSettings) {
    setSettings(data)
    setEveryone(boxes(data.default))
    setOwn(Object.fromEntries(data.applications.filter((a) => a.own).map((a) => [a.key, boxes(a.own)])))
  }

  useEffect(() => {
    get<AlertSettings>('/admin/mapping-alerts')
      .then(fill)
      .catch((err) => setError(err instanceof ApiError ? err.message : 'Could not load the alert settings.'))
  }, [])

  const edited = () => { setSaved(false); setError(null) }

  async function handleSave() {
    if (!settings) return
    setSaving(true)
    edited()
    try {
      fill(await put<AlertSettings>('/admin/mapping-alerts', {
        default: people(everyone),
        applications: Object.fromEntries(
          settings.applications.map((a) => [a.key, own[a.key] ? people(own[a.key]) : null]),
        ),
      }))
      setSaved(true)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not save.')
    } finally {
      setSaving(false)
    }
  }

  const disabled = !settings || saving
  const nobody = settings !== null && settings.default.to.length === 0 && settings.applications.every((a) => !a.own)

  return (
    <GlassCard padding="lg" className="flex flex-col gap-4">
      <div>
        <p className="text-sm font-semibold text-accent">Scheduled mails</p>
        <h2 className="mt-1.5 flex items-center gap-2 font-display text-xl font-semibold tracking-[-0.025em] text-ink">
          <BellRing className="h-5 w-5 text-accent" /> Missing-mapping alerts
        </h2>
        <p className="mt-1 max-w-3xl text-sm leading-6 text-ink-dim">
          When a <b>scheduled</b> mail finds values with no mapping, these people are mailed at once: which application,
          which schedule, whether the report went out, and everything that is missing, so it can be added the same day.
          Sending by hand alerts nobody &mdash; the page shows what to map. The same missing values are mailed only once
          a day per application; anything new is mailed again.
        </p>
      </div>

      {settings && !settings.sender.configured && (
        <p className="rounded-xl border border-amber-500/40 bg-amber-500/10 px-3.5 py-2.5 text-sm text-ink">
          {settings.sender.problem} No alert can be sent until then.
        </p>
      )}
      {nobody && (
        <p className="rounded-xl border border-amber-500/40 bg-amber-500/10 px-3.5 py-2.5 text-sm text-ink">
          Nobody is set up yet, so no alert is sent.
        </p>
      )}

      <div className="subpanel flex flex-col gap-3 p-4">
        <p className="text-sm font-semibold text-ink">For every application</p>
        <PeopleBoxes value={everyone} disabled={disabled} onChange={(next) => { setEveryone(next); edited() }} />
      </div>

      {settings?.applications.map((application) => (
        <div key={application.key} className="subpanel flex flex-col gap-3 p-4">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <p className="text-sm font-semibold text-ink">{application.label}</p>
            <p className="text-xs text-ink-faint">
              {application.schedules_on === 0
                ? 'No schedule is switched on, so no alert comes from here yet'
                : `${application.schedules_on} schedule${application.schedules_on === 1 ? '' : 's'} switched on`}
            </p>
          </div>
          <label className="flex items-center gap-2 text-sm text-ink">
            <input
              type="checkbox"
              checked={Boolean(own[application.key])}
              disabled={disabled}
              onChange={(event) => {
                setOwn((current) => {
                  const next = { ...current }
                  if (event.target.checked) next[application.key] = boxes(null)
                  else delete next[application.key]
                  return next
                })
                edited()
              }}
            />
            Different people for this application
          </label>
          {own[application.key] && (
            <PeopleBoxes
              value={own[application.key]}
              disabled={disabled}
              onChange={(next) => { setOwn((current) => ({ ...current, [application.key]: next })); edited() }}
            />
          )}
        </div>
      ))}

      {error && <ErrorBanner>{error}</ErrorBanner>}
      {saved && <p role="status" className="text-sm font-semibold text-emerald-600">Saved.</p>}
      <div className="flex justify-end">
        <Button loading={saving} disabled={!settings} onClick={() => void handleSave()}>
          Save alert recipients
        </Button>
      </div>
    </GlassCard>
  )
}
