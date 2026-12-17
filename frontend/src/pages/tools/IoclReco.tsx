import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import { CircleCheck, Download, FileUp, Fuel, RotateCcw } from 'lucide-react'
import { AppShell } from '@/components/AppShell'
import { GlassCard } from '@/components/GlassCard'
import { Button } from '@/components/Button'
import { ErrorBanner } from '@/components/ErrorBanner'
import { FileDropzone } from '@/components/FileDropzone'
import { MappingTable, type MappingRow } from '@/components/MappingTable'
import { Modal } from '@/components/Modal'
import { ProgressPanel, type JobState, type JobStatus } from '@/components/ProgressPanel'
import { ApiError, apiUrl, del, get, post, postForm, put } from '@/lib/api'
import { formatIndianDate, formatIndianNumber } from '@/lib/regional'
import { Step, message } from './hsbc/parts'

const BASE = '/tools/iocl-reco'
const TITLE = 'Ultrafine IOCL Reco'
const STATEMENT_ACCEPT = '.csv,.xlsx,.xlsm,.xlsb,.xls'

interface Unmapped { card_no: string; vehicle_no: string; count: number; amount: number; state: string; place: string; pump: string }
interface Place { location: string; total: number; vendors: { vendor: string; amount: number }[] }
interface Result {
  token: string; file_name: string; period_from: string; period_to: string; customer_id: string
  opening: number; closing: number; sales_count: number; sales_total: number
  money_in: number; money_out: number; balance_check: '' | 'iocl' | 'rows'
  warnings: string[]; unmapped: Unmapped[]; built: boolean; download_name?: string; tree?: Place[]
}
interface Card { card_no: string; location: string; vendor_name: string; vehicle_type: string; vehicle_no: string; as_of: string }
interface Imported {
  added: string[]; changed: { card_no: string; from: string; to: string }[]; unchanged: number
  kept_newer: string[]; files_without_mappings: string[]
}
type Entry = { location: string; vendor_name: string; vehicle_type: string }

interface JobResponse { status: JobStatus; progress: number; phase: string; result: Result | null; error: string | null }

async function pollReco(jobId: string): Promise<JobState<Result>> {
  const job = await get<JobResponse>(`${BASE}/jobs/${jobId}`)
  return { status: job.status, progress: (job.progress ?? 0) * 100, phase: job.phase, result: job.result ?? undefined, error: job.error ?? undefined }
}

function download(url: string, name: string) {
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
}

