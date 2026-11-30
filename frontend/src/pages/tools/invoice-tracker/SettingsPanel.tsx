import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { ChevronDown, KeyRound, Mail, Save, Send, Upload } from 'lucide-react'
import { Button } from '@/components/Button'
import { ErrorBanner } from '@/components/ErrorBanner'
import { GlassCard } from '@/components/GlassCard'
import { LoadingNotice } from '@/components/LoadingNotice'
import { PasswordInput } from '@/components/PasswordInput'
import { get, post, postForm, put } from '@/lib/api'
import { cn } from '@/utils/cn'
import { BASE, Field, Flash, errorText, type FlashMessage, type Settings } from './shared'

const EDITABLE = [
  'enabled', 'login_url', 'username', 'login_timeout_seconds', 'sender_email',
  'scheduled_email_enabled', 'scheduled_email_time', 'subject_template', 'body_template', 'signature',
] as const

const recipientText = (values: string[]) => values.join('\n')
const recipients = (value: string) => Array.from(new Set(value.split(/[\n,;]+/).map((item) => item.trim()).filter(Boolean)))
const failure = (error: unknown): FlashMessage => ({ ok: false, text: errorText(error, true) })

function Heading({ icon, title, text }: { icon: ReactNode; title: string; text: string }) {
  return <div className="flex items-center gap-3">{icon}<div><h2 className="font-display text-xl font-semibold text-ink">{title}</h2><p className="text-sm text-ink-dim">{text}</p></div></div>
}

function Summary({ children }: { children: ReactNode }) {
  return <summary className="flex min-h-11 cursor-pointer list-none items-center gap-2 text-sm font-semibold text-accent [&::-webkit-details-marker]:hidden"><ChevronDown className="h-4 w-4 -rotate-90 transition-transform group-open:rotate-0" />{children}</summary>
}

/**
 * The administrator's settings, with one Save button that stays in view. The panel stays mounted while another
 * tab is shown, so typed changes are not lost.
 */
