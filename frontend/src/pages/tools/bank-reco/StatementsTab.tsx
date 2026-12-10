import { useCallback, useEffect, useRef, useState, type DragEvent } from 'react'
import { AlertTriangle, CheckCircle2, Eye, FileText, Loader2, Trash2, UploadCloud, XCircle } from 'lucide-react'
import { GlassCard } from '@/components/GlassCard'
import { Button } from '@/components/Button'
import { del, get, postForm } from '@/lib/api'
import { formatIndianDate, formatIndianNumber } from '@/lib/regional'
import { cn } from '@/utils/cn'
import { Field, message } from '../hsbc/parts'
import { StatementLinesModal } from './StatementLinesModal'
import type { Bank, Coverage, StatementUpload, UploadReply } from './types'

const BASE = '/tools/bank-reco'
const EXTENSIONS = ['.xlsx', '.xlsm', '.xlsb', '.xls', '.csv', '.txt', '.htm', '.html']
const ACCEPT = EXTENSIONS.join(',')

const money = (v: number | null | undefined) =>
  v === null || v === undefined ? '' : formatIndianNumber(v, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const day = (v: string | null | undefined) => (v ? formatIndianDate(v) : '')

type FileState = { name: string; state: 'waiting' | 'reading' | 'done' | 'failed'; upload?: StatementUpload; error?: string }

/**
 * One bank at a time: choose the bank, then upload its statements (any number of files at once), see what is stored,
 * who uploaded each file, and view the stored lines. Keeping each bank on its own avoids putting a file under the wrong bank.
 */
export function StatementsTab({ banks, bankId, onBank, isAdmin, onChanged }: {
  banks: Bank[]; bankId: number | ''; onBank: (id: number | '') => void; isAdmin: boolean; onChanged: () => void
}) {
  const bank = banks.find((b) => b.id === bankId) ?? null
  const [uploads, setUploads] = useState<StatementUpload[] | null>(null)
  const [coverage, setCoverage] = useState<Coverage | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [files, setFiles] = useState<FileState[]>([])
  const [working, setWorking] = useState(false)
  const [dragging, setDragging] = useState(false)
  const [viewing, setViewing] = useState<StatementUpload | 'all' | null>(null)
  const input = useRef<HTMLInputElement>(null)
  const seq = useRef(0)

  const load = useCallback((id: number) => {
    const mine = ++seq.current
    get<{ uploads: StatementUpload[]; coverage: Coverage | null }>(`${BASE}/banks/${id}/statements`)
      .then((r) => { if (mine === seq.current) { setUploads(r.uploads); setCoverage(r.coverage); setError(null) } })
      .catch((err) => { if (mine === seq.current) { setUploads([]); setError(message(err, 'The uploads could not be loaded.')) } })
  }, [])

  useEffect(() => {
    setUploads(null); setCoverage(null); setFiles([]); setError(null); setViewing(null)
    if (bankId !== '') load(bankId)
  }, [bankId, load])

  async function uploadAll(picked: File[]) {
    if (!bank || picked.length === 0 || working) return
    const id = bank.id
    const list: FileState[] = picked.map((f) => ({ name: f.name, state: 'waiting' }))
    const update = (i: number, patch: Partial<FileState>) => { list[i] = { ...list[i], ...patch }; setFiles([...list]) }
    setFiles([...list])
    setWorking(true)
    setError(null)
    for (let i = 0; i < picked.length; i++) {
      const f = picked[i]
      if (!EXTENSIONS.some((x) => f.name.toLowerCase().endsWith(x))) {
        update(i, { state: 'failed', error: `Not a supported statement file (use ${EXTENSIONS.join(', ')}).` })
        continue
      }
      update(i, { state: 'reading' })
      try {
        const form = new FormData()
        form.append('file', f)
        const r = await postForm<UploadReply>(`${BASE}/banks/${id}/statements`, form)
        update(i, { state: 'done', upload: r.upload })
      } catch (err) {
        update(i, { state: 'failed', error: message(err, 'This statement could not be read.') })
      }
    }
    setWorking(false)
    load(id)
    onChanged()
  }

  async function forget(u: StatementUpload) {
    if (!window.confirm(`Forget the upload "${u.filename}" and the ${formatIndianNumber(u.added_lines)} lines it added? This cannot be undone.`)) return
    try {
      await del(`${BASE}/statements/${u.id}`)
      load(u.bank_id)
      onChanged()
    } catch (err) {
      setError(message(err, 'The upload could not be removed.'))
    }
  }

  function onDrop(e: DragEvent<HTMLDivElement>) {
    e.preventDefault()
    setDragging(false)
    void uploadAll(Array.from(e.dataTransfer.files))
  }

  const done = files.filter((f) => f.state === 'done').length
  const failed = files.filter((f) => f.state === 'failed').length

  return (
    <div className="flex flex-col gap-6">
      <GlassCard padding="lg" className="flex flex-col gap-4">
        <div>
          <h3 className="font-display text-lg font-semibold text-ink">Choose the bank</h3>
          <p className="text-sm text-ink-dim">Statements are kept per bank. Pick the bank first, then add its statement files.</p>
        </div>
        <Field label="Bank" className="max-w-md">
          <select className="field-control w-full" value={bankId} disabled={working} aria-label="Bank whose statements to manage"
            onChange={(e) => onBank(e.target.value === '' ? '' : Number(e.target.value))}>
            <option value="">Choose the bank…</option>
            {banks.map((b) => <option key={b.id} value={b.id}>{b.name}{b.is_active ? '' : ' (inactive)'}</option>)}
          </select>
        </Field>
      </GlassCard>

      {!bank && (
        <GlassCard padding="lg" className="text-sm text-ink-dim">
          Choose a bank above to add its statements, see what is stored and view the lines.
        </GlassCard>
      )}

      {bank && (
        <GlassCard padding="lg" className="flex min-w-0 flex-col gap-6 [&>*]:min-w-0" data-testid={`statements-of-${bank.id}`}>
          <div className="flex flex-col gap-1 sm:flex-row sm:items-start sm:justify-between">
            <div className="min-w-0">
              <h3 className="font-display text-xl font-semibold text-ink">{bank.name}</h3>
              <p className="text-sm text-ink-dim">
                {bank.layout_name} layout{bank.gl_code ? ` · GL ${bank.gl_code}` : ' · not linked to an ERP account'}
              </p>
            </div>
            <Button variant="secondary" icon={<Eye className="h-4 w-4" />} disabled={!coverage || coverage.lines === 0}
              onClick={() => setViewing('all')}>View all stored lines</Button>
          </div>

          {error && <p className="text-sm text-red-600 dark:text-red-400" role="alert">{error}</p>}

          {/* what is stored */}
          <section aria-label="What is stored" className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {coverage ? (
              <>
                <Stat label="Lines stored" value={formatIndianNumber(coverage.lines)} note={`from ${formatIndianNumber(coverage.uploads)} upload${coverage.uploads === 1 ? '' : 's'}`} />
                <Stat label="From" value={day(coverage.first)} note={`to ${day(coverage.last)}`} />
                <Stat label="Opening balance" value={money(coverage.opening)} note={`on ${day(coverage.first)}`} />
                <Stat label="Closing balance" value={money(coverage.closing)} note={`on ${day(coverage.last)}`} />
              </>
            ) : uploads === null ? (
              <p className="text-sm text-ink-faint sm:col-span-4"><Loader2 className="mr-1 inline h-4 w-4 animate-spin" />Loading…</p>
            ) : (
              <p className="text-sm text-ink-dim sm:col-span-4">Nothing is stored for this bank yet. Without a statement a report has only the ERP side for it.</p>
            )}
          </section>

          {coverage && coverage.gap_count > 0 && (
            <div className="rounded-xl border border-amber-500/40 bg-amber-500/5 p-3 text-sm text-amber-800 dark:text-amber-300" role="status">
              <p className="flex items-center gap-2 font-semibold"><AlertTriangle className="h-4 w-4" /> Lines may be missing in {formatIndianNumber(coverage.gap_count)} place{coverage.gap_count === 1 ? '' : 's'}: the running balance does not follow.</p>
              <ul className="ml-6 mt-1 list-disc text-xs leading-5">
                {coverage.gaps.map((g) => <li key={g.from + g.to}>between {day(g.from)} and {day(g.to)} (balance off by {money(g.difference)}). Upload the statement that covers it.</li>)}
              </ul>
            </div>
          )}

          {/* upload */}
          <section aria-label="Add statements" className="flex flex-col gap-3">
            <h4 className="text-sm font-semibold text-ink">Add statements</h4>
            <div
              onDragOver={(e) => { e.preventDefault(); setDragging(true) }}
              onDragLeave={() => setDragging(false)}
              onDrop={onDrop}
              className={cn('flex flex-col items-center gap-2 rounded-2xl border-2 border-dashed px-4 py-8 text-center transition',
                dragging ? 'border-accent bg-accent/5' : 'border-border bg-surface/40', working && 'pointer-events-none opacity-60')}
            >
              <UploadCloud className="h-8 w-8 text-accent" aria-hidden="true" />
              <p className="text-sm text-ink">Drag the statement files of <span className="font-semibold">{bank.name}</span> here</p>
              <p className="text-xs text-ink-faint">You can add several files at once, in any order. Lines already stored are not stored twice.</p>
              <Button variant="secondary" icon={<UploadCloud className="h-4 w-4" />} disabled={working} onClick={() => input.current?.click()}>
                {working ? 'Reading…' : 'Choose files'}
              </Button>
              <input ref={input} type="file" multiple accept={ACCEPT} className="sr-only" aria-label={`${bank.name} bank statements`} disabled={working}
                onChange={(e) => { const list = Array.from(e.target.files ?? []); e.target.value = ''; void uploadAll(list) }} />
            </div>

            {files.length > 0 && (
              <div className="flex flex-col gap-2" role="status" aria-live="polite">
                {!working && (
                  <p className="text-sm font-semibold text-ink">
                    {formatIndianNumber(done)} of {formatIndianNumber(files.length)} file{files.length === 1 ? '' : 's'} added{failed > 0 ? `, ${formatIndianNumber(failed)} could not be read` : ''}.
                  </p>
                )}
                <ul className="flex flex-col gap-2">
                  {files.map((f, i) => <FileRow key={`${f.name}-${i}`} file={f} />)}
                </ul>
              </div>
            )}
          </section>

          {/* the uploads */}
          <section aria-label="Uploads" className="flex flex-col gap-3" data-testid={`uploads-${bank.id}`}>
            <h4 className="text-sm font-semibold text-ink">Uploads of this bank</h4>
            {uploads === null ? <p className="text-sm text-ink-faint">Loading…</p> : uploads.length === 0 ? <p className="text-sm text-ink-faint">No uploads yet.</p> : (
              <div className="table-shell">
                <table className="w-full min-w-[760px] text-left text-xs">
                  <thead className="bg-bg-soft text-ink-dim">
                    <tr>
                      <th className="px-3 py-2 font-semibold">File</th>
                      <th className="px-3 py-2 font-semibold">Statement period</th>
                      <th className="px-3 py-2 text-right font-semibold">Lines</th>
                      <th className="px-3 py-2 font-semibold">Uploaded by</th>
                      <th className="px-3 py-2 font-semibold">Uploaded on</th>
                      <th className="relative px-3 py-2"><span className="sr-only">Actions</span></th>
                    </tr>
                  </thead>
                  <tbody>
                    {uploads.map((u) => (
                      <tr key={u.id} className="border-t border-border align-top">
                        <td className="px-3 py-2 font-medium text-ink break-all">
                          {u.filename}
                          {!u.proves && <span className="mt-0.5 flex items-center gap-1 font-normal text-amber-700 dark:text-amber-400"><AlertTriangle className="h-3 w-3" /> did not prove out</span>}
                        </td>
                        <td className="whitespace-nowrap px-3 py-2 text-ink-dim">{day(u.first)} to {day(u.last)}</td>
                        <td className="px-3 py-2 text-right tabular-nums text-ink-dim">
                          {formatIndianNumber(u.lines)}
                          <span className="block text-ink-faint">{formatIndianNumber(u.added_lines)} new{u.already_stored_lines > 0 ? `, ${formatIndianNumber(u.already_stored_lines)} already stored` : ''}</span>
                        </td>
                        <td className="px-3 py-2 text-ink">{u.uploaded_by_name || <span className="text-ink-faint">unknown</span>}</td>
                        <td className="whitespace-nowrap px-3 py-2 text-ink-dim">{formatIndianDate(u.uploaded_at.slice(0, 10))}</td>
                        <td className="whitespace-nowrap px-3 py-2 text-right">
                          <button type="button" className="inline-flex min-h-9 items-center gap-1 rounded-lg px-2 font-semibold text-accent hover:bg-bg-soft"
                            aria-label={`View the lines of ${u.filename}`} onClick={() => setViewing(u)}>
                            <Eye className="h-3.5 w-3.5" /> View
                          </button>
                          {isAdmin && (
                            <button type="button" className="inline-flex min-h-9 items-center gap-1 rounded-lg px-2 text-red-600 hover:bg-bg-soft dark:text-red-400"
                              aria-label={`Forget the upload ${u.filename}`} onClick={() => void forget(u)}>
                              <Trash2 className="h-3.5 w-3.5" /> Forget
                            </button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </GlassCard>
      )}

      {bank && viewing && <StatementLinesModal bank={bank} upload={viewing === 'all' ? null : viewing} onClose={() => setViewing(null)} />}
    </div>
  )
}

function Stat({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="subpanel p-3">
      <p className="text-xs font-semibold text-ink-dim">{label}</p>
      <p className="mt-1 font-mono text-base font-semibold tabular-nums text-ink">{value || '-'}</p>
      {note && <p className="text-xs text-ink-faint">{note}</p>}
    </div>
  )
}

function FileRow({ file }: { file: FileState }) {
  const u = file.upload
  return (
    <li className="subpanel flex items-start gap-3 p-3 text-xs">
      <span className="mt-0.5 shrink-0">
        {file.state === 'done' ? <CheckCircle2 className="h-4 w-4 text-emerald-600 dark:text-emerald-400" />
          : file.state === 'failed' ? <XCircle className="h-4 w-4 text-red-600 dark:text-red-400" />
          : file.state === 'reading' ? <Loader2 className="h-4 w-4 animate-spin text-accent" />
          : <FileText className="h-4 w-4 text-ink-faint" />}
      </span>
      <div className="min-w-0 flex-1 leading-5">
        <p className="font-semibold text-ink break-all">{file.name}</p>
        {file.state === 'waiting' && <p className="text-ink-faint">Waiting…</p>}
        {file.state === 'reading' && <p className="text-ink-dim">Reading…</p>}
        {file.state === 'failed' && <p className="text-red-600 dark:text-red-400">{file.error}</p>}
        {u && (
          <>
            <p className="text-ink-dim">
              {formatIndianNumber(u.lines)} lines, {day(u.first)} to {day(u.last)}: {formatIndianNumber(u.added_lines)} new kept
              {u.already_stored_lines > 0 && `, ${formatIndianNumber(u.already_stored_lines)} already stored`}.
              Opening {money(u.opening)}, credits {money(u.credits)}, debits {money(u.debits)}, closing {money(u.closing)}.
            </p>
            {u.proves
              ? <p className="text-emerald-600 dark:text-emerald-400">Opening + credits − debits = closing: this statement is complete.</p>
              : <p className="text-amber-700 dark:text-amber-400">Opening + credits − debits differs from the closing by {money(u.proof_difference)}: some lines may be missing from the file.</p>}
            {u.warnings.map((w) => <p key={w} className="text-amber-700 dark:text-amber-400">{w}</p>)}
          </>
        )}
      </div>
    </li>
  )
}
