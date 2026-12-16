import { useCallback, useEffect, useRef, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  FileSpreadsheet,
  Receipt,
  RefreshCw,
  Trash2,
} from 'lucide-react'
import { AppShell } from '@/components/AppShell'
import { GlassCard } from '@/components/GlassCard'
import { Button } from '@/components/Button'
import { ErrorBanner } from '@/components/ErrorBanner'
import { EmailReportCard } from '@/components/EmailReportCard'
import { ErpSource, useErpOptions } from '@/components/ErpSource'
import { FileDropzone } from '@/components/FileDropzone'
import { ProgressPanel, type JobState, type JobStatus } from '@/components/ProgressPanel'
import { MappingTable, type MappingColumn, type MappingRow } from '@/components/MappingTable'
import { CreatableCombobox } from '@/components/CreatableCombobox'
import { Pagination } from '@/components/Pagination'
import { MonthYearPicker } from '@/components/TemporalPicker'
import { LoadingNotice } from '@/components/LoadingNotice'
import { usePagination } from '@/hooks/usePagination'
import { ApiError, apiUrl, del, get, post, postForm, put } from '@/lib/api'
import {
  formatFilenameDate,
  formatIndianDate,
  formatIndianNumber,
  formatReportMonth,
  getIndianDateInputValue,
  getIndianMonthInputValue,
} from '@/lib/regional'
import { segmentClass } from '@/utils/segment'

