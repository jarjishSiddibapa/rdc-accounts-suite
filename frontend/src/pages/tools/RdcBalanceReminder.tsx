import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  AlertTriangle, ChevronDown, ChevronRight, ClipboardPaste, Eye, FileArchive, FileSpreadsheet,
  FileText, FlaskConical, FolderOpen, Save, Search, Send, Users, X,
} from 'lucide-react'
import { AppShell } from '@/components/AppShell'
import { GlassCard } from '@/components/GlassCard'
import { Button } from '@/components/Button'
import { ErrorBanner } from '@/components/ErrorBanner'
import { ProgressPanel } from '@/components/ProgressPanel'
import { Pagination } from '@/components/Pagination'
import { SendHistoryCard } from '@/components/SendHistoryCard'
import { DatePicker } from '@/components/TemporalPicker'
import { SearchBox } from '@/components/SearchBox'
import { StatementPage } from '@/components/StatementPage'
import { Modal } from '@/components/Modal'
import { usePagination } from '@/hooks/usePagination'
import { useDebouncedValue } from '@/hooks/useDebouncedValue'
import { ApiError, apiUrl, del, get, post } from '@/lib/api'
import { formatIndianDate, formatIndianNumber, getIndianDateInputValue } from '@/lib/regional'
import { segmentClass } from '@/utils/segment'
import { cn } from '@/utils/cn'
import { HoldToConfirmButton } from '@/components/HoldToConfirmButton'
import { PostageStamp } from '@/components/PostageStamp'

const BASE = '/tools/rdc-balance-reminder'
const FIXED_CC_KEY = 'rdc-balance-reminder.fixed-cc'
const TEST_TO_KEY = 'rdc-balance-reminder.test-to'
const TEST_CC_KEY = 'rdc-balance-reminder.test-cc'
const MAX_TEST_MAILS = 10   // the server's limit too

type Include = 'ageing' | 'ledger' | 'letter'
type Includes = Record<Include, boolean>
const INCLUDES: { key: Include; label: string; hint: string }[] = [
  { key: 'ageing', label: 'Include Ageing', hint: 'Ageing table and overdue amount in the mail, and the statement PDF.' },
  { key: 'ledger', label: 'Include Customer GL', hint: 'Customer ledger (Excel) from 1 April of the financial year to the as-on date.' },
  { key: 'letter', label: 'Include Balance Confirmation Letter', hint: 'Letter (PDF) for the customer to sign and return, one page per customer.' },
]

const stored = (key: string) => {
  try { return window.localStorage.getItem(key) ?? '' } catch { return '' }
}

interface CustomerHit {
  code: string
  name: string
  group: string
  group_key: string
  email: string
  salesperson: string
  active: boolean
  open_amount: number | null
}

interface GroupHit {
  key: string
  name: string
  members: number
  with_dues: number | null
  open_amount: number | null
}

interface SearchResult {
  groups: GroupHit[]
  customers: CustomerHit[]
  balances_ready: boolean
}

interface Pick {
  kind: 'customer' | 'group'
  code: string
  key: string
  label: string
  cc: string
}

interface SavedList {
  id: number
  name: string
  entries: Pick[]
  fixed_cc: string
}

interface Group {
  id: number
  name: string
  group: string
  subject: string
  customers: number
  codes: string[]
  os: number
  unapplied: number
  net_os: number
  overdue: number
  /** The ledger's closing balance, debit positive; null when the run did not read the ledgers. */
  balance: number | null
  invoices: number
  receipts: number
  oldest_overdue_days: number
  to: string[]
  cc: string[]
  warnings: string[]
  owes: boolean
  selected: boolean
}

interface Preview {
  status: 'preview'
  as_on: string
  attach: 'both' | 'group'
  options: Includes
  from_email: string
  groups: Group[]
  no_dues: { code: string; name: string; group: string }[]
  problems: string[]
  fixed_cc_rejected: string[]
  totals: { mails: number; customers: number; os: number; unapplied: number; net_os: number; overdue: number }
}

interface ReportRow {
  id: number
  name: string
  code: string
  to: string[]
  cc: string[]
  status: 'sent' | 'failed' | 'skipped'
  detail: string
}

interface SendResult {
  status: 'sent'
  test: boolean
  report: ReportRow[]
  sent: number
  failed: number
  skipped: number
}

interface FileResult {
  status: 'file'
}

interface Edit {
  to: string
  cc: string
}