export function SettingsPanel({
  hidden,
  checkedAt,
  userEmail,
  onSaved,
  onDirtyChange,
}: {
  hidden: boolean
  checkedAt: string | null
  userEmail: string
  onSaved: (next: Settings) => void
  onDirtyChange: (dirty: boolean) => void
}) {
  const [saved, setSaved] = useState<Settings | null>(null)
  const [draft, setDraft] = useState<Settings | null>(null)
  const [password, setPassword] = useState('')
  const [senderPassword, setSenderPassword] = useState('')
  const [mailTo, setMailTo] = useState('')
  const [mailCc, setMailCc] = useState('')
  const [busy, setBusy] = useState<'save' | 'test' | 'session' | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [saveMessage, setSaveMessage] = useState<FlashMessage>(null)
  const [testMessage, setTestMessage] = useState<FlashMessage>(null)
  const [signInMessage, setSignInMessage] = useState<FlashMessage>(null)
  const [senderMessage, setSenderMessage] = useState<FlashMessage>(null)
  // Saved passwords filled in by the eye icon: they are not changes, and the DMS one is not sent back
  // (that would needlessly reset the saved browser session).
  const revealed = useRef({ password: '', sender: '' })

  const apply = useCallback((next: Settings) => {
    revealed.current = { password: '', sender: '' }
    setSaved(next); setDraft(next); setPassword(''); setSenderPassword('')
    setMailTo(recipientText(next.mail_to)); setMailCc(recipientText(next.mail_cc))
  }, [])

  const load = useCallback(async () => {
    try { apply(await get<Settings>(`${BASE}/settings`)); setLoadError(null) }
    catch (error) { setLoadError(errorText(error, true)) }
  }, [apply])

  useEffect(() => { void load() }, [load])

  // A finished check clears the imported browser session. Only that is refreshed, so typed changes survive.
  useEffect(() => {
    if (!checkedAt) return
    void get<Settings>(`${BASE}/settings`).then((next) => {
      const merge = (current: Settings | null) => current && { ...current, session_configured: next.session_configured }
      setSaved(merge); setDraft(merge)
    }).catch(() => undefined)
  }, [checkedAt])

  const dirty = Boolean(saved && draft) && (
    EDITABLE.some((key) => draft![key] !== saved![key])
    || mailTo !== recipientText(saved!.mail_to)
    || mailCc !== recipientText(saved!.mail_cc)
    || (password !== '' && password !== revealed.current.password)
    || (senderPassword !== '' && senderPassword !== revealed.current.sender)
  )

  useEffect(() => { onDirtyChange(dirty) }, [dirty, onDirtyChange])

  if (!saved || !draft) {
    return (
      <div className={cn('flex-col gap-4', hidden ? 'hidden' : 'flex')}>
        {loadError
          ? <><ErrorBanner>{loadError}</ErrorBanner><Button variant="secondary" onClick={() => void load()}>Try again</Button></>
          : <LoadingNotice className="glass rounded-2xl" />}
      </div>
    )
  }

  const change = (values: Partial<Settings>) => { setDraft({ ...draft, ...values }); setSaveMessage(null) }

  async function reveal(name: 'password' | 'sender_app_password') {
    const portal = name === 'password'
    if (!(portal ? saved!.password_configured : saved!.sender_app_password_configured)) return
    if (portal ? password : senderPassword) return
    const report = portal ? setSignInMessage : setSenderMessage
    try {
      const data = await get<{ value: string }>(`${BASE}/settings/secret/${name}`)
      if (portal) { revealed.current.password = data.value; setPassword(data.value) }
      else { revealed.current.sender = data.value; setSenderPassword(data.value) }
      report(null)
    } catch (error) { report(failure(error)) }
  }

  async function save() {
    setBusy('save'); setSaveMessage(null)
    try {
      const next = await put<Settings>(`${BASE}/settings`, {
        ...draft,
        password: password && password !== revealed.current.password ? password : null,
        sender_email: draft!.sender_email.trim() || null,
        sender_app_password: senderPassword || null,
        mail_to: recipients(mailTo),
        mail_cc: recipients(mailCc),
      })
      apply(next); onSaved(next); setSaveMessage({ ok: true, text: 'Settings saved.' })
    } catch (error) { setSaveMessage(failure(error)) }
    finally { setBusy(null) }
  }

  async function uploadSession(file: File) {
    setBusy('session'); setSignInMessage(null)
    try {
      const form = new FormData()
      form.append('file', file)
      const next = await postForm<Settings>(`${BASE}/session`, form)
      if (next.version === saved!.version + 1) {
        // Only the import changed on the server: keep whatever is still being typed.
        const merge = (current: Settings | null) => current && { ...current, version: next.version, session_configured: next.session_configured }
        setSaved(merge); setDraft(merge)
      } else apply(next)
      setSignInMessage({ ok: true, text: 'Browser session imported.' })
    } catch (error) { setSignInMessage(failure(error)) }
    finally { setBusy(null) }
  }

  async function testMail() {
    setBusy('test'); setTestMessage(null)
    try {
      await post(`${BASE}/test-mail`, { subject_template: draft!.subject_template, body_template: draft!.body_template })
      setTestMessage({ ok: true, text: `Test tracker mail sent to ${userEmail}.` })
    } catch (error) { setTestMessage(failure(error)) }
    finally { setBusy(null) }
  }

  return (
    <div className={cn('flex-col gap-6', hidden ? 'hidden' : 'flex')}>
      <fieldset disabled={busy === 'save'} className="m-0 flex min-w-0 flex-col gap-6 border-0 p-0">
        <GlassCard padding="lg" className="flex flex-col gap-5">
          <Heading icon={<KeyRound className="h-5 w-5 shrink-0 text-accent" />} title="DMS sign-in" text="One shared DMS login, stored encrypted." />
          <div className="grid gap-4 lg:grid-cols-2">
            <Field label="DMS user name"><input className="field-control" autoComplete="off" value={draft.username} onChange={(event) => change({ username: event.target.value })} /></Field>
            <Field label="DMS password" hint={saved.password_configured ? 'Saved. Leave blank to keep it, or use the eye to view it.' : 'Needed before checks can run.'}><PasswordInput autoComplete="new-password" value={password} onChange={(event) => { setPassword(event.target.value); setSaveMessage(null) }} onReveal={() => reveal('password')} placeholder={saved.password_configured ? '••••••••' : 'Enter DMS password'} /></Field>
          </div>
          <details className="group">
            <Summary>More sign-in options</Summary>
            <div className="mt-3 grid gap-4 lg:grid-cols-2">
              <Field label="DMS login page"><input className="field-control" value={draft.login_url} onChange={(event) => change({ login_url: event.target.value })} /></Field>
              <Field label="Sign-in time limit (seconds)" hint="15 to 300"><input type="number" min={15} max={300} className="field-control" value={draft.login_timeout_seconds} onChange={(event) => change({ login_timeout_seconds: Number(event.target.value) })} /></Field>
            </div>
            <div className="subpanel mt-4 flex flex-col justify-between gap-3 p-4 sm:flex-row sm:items-center">
              <div><p className="text-sm font-semibold text-ink">Saved browser session: {saved.session_configured ? 'Available' : 'Not imported'}</p><p className="mt-1 text-xs text-ink-faint">Optional. Import a Playwright storage-state JSON if the DMS asks for a session challenge.</p></div>
              <label className="inline-flex min-h-11 cursor-pointer items-center justify-center gap-2 rounded-xl border border-border bg-surface px-4 text-sm font-semibold text-ink focus-within:outline-2 focus-within:outline-accent"><Upload className="h-4 w-4" />{busy === 'session' ? 'Importing…' : 'Import session'}<input type="file" accept=".json,application/json" className="sr-only" disabled={Boolean(busy)} onChange={(event) => { const file = event.target.files?.[0]; if (file) void uploadSession(file); event.currentTarget.value = '' }} /></label>
            </div>
          </details>
          <Flash message={signInMessage} />
        </GlassCard>

        <GlassCard padding="lg" className="flex flex-col gap-5">
          <Heading icon={<Mail className="h-5 w-5 shrink-0 text-accent" />} title="Daily mail" text="Once a day the tracker checks the DMS and, if every queue was read, mails the table." />
          <label className="flex min-h-11 items-center gap-3 text-sm font-medium text-ink"><input type="checkbox" className="h-4 w-4 shrink-0 accent-accent" checked={draft.enabled && draft.scheduled_email_enabled} onChange={(event) => change({ enabled: event.target.checked, scheduled_email_enabled: event.target.checked })} />Check the DMS and mail the tracker every day</label>
          <div className="grid gap-4 lg:grid-cols-2">
            <Field label="Send time (IST)"><input type="time" className="field-control" value={draft.scheduled_email_time} onChange={(event) => change({ scheduled_email_time: event.target.value })} /></Field>
            <div className="hidden lg:block" />
            <Field label="Sender email"><input type="email" autoComplete="off" className="field-control" value={draft.sender_email} onChange={(event) => change({ sender_email: event.target.value })} /></Field>
            <Field label="Sender app password" hint={saved.sender_app_password_configured ? 'Saved. Leave blank to keep it, or use the eye to view it.' : 'Needed to send mail.'}><PasswordInput autoComplete="new-password" value={senderPassword} onChange={(event) => { setSenderPassword(event.target.value); setSaveMessage(null) }} onReveal={() => reveal('sender_app_password')} placeholder={saved.sender_app_password_configured ? '••••••••' : 'Enter app password'} /></Field>
            <Field label="To" hint="One address per line, or separated by commas."><textarea className="field-control min-h-28" value={mailTo} onChange={(event) => { setMailTo(event.target.value); setSaveMessage(null) }} /></Field>
            <Field label="Cc"><textarea className="field-control min-h-28" value={mailCc} onChange={(event) => { setMailCc(event.target.value); setSaveMessage(null) }} /></Field>
          </div>
          <Flash message={senderMessage} />
          <details className="group">
            <Summary>Mail wording and test mail</Summary>
            <div className="mt-3 flex flex-col gap-4">
              <Field label="Subject" hint="Placeholders: {date}, {total_pending}, {location_count}"><input className="field-control" value={draft.subject_template} onChange={(event) => change({ subject_template: event.target.value })} /></Field>
              <Field label="Body" hint="Placeholders: {date}, {total_pending}, {location_count}, {tracker_table}"><textarea className="field-control min-h-52 font-mono text-sm" value={draft.body_template} onChange={(event) => change({ body_template: event.target.value })} /></Field>
              <Field label="Signature" hint="Added below the table. Leave blank for none."><textarea className="field-control min-h-24" value={draft.signature} onChange={(event) => change({ signature: event.target.value })} /></Field>
              <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                <p className="text-xs leading-5 text-ink-faint">The test goes only to you. Save first if you changed the sender or signature.</p>
                <Button type="button" variant="secondary" icon={<Send className="h-4 w-4" />} loading={busy === 'test'} disabled={Boolean(busy)} onClick={() => void testMail()}>Send test mail to me</Button>
              </div>
              <Flash message={testMessage} />
            </div>
          </details>
        </GlassCard>
      </fieldset>

      <div className="sticky bottom-3 z-20 flex flex-col gap-3 rounded-2xl border border-border bg-surface p-3 shadow-modal">
        {saveMessage && !saveMessage.ok && <Flash message={saveMessage} />}
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <p role="status" className={cn('px-1 text-sm font-medium', dirty ? 'text-amber-600' : saveMessage?.ok ? 'text-emerald-600' : 'text-ink-faint')}>
            {dirty ? 'You have unsaved changes.' : saveMessage?.ok ? saveMessage.text : 'No unsaved changes.'}
          </p>
          <Button type="button" icon={<Save className="h-4 w-4" />} loading={busy === 'save'} disabled={Boolean(busy)} onClick={() => void save()}>Save settings</Button>
        </div>
      </div>
    </div>
  )
}