const BASE = '/tools/rdc-payables'
const APP_NAME = 'Loans & Advance, IOCL, TDS Report Generator'
const FILENAME_PREFIX = 'Loans and Advance, IOCL, TDS, Other'
const INVALID_FILENAME_CHARACTERS = /[<>:"/\\|?*\u0000-\u001f]/

function getDefaultOutputFilename(cutoffPeriod: string): string {
  return `${FILENAME_PREFIX} till ${formatReportMonth(cutoffPeriod)} as on ${formatFilenameDate(getIndianDateInputValue())}`
}

function withXlsxExtension(value: string): string {
  return value.toLowerCase().endsWith('.xlsx') ? value : `${value}.xlsx`
}

// ── report generation ────────────────────────────────────────────────────

interface ProcessResult {
  needs_mapping_fix: boolean
  output_path?: string
  download_filename?: string
  unmapped_vendor_sites: string[]
  /** Regions the report reached that have no Accounts Incharge in Region Incharge. */
  regions_without_incharge?: string[]
  row_count?: number
  raw_row_count: number
  matched_count?: number
  unmatched_count?: number
  transaction_type_counts?: Record<string, number>
  aging_bucket_counts?: Record<string, number>
  log: string[]
  reporting_ref_date?: string | null
}

interface ProcessJobResponse {
  status: JobStatus
  progress: number
  phase: string
  result: ProcessResult | null
  error: string | null
}

async function pollProcessJob(jobId: string): Promise<JobState<ProcessResult>> {
  const job = await get<ProcessJobResponse>(`${BASE}/jobs/${jobId}`)
  return {
    status: job.status,
    progress: (job.progress ?? 0) * 100,
    phase: job.phase,
    result: job.result ?? undefined,
    error: job.error ?? undefined,
  }
}

// ── mapping table configs ────────────────────────────────────────────────

interface MappingConfig {
  key: string
  title: string
  addLabel: string
  columns: MappingColumn[]
  buildKey: (row: MappingRow) => string
  buildBody: (row: MappingRow) => Record<string, unknown>
  /** True for tables where Accounts Incharge should be derived from
   * Region Incharge instead of typed manually, once that Region is mapped. */
  deriveInchargeFromRegion?: boolean
}

function compositeKey(vendor: string, invoice: string): string {
  return encodeURIComponent(`${vendor}|${invoice ?? ''}`)
}

const MAPPING_CONFIGS: MappingConfig[] = [
  {
    key: 'vendor-site-codes',
    title: 'Vendor Site Codes',
    addLabel: 'Add vendor site code',
    columns: [
      { key: 'vendor_site_code', label: 'Vendor Site Code' },
      { key: 'region', label: 'Region' },
      { key: 'accounts_incharge', label: 'Accounts Incharge' },
    ],
    buildKey: (row) => encodeURIComponent(row.vendor_site_code ?? ''),
    buildBody: (row) => ({
      vendor_site_code: row.vendor_site_code ?? '',
      region: row.region ?? '',
      accounts_incharge: row.accounts_incharge || undefined,
    }),
    deriveInchargeFromRegion: true,
  },
  {
    key: 'location-codes',
    title: 'Location Codes',
    addLabel: 'Add location code',
    columns: [
      { key: 'location_code', label: 'Location Code' },
      { key: 'region', label: 'Region' },
      { key: 'accounts_incharge', label: 'Accounts Incharge' },
    ],
    buildKey: (row) => encodeURIComponent(row.location_code ?? ''),
    buildBody: (row) => ({
      location_code: row.location_code ?? '',
      region: row.region ?? '',
      accounts_incharge: row.accounts_incharge || undefined,
    }),
    deriveInchargeFromRegion: true,
  },
  {
    key: 'row-exclusions',
    title: 'Row Exclusions',
    addLabel: 'Add row exclusion',
    columns: [
      { key: 'vendor_number', label: 'Vendor Number' },
      { key: 'invoice_number', label: 'Invoice Number (blank = vendor-wide)' },
    ],
    buildKey: (row) => compositeKey(row.vendor_number ?? '', row.invoice_number ?? ''),
    buildBody: (row) => ({
      vendor_number: row.vendor_number ?? '',
      invoice_number: row.invoice_number || '',
    }),
  },
  {
    key: 'invoice-overrides',
    title: 'Invoice Overrides',
    addLabel: 'Add invoice override',
    columns: [
      { key: 'vendor_number', label: 'Vendor Number' },
      { key: 'invoice_number', label: 'Invoice Number' },
      { key: 'region', label: 'Region' },
      { key: 'accounts_incharge', label: 'Accounts Incharge' },
    ],
    buildKey: (row) => compositeKey(row.vendor_number ?? '', row.invoice_number ?? ''),
    buildBody: (row) => ({
      vendor_number: row.vendor_number ?? '',
      invoice_number: row.invoice_number || '',
      region: row.region ?? '',
      accounts_incharge: row.accounts_incharge || undefined,
    }),
    deriveInchargeFromRegion: true,
  },
  {
    key: 'region-incharge',
    title: 'Region Incharge',
    addLabel: 'Add region incharge',
    columns: [
      { key: 'region', label: 'Region' },
      { key: 'accounts_incharge', label: 'Accounts Incharge' },
    ],
    buildKey: (row) => encodeURIComponent(row.region ?? ''),
    buildBody: (row) => ({
      region: row.region ?? '',
      accounts_incharge: row.accounts_incharge ?? '',
    }),
  },
  {
    key: 'transaction-type-overrides',
    title: 'Transaction Type Overrides',
    addLabel: 'Add transaction type override',
    columns: [
      { key: 'vendor_number', label: 'Vendor Number' },
      { key: 'invoice_number', label: 'Invoice Number' },
      { key: 'transaction_type', label: 'Transaction Type' },
    ],
    buildKey: (row) => compositeKey(row.vendor_number ?? '', row.invoice_number ?? ''),
    buildBody: (row) => ({
      vendor_number: row.vendor_number ?? '',
      invoice_number: row.invoice_number || '',
      transaction_type: row.transaction_type ?? '',
    }),
  },
]

function MappingSection({ config }: { config: MappingConfig }) {
  const [rows, setRows] = useState<MappingRow[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [regionIncharge, setRegionIncharge] = useState<Record<string, string>>({})

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const data = await get<MappingRow[]>(`${BASE}/${config.key}`)
      setRows(data)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not load mapping table.')
    } finally {
      setLoading(false)
    }
  }, [config.key])

  useEffect(() => {
    void load()
  }, [load])

  useEffect(() => {
    if (!config.deriveInchargeFromRegion) return
    void get<MappingRow[]>(`${BASE}/region-incharge`)
      .then((data) => {
        setRegionIncharge(
          Object.fromEntries(data.map((row) => [row.region ?? '', row.accounts_incharge ?? ''])),
        )
      })
      .catch(() => {
        // Non-critical: falls back to manual Accounts Incharge entry.
      })
  }, [config.deriveInchargeFromRegion])

  async function handleAdd(row: MappingRow) {
    await post(`${BASE}/${config.key}`, config.buildBody(row))
    await load()
  }

  async function handleEdit(index: number, row: MappingRow) {
    const original = rows[index]
    await put(`${BASE}/${config.key}/${config.buildKey(original)}`, config.buildBody(row))
    await load()
  }

  async function handleDelete(index: number) {
    const original = rows[index]
    await del(`${BASE}/${config.key}/${config.buildKey(original)}`)
    await load()
  }

  return (
    <div className="flex flex-col gap-3">
      {error && <ErrorBanner>{error}</ErrorBanner>}
      {loading ? (
        <LoadingNotice />
      ) : (
        <MappingTable
          title={config.title}
          addLabel={config.addLabel}
          columns={config.columns}
          rows={rows}
          onAdd={handleAdd}
          onEdit={handleEdit}
          onDelete={handleDelete}
          deriveColumn={
            config.deriveInchargeFromRegion
              ? {
                  targetKey: 'accounts_incharge',
                  sourceKey: 'region',
                  sourceLabel: 'Region',
                  lookup: (region) => regionIncharge[region] || undefined,
                  fallbackHint:
                    "This Region isn’t in Region Incharge yet - add it there for automatic assignment, or enter an Accounts Incharge here for now.",
                }
              : undefined
          }
        />
      )}
    </div>
  )
}