const money = (value: number) => formatIndianNumber(value, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const shortMoney = (value: number) => formatIndianNumber(value, { maximumFractionDigits: 0 })
const splitEmails = (text: string) => text.split(/[,;\s]+/).filter(Boolean)
const looksLikeEmail = (text: string) => /^[^@\s,;<>"]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$/.test(text) && !text.includes('..')
const badEmails = (text: string) => splitEmails(text).filter((address) => !looksLikeEmail(address))
const pickId = (pick: Pick) => (pick.kind === 'group' ? `g:${pick.key}` : `c:${pick.code}`)
const message = (err: unknown, fallback: string) => (err instanceof ApiError ? err.message : fallback)

const poll = <T,>(jobId: string) =>
  get<{ status: 'queued' | 'running' | 'done' | 'error' | 'cancelled'; progress?: number; phase?: string; result?: T; error?: string }>(
    `${BASE}/jobs/${jobId}`,
  )

function download(path: string) {
  const link = document.createElement('a')
  link.href = apiUrl(`${BASE}${path}`)
  link.download = ''
  document.body.appendChild(link)
  link.click()
  link.remove()
}

export default function RdcBalanceReminder() {
  const today = useMemo(() => getIndianDateInputValue(), [])
  const [emailReady, setEmailReady] = useState<boolean | null>(null)
  const [fromEmail, setFromEmail] = useState('')

  // ── picking ──
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<SearchResult | null>(null)
  const [searching, setSearching] = useState(false)
  const [searchError, setSearchError] = useState<string | null>(null)
  const [searchAgain, setSearchAgain] = useState(0)
  const [open, setOpen] = useState(false)
  const [picks, setPicks] = useState<Pick[]>([])
  const debounced = useDebouncedValue(query.trim(), 220)
  const searchArea = useRef<HTMLDivElement>(null)

  // ── options ──
  const [asOn, setAsOn] = useState(today)
  const [fixedCc, setFixedCc] = useState(() => stored(FIXED_CC_KEY))
  const [split, setSplit] = useState<'group' | 'customer'>('group')
  const [attach, setAttach] = useState<'both' | 'group'>('both')
  // ageing is off unless asked for; the ledger and the confirmation letter go by default
  const [include, setInclude] = useState<Includes>({ ageing: false, ledger: true, letter: true })
  const nothingIncluded = !include.ageing && !include.ledger && !include.letter

  // ── preview ──
  const [previewJob, setPreviewJob] = useState<string | null>(null)
  const [preview, setPreview] = useState<(Preview & { jobId: string; request: string }) | null>(null)
  const [building, setBuilding] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [ticked, setTicked] = useState<Set<number>>(new Set())
  const [edits, setEdits] = useState<Record<number, Edit>>({})
  const [expanded, setExpanded] = useState<number | null>(null)
  const [filter, setFilter] = useState('')
  const [mail, setMail] = useState<{ subject: string; html: string; group: Group } | null>(null)

  // ── files and sending ──
  const [fileJob, setFileJob] = useState<{ id: string; label: string } | null>(null)
  const [sendJob, setSendJob] = useState<string | null>(null)
  const [sending, setSending] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [sendResult, setSendResult] = useState<SendResult | null>(null)
  const [sentPreview, setSentPreview] = useState<string | null>(null)
  const [historyKey, setHistoryKey] = useState(0)

  // ── test mode: always off when the page opens, so it is only ever on because someone just switched it on ──
  const [testMode, setTestMode] = useState(false)
  const [testTo, setTestTo] = useState(() => stored(TEST_TO_KEY))
  const [testCc, setTestCc] = useState(() => stored(TEST_CC_KEY))

  // ── saved lists and pasted codes ──
  const [lists, setLists] = useState<SavedList[]>([])
  const [listName, setListName] = useState('')
  const [dialog, setDialog] = useState<'paste' | 'save' | 'lists' | null>(null)
  const [dialogError, setDialogError] = useState<string | null>(null)
  const [codesText, setCodesText] = useState('')
  const [notice, setNotice] = useState<string | null>(null)

  const loadLists = useCallback(async () => {
    try { setLists(await get<SavedList[]>(`${BASE}/lists`)) } catch { /* the page works without saved lists */ }
  }, [])

  useEffect(() => {
    void get<{ email_configured: boolean; from_email: string }>(`${BASE}/defaults`)
      .then((data) => { setEmailReady(data.email_configured); setFromEmail(data.from_email) })
      .catch((err) => setError(message(err, 'Could not load the page.')))
    // reads the ERP customer list now, so the first search answers at once
    void get(`${BASE}/search?q=`).catch((err) => setSearchError(message(err, 'Could not reach the ERP.')))
    void loadLists()
  }, [loadLists])

  useEffect(() => {
    try {
      window.localStorage.setItem(FIXED_CC_KEY, fixedCc)
      window.localStorage.setItem(TEST_TO_KEY, testTo)
      window.localStorage.setItem(TEST_CC_KEY, testCc)
    } catch { /* private mode */ }
  }, [fixedCc, testTo, testCc])

  useEffect(() => {
    if (debounced.length < 2) { setResults(null); setSearching(false); return }
    let stale = false
    let again: number | undefined
    setSearching(true)
    void get<SearchResult>(`${BASE}/search?q=${encodeURIComponent(debounced)}`)
      .then((data) => {
        if (stale) return
        setResults(data)
        setSearchError(null)
        // open balances are read a few seconds after the first search; ask again to show them
        if (!data.balances_ready && searchAgain < 4) again = window.setTimeout(() => setSearchAgain((n) => n + 1), 4000)
      })
      .catch((err) => { if (!stale) setSearchError(message(err, 'Search failed.')) })
      .finally(() => { if (!stale) setSearching(false) })
    return () => { stale = true; if (again) window.clearTimeout(again) }
  }, [debounced, searchAgain])

  useEffect(() => {
    const close = (event: MouseEvent) => {
      if (!searchArea.current?.contains(event.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', close)
    return () => document.removeEventListener('mousedown', close)
  }, [])

  const picked = useMemo(() => new Set(picks.map(pickId)), [picks])

  function addPicks(added: Pick[]) {
    setPicks((current) => {
      const have = new Set(current.map(pickId))
      return [...current, ...added.filter((pick) => !have.has(pickId(pick)) && have.add(pickId(pick)))]
    })
  }

  const customerPick = (c: CustomerHit): Pick => ({ kind: 'customer', code: c.code, key: '', label: c.name, cc: '' })
  const groupPick = (g: GroupHit): Pick => ({ kind: 'group', code: '', key: g.key, label: g.name, cc: '' })

  // what a preview is built from; a preview made from something else is out of date and cannot be sent
  const request = useMemo(() => ({
    selection: picks, as_on: asOn, fixed_cc: fixedCc.trim(), split, attach,
    include_ageing: include.ageing, include_ledger: include.ledger, include_letter: include.letter,
  }), [picks, asOn, fixedCc, split, attach, include])
  const requestKey = JSON.stringify(request)
  const stale = preview !== null && preview.request !== requestKey
  const fixedCcBad = badEmails(fixedCc)
  const busy = building || sending

  async function build() {
    setError(null)
    setNotice(null)
    setSendResult(null)
    setBuilding(true)
    setPreview(null)
    setFileJob(null)
    try {
      const data = await post<{ job_id: string }>(`${BASE}/preview`, request)
      setPreviewJob(data.job_id)
    } catch (err) {
      setError(message(err, 'Could not start the preview.'))
      setBuilding(false)
    }
  }

  function previewDone(result: Preview | undefined) {
    const jobId = previewJob
    setBuilding(false)
    setPreviewJob(null)
    if (!result || !jobId) return
    if (!result.options) {
      // a server started before the switches existed ignores them: never let it send something else than shown
      setError('The server is still running the old version. Restart the suite (start_all.bat), then build the preview again.')
      return
    }
    setPreview({ ...result, jobId, request: requestKey })
    setTicked(new Set(result.groups.filter((g) => g.selected).map((g) => g.id)))
    setEdits({})
    // the first one is opened, so its statement can be seen without any click
    setExpanded(result.groups[0]?.id ?? null)
    setFilter('')
    setEmailReady(Boolean(result.from_email))
    setFromEmail(result.from_email)
  }

  const editOf = (group: Group): Edit => edits[group.id] ?? { to: group.to.join(', '), cc: group.cc.join(', ') }
  const editProblem = (group: Group): string | null => {
    const edit = editOf(group)
    const bad = [...badEmails(edit.to), ...badEmails(edit.cc)]
    if (bad.length) return `Not a valid e-mail address: ${bad.join(', ')}`
    return splitEmails(edit.to).length === 0 ? 'No To address' : null
  }
  const selectionOf = (group: Group) => {
    const edit = editOf(group)
    return { id: group.id, to: splitEmails(edit.to), cc: splitEmails(edit.cc) }
  }

  const shown = useMemo(() => {
    const words = filter.trim().toLowerCase()
    if (!preview) return []
    if (!words) return preview.groups
    return preview.groups.filter((g) => `${g.name} ${g.codes.join(' ')}`.toLowerCase().includes(words))
  }, [preview, filter])
  const paging = usePagination(shown, 25, `${preview?.jobId}|${filter}`)
  const pickPaging = usePagination(picks, 8)

  const toSend = preview ? preview.groups.filter((g) => ticked.has(g.id)) : []
  const blocked = toSend.filter((g) => editProblem(g))
  const alreadySent = preview !== null && sentPreview === preview.jobId
  const allShownTicked = shown.length > 0 && shown.every((g) => ticked.has(g.id))
  // an empty test To means the signed-in sender's own address
  const testRecipients = {
    to: splitEmails(testTo).length ? splitEmails(testTo) : [fromEmail],
    cc: splitEmails(testCc),
  }
  const testBad = [...badEmails(testTo), ...badEmails(testCc)]

  // In test mode, and from "Test to me", only /send-test is called, which never reads a customer's address.
  async function send(only?: Group) {
    if (!preview) return
    const test = testMode || Boolean(only)
    const groups = only ? [only] : toSend
    setConfirming(false)
    setError(null)
    setSendResult(null)
    setSending(true)
    try {
      const data = test
        ? await post<{ job_id: string }>(`${BASE}/send-test`, {
          job_id: preview.jobId,
          selections: groups.map((g) => ({ id: g.id })),
          ...(testMode ? testRecipients : { to: [fromEmail], cc: [] }),
        })
        : await post<{ job_id: string }>(`${BASE}/send`, { job_id: preview.jobId, selections: groups.map(selectionOf) })
      if (!test) setSentPreview(preview.jobId)
      setMail(null)
      setSendJob(data.job_id)
    } catch (err) {
      setError(message(err, 'Could not start sending.'))
      setSending(false)
    }
  }

  async function startFile(path: string, body: unknown, label: string) {
    setError(null)
    try {
      const data = await post<{ job_id: string }>(`${BASE}${path}`, body)
      setFileJob({ id: data.job_id, label })
    } catch (err) {
      setError(message(err, 'Could not prepare the file.'))
    }
  }

  async function viewMail(group: Group) {
    if (!preview) return
    setError(null)
    try {
      const data = await get<{ subject: string; html: string }>(`${BASE}/runs/${preview.jobId}/mail/${group.id}`)
      setMail({ ...data, group })
    } catch (err) {
      setError(message(err, 'Could not open the mail.'))
    }
  }

  async function addCodes() {
    const codes = codesText.split(/[,;\s]+/).filter(Boolean)
    if (!codes.length) return
    setDialogError(null)
    try {
      const data = await post<{ customers: CustomerHit[]; missing: string[] }>(`${BASE}/codes`, { codes })
      addPicks(data.customers.map(customerPick))
      if (data.missing.length) {
        setDialogError(`Added ${data.customers.length}. Not found in the ERP: ${data.missing.join(', ')}`)
        setCodesText(data.missing.join('\n'))
      } else {
        setCodesText('')
        setDialog(null)
      }
    } catch (err) {
      setDialogError(message(err, 'Could not look the codes up.'))
    }
  }

  async function saveList(replace: boolean) {
    setDialogError(null)
    try {
      await post(`${BASE}/lists`, { name: listName, entries: picks, fixed_cc: fixedCc, replace })
      setDialog(null)
      setNotice(`Saved the list "${listName.trim()}" (${picks.length}).`)
      await loadLists()
    } catch (err) {
      setDialogError(message(err, 'Could not save the list.'))
    }
  }

  function applyList(list: SavedList) {
    setPicks(list.entries)
    setListName(list.name)
    if (list.fixed_cc) setFixedCc(list.fixed_cc)
    setDialog(null)
    setNotice(`Loaded "${list.name}" (${list.entries.length}).`)
  }

  async function removeList(list: SavedList) {
    
    try {
      await del(`${BASE}/lists/${list.id}`)
      await loadLists()
    } catch (err) {
      setDialogError(message(err, 'Could not delete the list.'))
    }
  }

  const listExists = lists.some((l) => l.name.toLowerCase() === listName.trim().toLowerCase())

  return (
    <AppShell title="RDC Customer Balance Reminder">
      <div className="flex flex-col gap-5">
        {emailReady === false && (
          <ErrorBanner>
            <span>
              Your sender e-mail is not set up. You can build and download statements; to send, add it in{' '}
              <Link to="/settings" className="font-semibold underline">Settings</Link>.
            </span>
          </ErrorBanner>
        )}

        <GlassCard padding="lg" className="relative z-20 flex flex-col gap-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-3">
              <Users className="h-5 w-5 text-accent" />
              <h2 className="font-display text-lg font-semibold text-ink">Who to remind</h2>
            </div>
            <div className="flex flex-wrap gap-2">
              <Button variant="secondary" icon={<FolderOpen className="h-4 w-4" />} disabled={busy}
                onClick={() => { setDialogError(null); setDialog('lists'); void loadLists() }}>Saved lists</Button>
              <Button variant="secondary" icon={<ClipboardPaste className="h-4 w-4" />} disabled={busy}
                onClick={() => { setDialogError(null); setDialog('paste') }}>Paste codes</Button>
              <Button variant="secondary" icon={<Save className="h-4 w-4" />} disabled={busy || !picks.length}
                onClick={() => { setDialogError(null); setDialog('save') }}>Save as list</Button>
              <Button variant="ghost" icon={<X className="h-4 w-4" />} disabled={busy || !picks.length}
                onClick={() => { setPicks([]); setListName('') }}>Clear</Button>
            </div>
          </div>

          <div ref={searchArea} className="relative" onFocus={() => setOpen(true)}>
            <SearchBox value={query} onChange={(value) => { setQuery(value); setSearchAgain(0); setOpen(true) }}
              placeholder="Type a customer name, group or code, for example: ultra" />
            {open && query.trim().length >= 2 && (
              <div className="absolute left-0 right-0 top-full z-30 mt-2 max-h-96 overflow-y-auto rounded-2xl border border-border bg-surface p-2 shadow-2xl">
                {searching && !results && <p className="px-3 py-2 text-sm text-ink-faint">Searching...</p>}
                {results && !results.groups.length && !results.customers.length && (
                  <p className="px-3 py-2 text-sm text-ink-faint">No customer or group matches "{debounced}".</p>
                )}
                {results && results.groups.length > 0 && (
                  <>
                    <p className="px-3 pb-1 pt-2 text-xs font-semibold uppercase tracking-wide text-ink-faint">Whole groups</p>
                    {results.groups.map((g) => (
                      <button key={g.key} type="button" disabled={picked.has(`g:${g.key}`) || busy}
                        onClick={() => addPicks([groupPick(g)])}
                        className="flex w-full items-center justify-between gap-3 rounded-xl px-3 py-2 text-left hover:bg-bg-soft disabled:opacity-50">
                        <span className="min-w-0">
                          <span className="block truncate text-sm font-semibold text-ink">{g.name}</span>
                          <span className="text-xs text-ink-faint">
                            {g.members} account{g.members === 1 ? '' : 's'}
                            {g.with_dues !== null && `, ${g.with_dues} with open items`}
                            {picked.has(`g:${g.key}`) && ' · added'}
                          </span>
                        </span>
                        {g.open_amount !== null && <span className="font-mono text-xs tabular-nums text-ink-dim">₹{shortMoney(g.open_amount)}</span>}
                      </button>
                    ))}
                  </>
                )}
                {results && results.customers.length > 0 && (
                  <>
                    <p className="px-3 pb-1 pt-2 text-xs font-semibold uppercase tracking-wide text-ink-faint">Customers</p>
                    {results.customers.map((c) => (
                      <button key={c.code} type="button" disabled={picked.has(`c:${c.code}`) || busy}
                        onClick={() => addPicks([customerPick(c)])}
                        className="flex w-full items-center justify-between gap-3 rounded-xl px-3 py-2 text-left hover:bg-bg-soft disabled:opacity-50">
                        <span className="min-w-0">
                          <span className="block truncate text-sm font-semibold text-ink">{c.name}</span>
                          <span className="block truncate text-xs text-ink-faint">
                            {c.code}{c.group && ` · ${c.group}`}{!c.active && ' · inactive'}{!c.email && ' · no e-mail'}
                            {picked.has(`c:${c.code}`) && ' · added'}
                          </span>
                        </span>
                        {c.open_amount !== null && <span className="font-mono text-xs tabular-nums text-ink-dim">₹{shortMoney(c.open_amount)}</span>}
                      </button>
                    ))}
                  </>
                )}
              </div>
            )}
          </div>
          {searchError && <ErrorBanner>{searchError}</ErrorBanner>}
          {notice && <p className="text-sm text-emerald-600">{notice}</p>}

          {picks.length === 0 ? (
            <p className="flex items-center gap-2 text-sm text-ink-faint">
              <Search className="h-4 w-4" /> Nothing picked yet. Pick single customers, or a whole group for one combined reminder.
            </p>
          ) : (
            <div className="flex flex-col gap-2">
              <p className="text-sm text-ink-dim">{picks.length} picked</p>
              <ul className="flex flex-col divide-y divide-border/60">
                {pickPaging.pagedItems.map((pick) => (
                  <li key={pickId(pick)} className="flex flex-col gap-2 py-2 sm:flex-row sm:items-center">
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm font-semibold text-ink">{pick.label || pick.code}</span>
                      <span className="text-xs text-ink-faint">{pick.kind === 'group' ? 'Whole group' : pick.code}</span>
                    </span>
                    <input value={pick.cc} disabled={busy} aria-label={`Extra Cc for ${pick.label}`}
                      placeholder="Extra Cc for this one (optional)"
                      onChange={(e) => setPicks((current) => current.map((p) => (pickId(p) === pickId(pick) ? { ...p, cc: e.target.value } : p)))}
                      className={cn('field-control sm:w-80', badEmails(pick.cc).length > 0 && 'border-red-500')} />
                    <HoldToConfirmButton size="sm" className="self-end sm:self-auto" disabled={busy} label={`Remove ${pick.label}`}
                      onConfirm={() => setPicks((current) => current.filter((p) => pickId(p) !== pickId(pick)))} />
                  </li>
                ))}
              </ul>
              {picks.length > 8 && <Pagination {...pickPaging} onPageChange={pickPaging.setPage} onPageSizeChange={pickPaging.setPageSize} itemLabel="picks" />}
            </div>
          )}
        </GlassCard>

        <GlassCard padding="lg" className="relative z-10 flex flex-col gap-4">
          <div className="grid gap-4 lg:grid-cols-2">
            <label className="flex flex-col gap-1.5 text-sm font-semibold text-ink">
              As on date
              <DatePicker value={asOn} max={today} disabled={busy} onValueChange={(value) => setAsOn(value || today)} />
            </label>
            <label className="flex flex-col gap-1.5 text-sm font-semibold text-ink">
              Cc on every mail
              <input value={fixedCc} disabled={busy} placeholder="accounts@rdc.in, manager@rdc.in"
                onChange={(e) => setFixedCc(e.target.value)}
                className={cn('field-control font-normal', fixedCcBad.length > 0 && 'border-red-500')} />
              {fixedCcBad.length > 0 && <span className="text-xs font-normal text-red-500">Not a valid e-mail address: {fixedCcBad.join(', ')}</span>}
            </label>
            <div className="flex flex-col gap-1.5 text-sm font-semibold text-ink">
              Mails
              <div className="segmented-control flex flex-col gap-1 sm:flex-row">
                <button type="button" disabled={busy} className={segmentClass(split === 'group', 'sm')} onClick={() => setSplit('group')}>One per group</button>
                <button type="button" disabled={busy} className={segmentClass(split === 'customer', 'sm')} onClick={() => setSplit('customer')}>One per customer</button>
              </div>
              <span className="text-xs font-normal text-ink-faint">
                {split === 'group' ? 'A group gets one mail covering all its customers.' : 'Every customer gets their own mail, even inside a group.'}
              </span>
            </div>
            {include.ageing && <div className="flex flex-col gap-1.5 text-sm font-semibold text-ink">
              Statement PDFs
              <div className="segmented-control flex flex-col gap-1 sm:flex-row">
                <button type="button" disabled={busy} className={segmentClass(attach === 'both', 'sm')} onClick={() => setAttach('both')}>Group and each customer</button>
                <button type="button" disabled={busy} className={segmentClass(attach === 'group', 'sm')} onClick={() => setAttach('group')}>One statement only</button>
              </div>
              <span className="text-xs font-normal text-ink-faint">A mail that would be too big for Gmail keeps the combined statement only.</span>
            </div>}
          </div>
          <div className="grid gap-3 lg:grid-cols-3" role="group" aria-label="What goes with each mail">
            {INCLUDES.map(({ key, label, hint }) => (
              <button key={key} type="button" role="switch" aria-checked={include[key]} disabled={busy}
                onClick={() => setInclude((current) => ({ ...current, [key]: !current[key] }))}
                className={cn('flex items-start gap-3 rounded-xl border p-3 text-left transition disabled:opacity-60',
                  include[key] ? 'border-accent bg-accent/10' : 'border-border/60 hover:bg-bg-soft')}>
                <span aria-hidden className={cn('relative mt-0.5 h-5 w-9 shrink-0 rounded-full transition',
                  include[key] ? 'bg-accent' : 'bg-ink-faint/40')}>
                  <span className={cn('absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition-all',
                    include[key] ? 'left-[18px]' : 'left-0.5')} />
                </span>
                <span className="min-w-0">
                  <span className="block text-sm font-semibold text-ink">{label}</span>
                  <span className="block text-xs text-ink-faint">{hint}</span>
                </span>
              </button>
            ))}
          </div>
          {nothingIncluded && <p className="text-sm text-red-500">Switch on at least one of the three.</p>}
          <div className="flex flex-wrap items-center gap-3">
            <Button icon={<Eye className="h-4 w-4" />} loading={building} onClick={() => void build()}
              disabled={busy || !picks.length || nothingIncluded || fixedCcBad.length > 0 || picks.some((p) => badEmails(p.cc).length > 0)}>
              Build preview
            </Button>
            <span className="text-xs text-ink-faint">Nothing is mailed by this step.</span>
          </div>
          <ProgressPanel<Preview>
            jobId={previewJob}
            poller={(id) => poll<Preview>(id)}
            onDone={previewDone}
            onError={(text) => { setError(text); setBuilding(false); setPreviewJob(null) }}
            onCancel={async () => {
              if (previewJob) await post(`${BASE}/jobs/${previewJob}/cancel`).catch(() => undefined)
              setBuilding(false)
              setPreviewJob(null)
            }}
          />
        </GlassCard>

        {error && <ErrorBanner>{error}</ErrorBanner>}

        {preview && (
          <GlassCard padding="lg" className="flex flex-col gap-4">
            <h2 className="font-display text-lg font-semibold text-ink">
              Reminders as on {formatIndianDate(preview.as_on, { day: '2-digit', month: 'short', year: 'numeric' })}
            </h2>
            {stale && (
              <div className="flex items-start gap-2 rounded-xl border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-ink">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
                The picks or options have changed since this preview. Build the preview again before sending.
              </div>
            )}
            <div className={cn('grid grid-cols-2 gap-3', preview.options.ageing ? 'lg:grid-cols-5' : 'lg:grid-cols-4')}>
              {([
                ['Mails', formatIndianNumber(preview.totals.mails)],
                ['Outstanding', `₹${money(preview.totals.os)}`],
                ['Unapplied', `₹${money(preview.totals.unapplied)}`],
                // without the ageing the customer sees the ledger balance (credits netted off), so show that
                ...(preview.options.ageing
                  ? [['Net outstanding', `₹${money(preview.totals.net_os)}`], ['Overdue', `₹${money(preview.totals.overdue)}`]]
                  : [['Ledger balance', `₹${money(preview.groups.reduce((sum, g) => sum + (g.balance ?? 0), 0))}`]]),
              ]).map(([label, value]) => (
                <div key={label} className="subpanel min-w-0 p-3">
                  <p className="text-xs text-ink-faint">{label}</p>
                  <p className="truncate font-mono text-sm font-semibold tabular-nums text-ink" title={value}>{value}</p>
                </div>
              ))}
            </div>

            {(preview.problems.length > 0 || preview.fixed_cc_rejected.length > 0) && (
              <ul className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-ink">
                {preview.problems.map((p) => <li key={p}>{p}</li>)}
                {preview.fixed_cc_rejected.length > 0 && <li>Left out of Cc, not a valid address: {preview.fixed_cc_rejected.join(', ')}</li>}
              </ul>
            )}
            {preview.no_dues.length > 0 && (
              <details className="text-sm text-ink-dim">
                <summary className="cursor-pointer">{preview.no_dues.length} picked customer{preview.no_dues.length === 1 ? ' has' : 's have'} nothing open, so no statement</summary>
                <p className="mt-2 max-h-40 overflow-y-auto text-xs">{preview.no_dues.map((c) => `${c.code} ${c.name}`).join(' · ')}</p>
              </details>
            )}

            {preview.groups.length === 0 ? (
              <p className="text-sm text-ink-faint">Nothing is open for the picked customers on this date.</p>
            ) : (
              <>
                <div className={cn('flex flex-col gap-3 rounded-xl border p-3',
                  testMode ? 'border-amber-500/60 bg-amber-500/10' : 'border-border/60')}>
                  <label className="flex items-start gap-2 text-sm text-ink">
                    <input type="checkbox" className="mt-1" checked={testMode} disabled={sending}
                      onChange={(e) => setTestMode(e.target.checked)} />
                    <span>
                      <span className="flex items-center gap-1 font-semibold"><FlaskConical className="h-4 w-4" /> Test mode</span>
                      <span className="block text-xs text-ink-faint">
                        Mail only the test addresses below. Customers and salespeople are not mailed.
                      </span>
                    </span>
                  </label>
                  {testMode && (
                    <>
                      <div className="grid gap-3 lg:grid-cols-2">
                        {([['Test To', testTo, setTestTo, fromEmail], ['Test Cc', testCc, setTestCc, 'optional']] as const).map(
                          ([label, value, set, hint]) => (
                            <label key={label} className="flex flex-col gap-1 text-xs font-semibold text-ink">
                              {label}
                              <input value={value} disabled={sending} placeholder={hint} onChange={(e) => set(e.target.value)}
                                className={cn('field-control font-normal', badEmails(value).length > 0 && 'border-red-500')} />
                            </label>
                          ))}
                      </div>
                      {testBad.length > 0 && <p className="text-xs text-red-500">Not a valid e-mail address: {testBad.join(', ')}</p>}
                      <p className="text-xs text-ink-faint">
                        The mails are the ones the customers would get, with [TEST] before the subject. Up to {MAX_TEST_MAILS} at
                        a time, and the preview can still be sent afterwards. An empty Test To means {fromEmail || 'your own address'}.
                      </p>
                      {toSend.length > MAX_TEST_MAILS && (
                        <p className="text-sm text-red-500">{toSend.length} are ticked. Tick up to {MAX_TEST_MAILS} for a test.</p>
                      )}
                    </>
                  )}
                </div>
                <div className="flex flex-wrap gap-2">
                  <Button variant="secondary" icon={<FileSpreadsheet className="h-4 w-4" />} disabled={sending}
                    onClick={() => download(`/runs/${preview.jobId}/excel`)}>Excel</Button>
                  <Button variant="secondary" icon={<FileArchive className="h-4 w-4" />} disabled={sending || fileJob !== null}
                    onClick={() => void startFile(`/runs/${preview.jobId}/zip`, { group_ids: ticked.size === preview.groups.length ? [] : [...ticked] }, 'Preparing the statements...')}>
                    All attachments (zip){ticked.size && ticked.size < preview.groups.length ? `: ${ticked.size} ticked` : ''}
                  </Button>
                  <Button icon={<Send className="h-4 w-4" />} loading={sending}
                    disabled={!emailReady || stale || sending || !toSend.length
                      || (testMode ? testBad.length > 0 || toSend.length > MAX_TEST_MAILS : alreadySent || blocked.length > 0)}
                    onClick={() => setConfirming(true)}>
                    Send {toSend.length} {testMode ? 'test ' : ''}mail{toSend.length === 1 ? '' : 's'}
                  </Button>
                </div>
                {!testMode && alreadySent && !sending && <p className="text-xs text-ink-faint">This preview has been sent. Build a new preview to send again.</p>}
                {!testMode && blocked.length > 0 && (
                  <p className="text-sm text-red-500">
                    Fix or untick {blocked.length} before sending: {blocked.slice(0, 3).map((g) => g.name).join(', ')}{blocked.length > 3 ? ' ...' : ''}
                  </p>
                )}
                {fileJob && (
                  <div className="flex flex-col gap-1">
                    <p className="text-xs text-ink-faint">{fileJob.label}</p>
                    <ProgressPanel<FileResult>
                      jobId={fileJob.id}
                      poller={(id) => poll<FileResult>(id)}
                      onDone={() => { download(`/download/${fileJob.id}`); setFileJob(null) }}
                      onError={(text) => { setError(text); setFileJob(null) }}
                      onCancel={async () => { await post(`${BASE}/jobs/${fileJob.id}/cancel`).catch(() => undefined); setFileJob(null) }}
                    />
                  </div>
                )}

                <ProgressPanel<SendResult>
                  jobId={sendJob}
                  poller={(id) => poll<SendResult>(id)}
                  cancelOnTabClose={false}
                  onDone={(result) => { setSending(false); setSendJob(null); setSendResult(result ?? null); setHistoryKey((n) => n + 1) }}
                  onError={(text) => { setSending(false); setSendJob(null); setError(text); setHistoryKey((n) => n + 1) }}
                />
                {sendResult && (
                  <div className="subpanel flex flex-col gap-2 p-4 text-sm">
                    <p className="font-semibold text-ink">
                      {sendResult.test ? 'Test mail: ' : ''}{sendResult.sent} sent, {sendResult.failed} failed, {sendResult.skipped} not tried
                      {sendResult.test && sendResult.sent > 0 && sendResult.report[0]
                        ? ` (to ${sendResult.report[0].to.join(', ')}${sendResult.report[0].cc.length ? `, Cc ${sendResult.report[0].cc.join(', ')}` : ''} only)`
                        : ''}
                    </p>
                    <ul className="max-h-60 overflow-y-auto">
                      {sendResult.report.map((row) => (
                        <li key={row.id} className="py-1">
                          <span className={row.status === 'sent' ? 'text-emerald-600' : 'text-red-500'}>{row.status === 'sent' ? '✓' : '✗'}</span>{' '}
                          <span className="text-ink">{row.name}{row.code && ` (${row.code})`}</span>{' '}
                          <span className="text-xs text-ink-faint">{row.detail}</span>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                <SearchBox value={filter} onChange={setFilter} placeholder="Find in this preview by name or code" />
                <label className="flex items-center gap-2 text-sm text-ink-dim">
                  <input type="checkbox" checked={allShownTicked} disabled={sending}
                    onChange={() => setTicked((current) => {
                      const next = new Set(current)
                      shown.forEach((g) => (allShownTicked ? next.delete(g.id) : next.add(g.id)))
                      return next
                    })} />
                  Tick all {shown.length} shown
                </label>

                <ul className="flex flex-col divide-y divide-border/60">
                  {paging.pagedItems.map((group) => {
                    const edit = editOf(group)
                    const problem = editProblem(group)
                    const isOpen = expanded === group.id
                    return (
                      <li key={group.id} className="py-3">
                        <div className="flex items-start gap-3">
                          <input type="checkbox" className="mt-1" checked={ticked.has(group.id)} disabled={sending}
                            aria-label={`Send to ${group.name}`}
                            onChange={() => setTicked((current) => {
                              const next = new Set(current)
                              if (next.has(group.id)) next.delete(group.id)
                              else next.add(group.id)
                              return next
                            })} />
                          <button type="button" className="min-w-0 flex-1 text-left" aria-expanded={isOpen}
                            onClick={() => setExpanded(isOpen ? null : group.id)}>
                            <span className="flex items-center gap-1 text-sm font-semibold text-ink">
                              {isOpen ? <ChevronDown className="h-4 w-4 shrink-0" /> : <ChevronRight className="h-4 w-4 shrink-0" />}
                              <span className="min-w-0 break-words">{group.name}</span>
                            </span>
                            <span className="block text-xs text-ink-faint">
                              {group.customers > 1 ? `${group.customers} customers` : group.codes[0]} · {group.invoices} invoice{group.invoices === 1 ? '' : 's'}
                              {group.receipts > 0 && `, ${group.receipts} unapplied receipt${group.receipts === 1 ? '' : 's'}`}
                              {group.oldest_overdue_days > 0 && ` · oldest ${group.oldest_overdue_days} days overdue`}
                              {' · '}To {splitEmails(edit.to).length}, Cc {splitEmails(edit.cc).length}
                            </span>
                            {problem && <span className="block text-xs text-red-500">{problem}</span>}
                            {!problem && group.warnings.length > 0 && (
                              <span className="flex items-center gap-1 text-xs text-amber-600">
                                <AlertTriangle className="h-3 w-3" /> {group.warnings.length === 1 ? '1 note' : `${group.warnings.length} notes`}
                              </span>
                            )}
                          </button>
                          <span className="shrink-0 text-right font-mono text-xs tabular-nums">
                            {preview.options.ageing && <span className="block font-semibold text-ink">₹{money(group.net_os)}</span>}
                            {preview.options.ageing
                              ? <span className="block text-red-500">overdue ₹{money(group.overdue)}</span>
                              : <span className="block text-ink-faint">{(group.balance ?? 0) < 0 ? 'credit' : 'debit'} balance ₹{money(Math.abs(group.balance ?? 0))}</span>}
                          </span>
                        </div>
                        {isOpen && (
                          <div className="mt-3 grid grid-cols-1 items-start gap-4 sm:pl-7 lg:grid-cols-[minmax(0,1fr)_360px]">
                          <div className="flex min-w-0 flex-col gap-3">
                            {group.warnings.map((w) => <p key={w} className="text-xs text-amber-600">{w}</p>)}
                            {testMode && <p className="text-xs text-amber-600">Test mode is on: the To and Cc below are not used.</p>}
                            {(['to', 'cc'] as const).map((field) => (
                              <label key={field} className="flex flex-col gap-1 text-xs font-semibold text-ink">
                                {field === 'to' ? 'To' : 'Cc'}
                                <textarea rows={2} value={edit[field]} disabled={sending}
                                  onChange={(e) => setEdits((current) => ({ ...current, [group.id]: { ...edit, [field]: e.target.value } }))}
                                  className={cn('field-control font-normal', badEmails(edit[field]).length > 0 && 'border-red-500')} />
                              </label>
                            ))}
                            <div className="flex flex-wrap gap-2">
                              <Button variant="secondary" icon={<Eye className="h-4 w-4" />} onClick={() => void viewMail(group)}>See the mail</Button>
                              {preview.options.ageing && (
                                <Button variant="secondary" icon={<FileText className="h-4 w-4" />} disabled={fileJob !== null || sending}
                                  onClick={() => void startFile(`/runs/${preview.jobId}/statement`, { group_id: group.id }, `Drawing the statement of ${group.name}...`)}>
                                  Statement PDF
                                </Button>
                              )}
                              {preview.options.ledger && (
                                <Button variant="secondary" icon={<FileSpreadsheet className="h-4 w-4" />} disabled={fileJob !== null || sending}
                                  onClick={() => void startFile(`/runs/${preview.jobId}/ledger`, { group_id: group.id }, `Writing the customer ledger of ${group.name}...`)}>
                                  Ledger (Excel)
                                </Button>
                              )}
                              {preview.options.letter && Math.abs(group.balance ?? 0) >= 0.005 && (
                                <Button variant="secondary" icon={<FileText className="h-4 w-4" />} disabled={fileJob !== null || sending}
                                  onClick={() => void startFile(`/runs/${preview.jobId}/letter`, { group_id: group.id }, `Drawing the confirmation letter of ${group.name}...`)}>
                                  Confirmation letter
                                </Button>
                              )}
                              <Button variant="ghost" icon={<FlaskConical className="h-4 w-4" />}
                                disabled={!emailReady || stale || sending || (testMode && testBad.length > 0)}
                                title={`Sends this reminder to ${testMode ? testRecipients.to.join(', ') : fromEmail} only, marked [TEST]`}
                                onClick={() => void send(group)}>{testMode ? 'Test this one' : 'Test to me'}</Button>
                            </div>
                          </div>
                          {preview.options.ageing ? (
                            <StatementPage
                              path={`${BASE}/runs/${preview.jobId}/page/${group.id}`}
                              name={group.name}
                              others={preview.attach === 'both' && group.customers > 1 ? group.customers : 0}
                              downloading={fileJob !== null || sending}
                              onDownload={() => void startFile(`/runs/${preview.jobId}/statement`, { group_id: group.id }, `Drawing the statement of ${group.name}...`)}
                            />
                          ) : preview.options.letter && Math.abs(group.balance ?? 0) >= 0.005 ? (
                            <StatementPage
                              letter
                              path={`${BASE}/runs/${preview.jobId}/page/${group.id}`}
                              name={group.name}
                              others={0}
                              downloading={fileJob !== null || sending}
                              onDownload={() => void startFile(`/runs/${preview.jobId}/letter`, { group_id: group.id }, `Drawing the confirmation letter of ${group.name}...`)}
                            />
                          ) : (
                            <p className="text-xs text-ink-faint">No PDF goes with this mail{preview.options.ledger ? ', only the customer ledger (Excel)' : ''}.</p>
                          )}
                          </div>
                        )}
                      </li>
                    )
                  })}
                </ul>
                {shown.length === 0 && <p className="text-sm text-ink-faint">No reminder matches "{filter}".</p>}
                <Pagination {...paging} onPageChange={paging.setPage} onPageSizeChange={paging.setPageSize} itemLabel="reminders" />
              </>
            )}
          </GlassCard>
        )}

        <SendHistoryCard baseUrl={BASE} refreshKey={historyKey} />
      </div>

      <Modal open={confirming} onClose={() => setConfirming(false)} title={testMode ? 'Send the test mails?' : 'Send the reminders?'}>
        <div className="flex flex-col gap-3 text-sm text-ink">
          {testMode ? (
            <>
              <p><b>{toSend.length}</b> test mail{toSend.length === 1 ? '' : 's'} will go from <b>{fromEmail}</b>. Customers and salespeople are not mailed.</p>
              <p className="break-words"><b>To:</b> {testRecipients.to.join(', ')}</p>
              <p className="break-words"><b>Cc:</b> {testRecipients.cc.join(', ') || 'none'}</p>
              <ul className="max-h-48 overflow-y-auto text-xs text-ink-dim">
                {toSend.map((g) => <li key={g.id}>{g.name}{g.customers === 1 && ` (${g.codes[0]})`}</li>)}
              </ul>
            </>
          ) : (
          <>
          <p>
            <b>{toSend.length}</b> mail{toSend.length === 1 ? '' : 's'} will go to customers from <b>{fromEmail}</b>, to{' '}
            {new Set(toSend.flatMap((g) => splitEmails(editOf(g).to))).size} To and{' '}
            {new Set(toSend.flatMap((g) => splitEmails(editOf(g).cc))).size} Cc addresses, with net outstanding{' '}
            <b>₹{money(toSend.reduce((total, g) => total + g.net_os, 0))}</b>. A sent mail cannot be called back.
          </p>
          <ul className="max-h-48 overflow-y-auto text-xs text-ink-dim">
            {toSend.map((g) => <li key={g.id}>{g.name}{g.customers === 1 && ` (${g.codes[0]})`}: {editOf(g).to}</li>)}
          </ul>
          </>
          )}
          <div className="flex flex-wrap justify-end gap-2">
            <Button variant="secondary" onClick={() => setConfirming(false)}>Cancel</Button>
            <Button icon={<Send className="h-4 w-4" />} onClick={() => void send()}>{testMode ? 'Send test' : 'Send now'}</Button>
          </div>
        </div>
      </Modal>

      <Modal open={mail !== null} onClose={() => setMail(null)} title="The mail" className="max-w-5xl">
        {mail && (
          <div className="flex flex-col gap-2 text-sm text-ink">
            <div className="flex items-start justify-between gap-3">
              <p className="min-w-0 break-words"><b>Subject:</b> {mail.subject}</p>
              <PostageStamp />
            </div>
            <p className="break-words text-xs text-ink-dim"><b>To:</b> {(testMode ? testRecipients.to.join(', ') : editOf(mail.group).to) || 'none'}</p>
            <p className="break-words text-xs text-ink-dim"><b>Cc:</b> {(testMode ? testRecipients.cc.join(', ') : editOf(mail.group).cc) || 'none'}</p>
            <iframe title="Mail preview" sandbox="" srcDoc={mail.html} className="h-[60vh] w-full rounded-xl border border-border bg-white" />
          </div>
        )}
      </Modal>

      <Modal open={dialog === 'paste'} onClose={() => setDialog(null)} title="Paste customer codes">
        <div className="flex flex-col gap-3">
          <textarea rows={8} value={codesText} onChange={(e) => setCodesText(e.target.value)} className="field-control"
            placeholder="One code a line, or separated by spaces or commas. A column copied from Excel works." />
          {dialogError && <ErrorBanner>{dialogError}</ErrorBanner>}
          <div className="flex justify-end"><Button onClick={() => void addCodes()} disabled={!codesText.trim()}>Add these</Button></div>
        </div>
      </Modal>

      <Modal open={dialog === 'save'} onClose={() => setDialog(null)} title="Save this list">
        <div className="flex flex-col gap-3 text-sm text-ink">
          <p className="text-ink-dim">Saves the {picks.length} picks, their extra Cc and the Cc on every mail, for everyone using this application.</p>
          <input value={listName} maxLength={120} onChange={(e) => setListName(e.target.value)} placeholder="Name of the list" className="field-control" />
          {dialogError && <ErrorBanner>{dialogError}</ErrorBanner>}
          <div className="flex justify-end">
            <Button disabled={!listName.trim()} onClick={() => void saveList(listExists)}>{listExists ? 'Replace that list' : 'Save'}</Button>
          </div>
        </div>
      </Modal>

      <Modal open={dialog === 'lists'} onClose={() => setDialog(null)} title="Saved lists">
        <div className="flex flex-col gap-2 text-sm">
          {dialogError && <ErrorBanner>{dialogError}</ErrorBanner>}
          {lists.length === 0 && <p className="text-ink-faint">No list has been saved yet. Pick customers, then use "Save as list".</p>}
          <ul className="max-h-80 overflow-y-auto divide-y divide-border/60">
            {lists.map((list) => (
              <li key={list.id} className="flex items-center gap-2 py-2">
                <button type="button" className="min-w-0 flex-1 rounded-lg px-2 py-1 text-left hover:bg-bg-soft" onClick={() => applyList(list)}>
                  <span className="block truncate font-semibold text-ink">{list.name}</span>
                  <span className="text-xs text-ink-faint">{list.entries.length} picks</span>
                </button>
                <HoldToConfirmButton size="sm" label={`Delete the saved list ${list.name}`} onConfirm={() => void removeList(list)} />
              </li>
            ))}
          </ul>
        </div>
      </Modal>
    </AppShell>
  )
}