const money = (value: number) => formatIndianNumber(value, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const unique = (values: string[]) => [...new Map(values.filter(Boolean).map((v) => [v.toLowerCase(), v])).values()].sort((a, b) => a.localeCompare(b))

function Tile({ value, label }: { value: string; label: string }) {
  return (
    <div className="subpanel p-3 text-center">
      <p className="break-words text-lg font-bold text-ink sm:text-xl">{value}</p>
      <p className="text-xs text-ink-faint">{label}</p>
    </div>
  )
}

export default function IoclReco() {
  const [file, setFile] = useState<File | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<Result | null>(null)
  const [jobId, setJobId] = useState<string | null>(null)

  const [cards, setCards] = useState<Card[]>([])
  const [cardsError, setCardsError] = useState<string | null>(null)
  const [mapOpen, setMapOpen] = useState(false)
  const [entries, setEntries] = useState<Record<string, Entry>>({})
  const [saving, setSaving] = useState(false)
  const [mapError, setMapError] = useState<string | null>(null)
  const [importing, setImporting] = useState(false)
  const [imported, setImported] = useState<Imported | null>(null)
  const importInput = useRef<HTMLInputElement>(null)
  const quiet = useRef(false)                  // a rebuild after a table change must not reopen the popup

  const loadCards = useCallback(async () => {
    try {
      setCards((await get<{ cards: Card[] }>(`${BASE}/cards`)).cards)
      setCardsError(null)
    } catch (err) {
      setCardsError(err instanceof ApiError && err.status === 404
        ? 'This page is new on this server. Restart the suite (start_all.bat) to switch it on.'
        : message(err, 'The card mappings could not be loaded.'))
    }
  }, [])

  useEffect(() => { void loadCards() }, [loadCards])

  async function upload(next: File) {
    quiet.current = false
    setBusy(true)
    setError(null)
    setResult(null)
    setJobId(null)
    setEntries({})
    try {
      const form = new FormData()
      form.append('file', next)
      const reply = await postForm<{ job_id: string }>(`${BASE}/statement`, form)
      setJobId(reply.job_id)
    } catch (err) {
      setError(message(err, 'The statement could not be read.'))
      setBusy(false)
    }
  }

  async function rebuild(token: string, allowUnmapped: boolean) {
    setBusy(true)
    setError(null)
    try {
      const reply = await post<{ job_id: string }>(`${BASE}/build/${token}`, { allow_unmapped: allowUnmapped })
      setJobId(reply.job_id)
    } catch (err) {
      setError(message(err, 'The reconciliation could not be built.'))
      setBusy(false)
    }
  }

  function finished(next: Result | undefined) {
    setResult(next ?? null)
    setJobId(null)
    setBusy(false)
    if (next && !next.built && !quiet.current) {
      setMapError(null)
      setMapOpen(true)
    }
  }

  function failed(text: string) {
    setError(text)
    setJobId(null)
    setBusy(false)
  }

  function startAgain() {
    setFile(null)
    setResult(null)
    setError(null)
    setJobId(null)
    setBusy(false)
    setMapOpen(false)
    setEntries({})
  }

  function choose(files: File[]) {
    const next = files[0]
    if (!next || busy) return
    setFile(next)
    void upload(next)
  }

  const entry = (card: string): Entry => entries[card] ?? { location: '', vendor_name: '', vehicle_type: '' }
  const setEntry = (card: string, field: keyof Entry, value: string) =>
    setEntries((current) => ({ ...current, [card]: { ...(current[card] ?? { location: '', vendor_name: '', vehicle_type: '' }), [field]: value } }))
  const unmapped = result?.unmapped ?? []
  const filled = unmapped.filter((c) => entry(c.card_no).location.trim() && entry(c.card_no).vendor_name.trim())

  /** After a card was added, changed, removed or imported: the figures on screen (and the workbook) follow it. */
  function refreshResult() {
    if (!result || busy) return
    quiet.current = true
    void rebuild(result.token, result.built && result.unmapped.length > 0)
  }

  /** Saves every card filled in the popup, then builds; ``allowUnmapped`` leaves the others as "Unmapped". */
  async function saveAndBuild(allowUnmapped: boolean) {
    if (!result) return
    quiet.current = false
    setSaving(true)
    setMapError(null)
    try {
      for (const card of filled) {
        await put(`${BASE}/cards/${card.card_no}`, { ...entry(card.card_no), vehicle_no: card.vehicle_no })
      }
      await loadCards()
      setMapOpen(false)
      await rebuild(result.token, allowUnmapped)
    } catch (err) {
      setMapError(message(err, 'The mappings could not be saved.'))
    } finally {
      setSaving(false)
    }
  }

  async function importFiles(files: FileList | null) {
    if (!files?.length) return
    setImporting(true)
    setImported(null)
    setCardsError(null)
    try {
      const form = new FormData()
      Array.from(files).forEach((f) => form.append('files', f))
      const done = await postForm<Imported>(`${BASE}/cards/import`, form)
      setImported(done)
      await loadCards()
      if (done.added.length || done.changed.length) refreshResult()
    } catch (err) {
      setCardsError(message(err, 'The files could not be imported.'))
    } finally {
      setImporting(false)
      if (importInput.current) importInput.current.value = ''
    }
  }

  async function saveCard(row: MappingRow) {
    const cardNo = (row.card_no ?? '').replace(/\s+/g, '')
    await put(`${BASE}/cards/${encodeURIComponent(cardNo)}`, {
      location: row.location ?? '', vendor_name: row.vendor_name ?? '',
      vehicle_type: row.vehicle_type ?? '', vehicle_no: row.vehicle_no ?? '',
    })
    return cardNo
  }

  const rows: MappingRow[] = cards.map((c) => ({ ...c, as_of: c.as_of && c.as_of > '2001' ? formatIndianDate(c.as_of) : '' }))
  const locations = unique(cards.map((c) => c.location))
  const vendors = unique(cards.map((c) => c.vendor_name))
  const types = unique(cards.map((c) => c.vehicle_type))

  return (
    <AppShell title={TITLE}>
      <div className="flex flex-col gap-6">
        <GlassCard padding="lg" className="flex items-center gap-4">
          <span className="icon-tile grid h-12 w-12 shrink-0 place-items-center rounded-xl"><Fuel className="h-5 w-5" /></span>
          <div className="min-w-0">
            <p className="text-sm font-semibold text-accent">Fuel card statement</p>
            <h2 className="mt-1.5 font-display text-xl font-semibold tracking-[-0.025em] text-ink">IOCL reconciliation by location and vendor</h2>
            <p className="mt-1 text-sm leading-6 text-ink-dim">
              Upload the IOCL statement. The Sale rows get their vendor, location and vehicle type from the card number, and
              the workbook shows the opening and closing balance with the amounts by location and vendor. As Per Books is left
              empty for you to fill.
            </p>
          </div>
        </GlassCard>

        <Step n={1} title="IOCL statement" hint="The Customer Transaction Details Report, as the CSV downloaded from IOCL (not the PDF).">
          <FileDropzone
            accept={STATEMENT_ACCEPT}
            label={busy ? 'Reading the statement…' : 'Drag & drop the IOCL statement here, or click to browse'}
            hint="CSV (or Excel)"
            files={file ? [file] : []}
            onFilesSelected={choose}
            onRemove={busy ? undefined : startAgain}
          />
          {busy && !jobId && <p className="text-sm text-ink-dim" role="status">Uploading the statement…</p>}
          {jobId && (
            <ProgressPanel<Result>
              jobId={jobId}
              poller={pollReco}
              onDone={finished}
              onError={failed}
              onCancel={async () => {
                await post(`${BASE}/jobs/${jobId}/cancel`)
                startAgain()
              }}
            />
          )}
          {error && <ErrorBanner>{error}</ErrorBanner>}
          {result && !result.built && !busy && (
            <div className="flex flex-col gap-3 rounded-xl border border-amber-500/40 p-4 sm:flex-row sm:items-center sm:justify-between">
              <p className="text-sm text-ink">
                {result.unmapped.length === 1 ? '1 card in this statement is' : `${formatIndianNumber(result.unmapped.length)} cards in this statement are`} not mapped yet, so the workbook is not built.
              </p>
              <Button onClick={() => setMapOpen(true)}>Map the cards</Button>
            </div>
          )}
        </Step>

        {result && (
          <GlassCard padding="lg" className="flex flex-col gap-5">
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
              <h3 className="font-display text-lg font-semibold text-ink">
                {formatIndianDate(result.period_from)} to {formatIndianDate(result.period_to)}
              </h3>
              <div className="flex flex-col gap-2 sm:flex-row">
                <Button variant="secondary" icon={<RotateCcw className="h-4 w-4" />} disabled={busy} onClick={startAgain}>Start again</Button>
                {result.built && (
                  <Button icon={<Download className="h-4 w-4" />} disabled={busy}
                    onClick={() => download(apiUrl(`${BASE}/download/${result.token}`), result.download_name ?? 'IOCL Working.xlsx')}>
                    Download the workbook
                  </Button>
                )}
              </div>
            </div>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <Tile value={`₹ ${money(result.opening)}`} label="Opening balance (statement)" />
              <Tile value={`₹ ${money(result.closing)}`} label="Closing balance (statement)" />
              <Tile value={`₹ ${money(result.sales_total)}`} label="Total sales" />
              <Tile value={formatIndianNumber(result.sales_count)} label="Sale rows" />
            </div>
            {result.balance_check && (
              <div className="subpanel flex items-start gap-3 p-3" role="status" data-testid="iocl-balance-check">
                <CircleCheck className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
                <div className="min-w-0 text-sm text-ink">
                  <p className="font-semibold">
                    {result.balance_check === 'iocl' ? 'Balances agree with the totals IOCL prints on the statement' : 'Balances agree with every row of the statement'}
                  </p>
                  <p className="break-words text-ink-dim">
                    Opening ₹ {money(result.opening)} + recharges ₹ {money(result.money_in)} − sales
                    {result.money_out - result.sales_total > 0.005 ? ' and reversals' : ''} ₹ {money(result.money_out)} = closing ₹ {money(result.closing)}
                  </p>
                </div>
              </div>
            )}
            {result.warnings.map((warning) => (
              <p key={warning} className="text-sm text-amber-600 dark:text-amber-400">{warning}</p>
            ))}
            {result.built && result.tree && (
              <div className="max-h-[32rem] overflow-auto rounded-xl border border-border">
                <table className="w-full text-left text-sm" data-testid="iocl-summary">
                  <thead className="sticky top-0 bg-bg-soft text-xs text-ink-dim">
                    <tr><th className="px-2 py-2 sm:px-3">Location</th><th className="px-2 py-2 sm:px-3">Vendor Name</th><th className="px-2 py-2 sm:px-3 text-right">Sum of Amount</th></tr>
                  </thead>
                  <tbody>
                    {result.tree.map((place) => (
                      <Fragment key={place.location}>
                        <tr className="border-t border-border bg-bg-soft/40 font-semibold text-ink">
                          <td className="px-2 py-2 sm:px-3" colSpan={2}>{place.location}</td>
                          <td className="px-2 py-2 sm:px-3 text-right tabular-nums">{money(place.total)}</td>
                        </tr>
                        {place.vendors.map((vendor) => (
                          <tr key={vendor.vendor} className="border-t border-border/60 text-ink">
                            <td />
                            <td className="px-2 py-2 sm:px-3">{vendor.vendor}</td>
                            <td className="px-2 py-2 sm:px-3 text-right tabular-nums">{money(vendor.amount)}</td>
                          </tr>
                        ))}
                      </Fragment>
                    ))}
                    <tr className="border-t-2 border-border font-bold text-ink">
                      <td className="px-2 py-2 sm:px-3" colSpan={2}>TOTAL</td>
                      <td className="px-2 py-2 sm:px-3 text-right tabular-nums">{money(result.sales_total)}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            )}
          </GlassCard>
        )}

        <Step n={2} title="Card mappings" hint="Which location, vendor and vehicle type each fuel card belongs to. Saved once and used every month.">
          <div className="flex flex-wrap items-center gap-3">
            <input ref={importInput} type="file" multiple accept=".xlsx,.xlsm" className="hidden" aria-label="Working files to import"
              onChange={(e) => void importFiles(e.target.files)} />
            <Button variant="secondary" icon={<FileUp className="h-4 w-4" />} loading={importing} onClick={() => importInput.current?.click()}>
              Import from working files
            </Button>
            <Button variant="secondary" icon={<Download className="h-4 w-4" />} disabled={!cards.length}
              onClick={() => download(apiUrl(`${BASE}/cards/export`), 'IOCL card mappings.xlsx')}>
              Export
            </Button>
          </div>
          {cardsError && <ErrorBanner>{cardsError}</ErrorBanner>}
          {imported && (
            <div className="subpanel flex flex-col gap-1 p-3 text-sm text-ink" role="status">
              <p>
                Import done: {imported.added.length} added, {imported.changed.length} changed, {imported.unchanged} already the same
                {imported.kept_newer.length ? `, ${imported.kept_newer.length} kept because yours are newer` : ''}.
              </p>
              {imported.changed.map((c) => (
                <p key={c.card_no} className="break-words text-xs text-ink-dim">Card {c.card_no}: {c.from} → {c.to}</p>
              ))}
              {imported.files_without_mappings.map((name) => (
                <p key={name} className="text-xs text-amber-600 dark:text-amber-400">No mappings found in {name}.</p>
              ))}
            </div>
          )}
          <MappingTable
            columns={[
              { key: 'card_no', label: 'Card number' },
              { key: 'location', label: 'Location' },
              { key: 'vendor_name', label: 'Vendor Name' },
              { key: 'vehicle_type', label: 'Vehicle Type' },
              { key: 'vehicle_no', label: 'Vehicle No' },
              { key: 'as_of', label: 'Data as of', readOnly: true },
            ]}
            rows={rows}
            addLabel="Add card"
            onAdd={async (row) => {
              if (cards.some((c) => c.card_no === (row.card_no ?? '').replace(/\s+/g, ''))) {
                throw new Error('This card is already mapped. Edit its row instead.')
              }
              await saveCard(row)
              await loadCards()
              refreshResult()
            }}
            onEdit={async (index, row) => {
              const before = cards[index].card_no
              const after = await saveCard(row)
              if (after !== before) await del(`${BASE}/cards/${before}`)
              await loadCards()
              refreshResult()
            }}
            onDelete={async (index) => {
              await del(`${BASE}/cards/${cards[index].card_no}`)
              await loadCards()
              refreshResult()
            }}
          />
        </Step>
      </div>

      <Modal open={mapOpen && unmapped.length > 0} onClose={() => setMapOpen(false)} title="Map the new cards" className="max-w-3xl">
        <div className="flex flex-col gap-4">
          <p className="text-sm text-ink-dim">These cards are in the statement but have no mapping. What you save is used every month.</p>
          <datalist id="iocl-locations">{locations.map((v) => <option key={v} value={v} />)}</datalist>
          <datalist id="iocl-vendors">{vendors.map((v) => <option key={v} value={v} />)}</datalist>
          <datalist id="iocl-types">{types.map((v) => <option key={v} value={v} />)}</datalist>
          {unmapped.map((card) => (
            <fieldset key={card.card_no} className="subpanel flex flex-col gap-2 p-3">
              <legend className="sr-only">Card {card.card_no}</legend>
              <p className="break-words text-sm font-semibold text-ink">{card.card_no} <span className="font-normal text-ink-dim">{card.vehicle_no}</span></p>
              <p className="break-words text-xs text-ink-faint">
                {formatIndianNumber(card.count)} sale{card.count === 1 ? '' : 's'} of ₹ {money(card.amount)} · {card.pump}, {card.state}
              </p>
              <div className="grid gap-2 sm:grid-cols-3">
                <input className="field-control" placeholder="Location" aria-label={`Location of card ${card.card_no}`} list="iocl-locations"
                  value={entry(card.card_no).location} onChange={(e) => setEntry(card.card_no, 'location', e.target.value)} />
                <input className="field-control" placeholder="Vendor Name" aria-label={`Vendor of card ${card.card_no}`} list="iocl-vendors"
                  value={entry(card.card_no).vendor_name} onChange={(e) => setEntry(card.card_no, 'vendor_name', e.target.value)} />
                <input className="field-control" placeholder="Vehicle Type" aria-label={`Vehicle type of card ${card.card_no}`} list="iocl-types"
                  value={entry(card.card_no).vehicle_type} onChange={(e) => setEntry(card.card_no, 'vehicle_type', e.target.value)} />
              </div>
              {(entry(card.card_no).location || entry(card.card_no).vendor_name || entry(card.card_no).vehicle_type) &&
                !(entry(card.card_no).location.trim() && entry(card.card_no).vendor_name.trim()) && (
                <p className="text-xs text-amber-600 dark:text-amber-400">Needs both Location and Vendor Name to be saved.</p>
              )}
            </fieldset>
          ))}
          {mapError && <ErrorBanner>{mapError}</ErrorBanner>}
          <div className="flex flex-col-reverse gap-3 sm:flex-row sm:justify-end">
            {filled.length < unmapped.length && (
              <Button variant="secondary" disabled={saving} onClick={() => void saveAndBuild(true)}>
                {filled.length ? 'Save and build, rest as Unmapped' : 'Build with them as Unmapped'}
              </Button>
            )}
            <Button loading={saving} disabled={!filled.length} onClick={() => void saveAndBuild(false)}>
              Save {filled.length ? formatIndianNumber(filled.length) : ''} and build
            </Button>
          </div>
        </div>
      </Modal>
    </AppShell>
  )
}