// ── page ──────────────────────────────────────────────────────────────────

export default function RdcPayables() {
  const [file, setFile] = useState<File | null>(null)
  const erp = useErpOptions(BASE)
  const [erpBusy, setErpBusy] = useState(false)
  const [erpFile, setErpFile] = useState<File | null>(null)   // what the last ERP fetch gave
  const [cutoffPeriod, setCutoffPeriod] = useState(getIndianMonthInputValue)
  const [outputFilename, setOutputFilename] = useState(() =>
    getDefaultOutputFilename(getIndianMonthInputValue()),
  )
  const [filenameEdited, setFilenameEdited] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [jobId, setJobId] = useState<string | null>(null)
  const [result, setResult] = useState<ProcessResult | null>(null)
  const [processError, setProcessError] = useState<string | null>(null)
  const [activityLog, setActivityLog] = useState<string[]>([])
  const autoDownload = useRef(false)   // "Download anyway": save the report as soon as it is written

  const [fixForms, setFixForms] = useState<Record<string, { region: string; accounts_incharge: string }>>({})
  const [fixedSites, setFixedSites] = useState<Record<string, boolean>>({})
  const [fixingSite, setFixingSite] = useState<string | null>(null)
  const [regionFixForms, setRegionFixForms] = useState<Record<string, string>>({})
  const [fixedRegions, setFixedRegions] = useState<Record<string, boolean>>({})
  const [fixingRegion, setFixingRegion] = useState<string | null>(null)

  const [knownRegions, setKnownRegions] = useState<string[]>([])
  const [knownIncharges, setKnownIncharges] = useState<string[]>([])
  const [regionIncharge, setRegionIncharge] = useState<Record<string, string>>({})

  const [activeMappingTab, setActiveMappingTab] = useState(0)

  useEffect(() => {
    void Promise.all([
      get<MappingRow[]>(`${BASE}/region-incharge`),
      get<MappingRow[]>(`${BASE}/vendor-site-codes`),
      get<MappingRow[]>(`${BASE}/location-codes`),
      get<MappingRow[]>(`${BASE}/invoice-overrides`),
    ])
      .then(([regionIncharges, ...tables]) => {
        const rows = [regionIncharges, ...tables].flat()
        setKnownRegions([...new Set(rows.map((row) => row.region).filter(Boolean))])
        setKnownIncharges([...new Set(rows.map((row) => row.accounts_incharge).filter(Boolean))])
        setRegionIncharge(
          Object.fromEntries(regionIncharges.map((row) => [row.region ?? '', row.accounts_incharge ?? ''])),
        )
      })
      .catch(() => {
        // Non-critical: the mapping inputs still accept new free-text values.
      })
  }, [])

  async function handleGenerate(allowUnmapped = false) {
    if (!file) return
    const [cutoffYear, cutoffMonth] = cutoffPeriod.split('-').map(Number)
    if (!cutoffYear || cutoffMonth < 1 || cutoffMonth > 12) {
      setProcessError('Choose a valid cutoff month and year.')
      return
    }
    const currentFilename = (
      filenameEdited ? outputFilename : getDefaultOutputFilename(cutoffPeriod)
    ).trim()
    if (
      !currentFilename ||
      currentFilename.length > 180 ||
      currentFilename.endsWith('.') ||
      INVALID_FILENAME_CHARACTERS.test(currentFilename)
    ) {
      setProcessError('Enter a valid filename of 180 characters or fewer. Do not use < > : " / \\ | ? *.')
      return
    }
    setOutputFilename(currentFilename)
    autoDownload.current = allowUnmapped
    setSubmitting(true)
    setProcessError(null)
    setResult(null)
    setJobId(null)
    setFixedSites({})
    setFixForms({})
    setFixedRegions({})
    setRegionFixForms({})
    setActivityLog([`[INFO] Queuing ${file.name} for processing...`])
    try {
      const formData = new FormData()
      formData.append('file', file)
      formData.append('cutoff_year', String(cutoffYear))
      formData.append('cutoff_month', String(cutoffMonth))
      formData.append('output_filename', currentFilename)
      if (allowUnmapped) formData.append('allow_unmapped', 'true')
      const res = await postForm<{ job_id: string }>(`${BASE}/process`, formData)
      setJobId(res.job_id)
      // submitting stays true until the background job itself settles
      // (see ProgressPanel's onDone/onError below) - the request returning
      // just means the job was queued, not that it's finished.
    } catch (err) {
      const message = err instanceof ApiError ? err.message : 'Could not start report generation.'
      setProcessError(message)
      setActivityLog((previous) => [...previous, `[ERR] ${message}`])
      setSubmitting(false)
    }
  }

  function handleDownloadReport() {
    if (!jobId) return
    const currentFilename = outputFilename.trim()
    if (
      !currentFilename ||
      currentFilename.length > 180 ||
      currentFilename.endsWith('.') ||
      INVALID_FILENAME_CHARACTERS.test(currentFilename)
    ) {
      setProcessError('Enter a valid filename of 180 characters or fewer. Do not use < > : " / \\ | ? *.')
      return
    }
    const a = document.createElement('a')
    const query = new URLSearchParams({ filename: currentFilename })
    a.href = apiUrl(`${BASE}/download/${jobId}?${query.toString()}`)
    a.download = withXlsxExtension(currentFilename)
    document.body.appendChild(a)
    a.click()
    a.remove()
  }

  async function handleFixSite(site: string) {
    const form = fixForms[site]
    if (!form?.region?.trim()) return
    setFixingSite(site)
    setProcessError(null)
    try {
      await post(`${BASE}/mappings/fix`, {
        vendor_site_code: site,
        region: form.region.trim(),
        accounts_incharge: form.accounts_incharge?.trim() || undefined,
      })
      setFixedSites((prev) => ({ ...prev, [site]: true }))
    } catch (err) {
      setProcessError(err instanceof ApiError ? err.message : 'Could not save mapping fix.')
    } finally {
      setFixingSite(null)
    }
  }

  async function handleFixRegion(region: string) {
    const incharge = regionFixForms[region]?.trim()
    if (!incharge) return
    setFixingRegion(region)
    setProcessError(null)
    try {
      await post(`${BASE}/region-incharge`, { region, accounts_incharge: incharge })
      setFixedRegions((prev) => ({ ...prev, [region]: true }))
      setRegionIncharge((prev) => ({ ...prev, [region]: incharge }))
    } catch (err) {
      setProcessError(err instanceof ApiError ? err.message : 'Could not save the Region Incharge.')
    } finally {
      setFixingRegion(null)
    }
  }

  const unmappedSites = result?.unmapped_vendor_sites ?? []
  const regionsWithoutIncharge = result?.regions_without_incharge ?? []
  const allFixed =
    unmappedSites.length + regionsWithoutIncharge.length > 0 &&
    unmappedSites.every((s) => fixedSites[s]) &&
    regionsWithoutIncharge.every((r) => fixedRegions[r])
  const unmappedPagination = usePagination(unmappedSites, 10, jobId)

  return (
    <AppShell title={APP_NAME}>
      <div className="flex flex-col gap-6">
        {/* ── Report generation ──────────────────────────────────────── */}
        <GlassCard padding="lg" className="flex flex-col gap-6">
          <div className="flex items-center gap-4">
            <span className="icon-tile grid h-12 w-12 place-items-center rounded-xl">
              <Receipt className="h-5 w-5" />
            </span>
            <div>
              <p className="text-sm font-semibold text-accent">Loans and advances reporting</p>
              <h2 className="mt-1.5 font-display text-xl font-semibold tracking-[-0.025em] text-ink">Generate the consolidated report</h2>
              <p className="mt-1 text-sm leading-6 text-ink-dim">
                Fetch the payables from the ERP or upload its export, choose the GL cutoff period, and confirm the
                output filename.
              </p>
            </div>
          </div>

          {erp && (
            <ErpSource
              base={BASE}
              options={erp}
              kinds={['payables']}
              actionLabel="Fetch from the ERP"
              onFiles={(_, files) => {
                setFile(files[0] ?? null)
                setErpFile(files[0] ?? null)
              }}
              onBusyChange={setErpBusy}
              loaded={file && file === erpFile ? ['payables'] : []}
              disabled={submitting}
            />
          )}

          <FileDropzone
            accept=".xls,.xlsx,.htm,.html"
            label="Drag & drop the ERP export here, or click to browse"
            files={file ? [file] : []}
            onFilesSelected={(f) => setFile(f[0] ?? null)}
            onRemove={() => setFile(null)}
            disabled={erpBusy}
          />

          <div className="flex flex-col items-stretch gap-4 sm:flex-row sm:flex-wrap sm:items-end">
            <label className="flex w-full flex-col gap-1.5 text-sm sm:w-64">
              <span className="font-medium text-ink-dim">GL cutoff month and year</span>
              <MonthYearPicker
                value={cutoffPeriod}
                onValueChange={(value) => {
                  setCutoffPeriod(value)
                  if (!filenameEdited) setOutputFilename(getDefaultOutputFilename(value))
                }}
                aria-label="GL cutoff month and year"
              />
              {/* Matches the Output filename field's helper-text line so both
                  controls sit level - without it, sm:items-end bottom-aligns
                  this shorter field's whole block, pushing its label/picker
                  down relative to the filename field's label/input. */}
              <span aria-hidden="true" className="invisible text-xs leading-5">
                Based on the selected month and today’s date. You can edit it; .xlsx is added automatically.
              </span>
            </label>
            <label className="flex min-w-0 flex-1 flex-col gap-1.5 text-sm sm:min-w-80">
              <span className="font-medium text-ink-dim">Output filename</span>
              <input
                className="field-control w-full"
                type="text"
                value={outputFilename}
                maxLength={180}
                onChange={(event) => {
                  setOutputFilename(event.target.value)
                  setFilenameEdited(true)
                }}
                aria-describedby="rdc-payables-filename-help"
              />
              <span id="rdc-payables-filename-help" className="text-xs leading-5 text-ink-faint">
                Based on the selected month and today’s date. You can edit it; .xlsx is added automatically.
              </span>
            </label>
          </div>

          <div className="flex justify-stretch sm:justify-end">
            <Button
              onClick={() => void handleGenerate()}
              loading={submitting}
              disabled={
                !file ||
                erpBusy ||
                !/^\d{4}-(0[1-9]|1[0-2])$/.test(cutoffPeriod) ||
                !outputFilename.trim()
              }
            >
              Generate report
            </Button>
          </div>

          {processError && <ErrorBanner>{processError}</ErrorBanner>}

          {jobId && (
            <ProgressPanel
              jobId={jobId}
              poller={pollProcessJob}
              onDone={(res) => {
                setResult(res ?? null)
                if (res?.log) setActivityLog(res.log)
                setSubmitting(false)
                if (autoDownload.current && res && !res.needs_mapping_fix) handleDownloadReport()
                autoDownload.current = false
              }}
              onError={(error) => {
                setProcessError(error)
                setActivityLog((previous) => [...previous, `[ERR] ${error}`])
                setSubmitting(false)
              }}
              onCancel={() => post(`${BASE}/jobs/${jobId}/cancel`)}
            />
          )}

          {result && (
            <div className="subpanel flex flex-col gap-4 p-4">
              {!result.needs_mapping_fix && (
                <>
                  <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
                    {[
                      ['Rows parsed', result.raw_row_count, 'text-ink'],
                      ['Output rows', result.row_count, 'text-accent'],
                      ['Vendor matched', result.matched_count, 'text-emerald-500'],
                      ['Unmatched', result.unmatched_count, 'text-amber-500'],
                    ].map(([label, value, color]) => (
                      <div key={String(label)} className="rounded-xl border border-stroke/70 bg-surface/55 px-4 py-3">
                        <span className="text-xs font-medium text-ink-faint">{label}</span>
                        <p className={`mt-1 font-display text-2xl font-semibold ${color}`}>
                          {formatIndianNumber(Number(value))}
                        </p>
                      </div>
                    ))}
                  </div>
                  <div className="flex flex-wrap items-center gap-3 text-sm">
                    <div className="mr-auto">
                      <span className="text-ink-faint">Reporting reference date</span>
                      <p className="text-ink">
                        {result.reporting_ref_date ? formatIndianDate(result.reporting_ref_date) : 'Not available'}
                      </p>
                    </div>
                    <Button
                      icon={<FileSpreadsheet className="h-4 w-4" />}
                      onClick={handleDownloadReport}
                    >
                      Save / download report
                    </Button>
                  </div>
                </>
              )}

              {(unmappedSites.length > 0 || regionsWithoutIncharge.length > 0) && (
                <div className="flex flex-col gap-3 rounded-xl border border-amber-500/30 bg-amber-500/10 p-4">
                  <div className="flex items-center gap-2 text-amber-600">
                    <AlertTriangle className="h-4 w-4" />
                    <h4 className="font-display text-sm font-semibold">
                      Missing mappings
                    </h4>
                  </div>
                  {unmappedSites.length > 0 && (
                  <>
                  <span className="text-xs font-bold tracking-[0.08em] text-amber-600 uppercase">
                    Vendor Site Not Mapped ({formatIndianNumber(unmappedSites.length)})
                  </span>
                  <p className="text-sm text-ink-dim">
                    Assign a Region for each. Accounts Incharge is filled in automatically once
                    that Region is in Region Incharge - otherwise you can enter one manually.
                    Missing a few? Use Download anyway: the report is written now and those
                    vendor sites keep a blank Region.
                  </p>
                  <div className="flex flex-col gap-2">
                    {unmappedPagination.pagedItems.map((site) => {
                      const form = fixForms[site] ?? { region: '', accounts_incharge: '' }
                      const fixed = Boolean(fixedSites[site])
                      const derivedIncharge = regionIncharge[form.region.trim()] || ''
                      return (
                        <div
                          key={site}
                          className="subpanel flex flex-col items-stretch gap-2 px-3 py-3 sm:flex-row sm:flex-wrap sm:items-center sm:py-2"
                        >
                          <span className="min-w-0 flex-1 truncate text-sm font-medium text-ink sm:min-w-[10rem]">
                            {site}
                          </span>
                          <CreatableCombobox
                            placeholder="Region"
                            value={form.region}
                            options={knownRegions}
                            disabled={fixed}
                            onChange={(value) =>
                              setFixForms((prev) => ({
                                ...prev,
                                [site]: { ...form, region: value },
                              }))
                            }
                            ariaLabel={`Region for vendor site ${site}`}
                            suggestionLabel="Existing regions"
                            className="w-full sm:w-48"
                          />
                          {derivedIncharge ? (
                            <span className="field-control flex w-full items-center bg-bg-soft/60 text-sm text-ink-dim sm:w-64">
                              {derivedIncharge}
                            </span>
                          ) : (
                            <CreatableCombobox
                              placeholder="Accounts Incharge (optional)"
                              value={form.accounts_incharge}
                              options={knownIncharges}
                              disabled={fixed}
                              onChange={(value) =>
                                setFixForms((prev) => ({
                                  ...prev,
                                  [site]: { ...form, accounts_incharge: value },
                                }))
                              }
                              ariaLabel={`Accounts Incharge for vendor site ${site}`}
                              suggestionLabel="Existing incharges"
                              className="w-full sm:w-64"
                            />
                          )}
                          {fixed ? (
                            <span className="inline-flex items-center gap-1 text-sm text-emerald-500">
                              <CheckCircle2 className="h-4 w-4" /> Saved
                            </span>
                          ) : (
                            <Button
                              variant="secondary"
                              loading={fixingSite === site}
                              disabled={!form.region.trim()}
                              onClick={() => void handleFixSite(site)}
                            >
                              Fix
                            </Button>
                          )}
                        </div>
                      )
                    })}
                  </div>
                  <Pagination
                    page={unmappedPagination.page}
                    pageCount={unmappedPagination.pageCount}
                    pageSize={unmappedPagination.pageSize}
                    totalItems={unmappedPagination.totalItems}
                    itemLabel="unmapped sites"
                    onPageChange={unmappedPagination.setPage}
                    onPageSizeChange={unmappedPagination.setPageSize}
                  />
                  </>
                  )}
                  {regionsWithoutIncharge.length > 0 && (
                    <div className="flex flex-col gap-2">
                      <span className="text-xs font-bold tracking-[0.08em] text-amber-600 uppercase">
                        Region Not Mapped ({formatIndianNumber(regionsWithoutIncharge.length)})
                      </span>
                      <p className="text-sm text-ink-dim">
                        These regions have no Accounts Incharge in Region Incharge, so their rows would
                        have a blank Accounts Incharge. Enter one for each; it is saved to Region Incharge.
                      </p>
                      {regionsWithoutIncharge.map((region) => {
                        const fixed = Boolean(fixedRegions[region])
                        return (
                          <div
                            key={region}
                            className="subpanel flex flex-col items-stretch gap-2 px-3 py-3 sm:flex-row sm:flex-wrap sm:items-center sm:py-2"
                          >
                            <span className="min-w-0 flex-1 truncate text-sm font-medium text-ink sm:min-w-[10rem]">
                              {region}
                            </span>
                            <CreatableCombobox
                              placeholder="Accounts Incharge"
                              value={regionFixForms[region] ?? ''}
                              options={knownIncharges}
                              disabled={fixed}
                              onChange={(value) => setRegionFixForms((prev) => ({ ...prev, [region]: value }))}
                              ariaLabel={`Accounts Incharge for region ${region}`}
                              suggestionLabel="Existing incharges"
                              className="w-full sm:w-64"
                            />
                            {fixed ? (
                              <span className="inline-flex items-center gap-1 text-sm text-emerald-500">
                                <CheckCircle2 className="h-4 w-4" /> Saved
                              </span>
                            ) : (
                              <Button
                                variant="secondary"
                                loading={fixingRegion === region}
                                disabled={!regionFixForms[region]?.trim()}
                                onClick={() => void handleFixRegion(region)}
                              >
                                Fix
                              </Button>
                            )}
                          </div>
                        )
                      })}
                    </div>
                  )}
                  <div className="flex flex-col-reverse gap-3 sm:flex-row sm:justify-end">
                    <Button
                      variant="secondary"
                      icon={<Download className="h-4 w-4" />}
                      loading={submitting}
                      onClick={() => void handleGenerate(true)}
                    >
                      Download anyway
                    </Button>
                    <Button
                      variant="primary"
                      icon={<RefreshCw className="h-4 w-4" />}
                      disabled={!allFixed}
                      onClick={() => void handleGenerate()}
                    >
                      Generate report
                    </Button>
                  </div>
                </div>
              )}
            </div>
          )}

          {activityLog.length > 0 && (
            <div className="overflow-hidden rounded-2xl border border-stroke/70 bg-slate-950 shadow-inner">
              <div className="flex items-center justify-between border-b border-white/10 px-4 py-2.5">
                <div className="flex items-center gap-2 text-sm font-semibold text-slate-200">
                  <span className="h-2 w-2 rounded-full bg-emerald-400" />
                  Processing log
                </div>
                <button
                  type="button"
                  onClick={() => setActivityLog([])}
                  className="inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium text-slate-400 transition hover:bg-white/10 hover:text-white"
                >
                  <Trash2 className="h-3.5 w-3.5" /> Clear log
                </button>
              </div>
              <pre className="max-h-72 overflow-auto whitespace-pre-wrap px-4 py-3 font-mono text-xs leading-6 text-slate-300">
                {activityLog.join('\n')}
              </pre>
            </div>
          )}
        </GlassCard>

        {jobId && result && !result.needs_mapping_fix && (
          <EmailReportCard baseUrl={BASE} jobId={jobId} reportName="Loans & Advance, IOCL, TDS Report" />
        )}

        {/* ── Mapping tables ─────────────────────────────────────────── */}
        <GlassCard padding="lg" className="flex flex-col gap-5">
          <div>
            <h2 className="font-display text-lg font-semibold text-ink">Mapping tables</h2>
            <p className="text-sm text-ink-dim">
              The Vendor Site Codes and the Region Incharge are one set with the Unaccounted, Pending MRN and PO reports:
              an entry saved in either application counts in both.
            </p>
          </div>

          <div className="segmented-control">
            {MAPPING_CONFIGS.map((cfg, i) => (
              <button
                key={cfg.key}
                onClick={() => setActiveMappingTab(i)}
                className={segmentClass(activeMappingTab === i)}
              >
                {cfg.title}
              </button>
            ))}
          </div>

          <MappingSection key={activeMappingTab} config={MAPPING_CONFIGS[activeMappingTab]} />
        </GlassCard>
      </div>
    </AppShell>
  )
}
