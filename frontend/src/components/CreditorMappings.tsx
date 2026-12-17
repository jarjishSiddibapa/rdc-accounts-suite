import { useCallback, useEffect, useState } from 'react'
import { ErrorBanner } from '@/components/ErrorBanner'
import { LoadingNotice } from '@/components/LoadingNotice'
import { MappingTable, type MappingColumn, type MappingRow } from '@/components/MappingTable'
import type { MappingFix } from '@/components/ReportMailPanel'
import { ApiError, del, get, post, put } from '@/lib/api'

export interface CreditorMappingConfig {
  key: string
  title: string
  addLabel: string
  columns: MappingColumn[]
  idField: string
  buildBody: (row: MappingRow) => Record<string, unknown>
  /** True for tables where Accounts Incharge should be derived from
   * Location → Incharge instead of typed manually, once that Location is
   * mapped there. */
  deriveInchargeFromLocation?: boolean
}

export const CREDITOR_MAPPING_CONFIGS: CreditorMappingConfig[] = [
  {
    key: 'location-incharge',
    title: 'Location → Incharge',
    addLabel: 'Add location incharge',
    idField: 'location',
    columns: [
      { key: 'location', label: 'Location' },
      { key: 'accounts_incharge', label: 'Accounts Incharge' },
    ],
    buildBody: (row) => ({
      location: row.location ?? '',
      accounts_incharge: row.accounts_incharge ?? '',
    }),
  },
  {
    key: 'site-overrides',
    title: 'Supplier Site',
    addLabel: 'Add site override',
    idField: 'supplier_site',
    columns: [
      { key: 'supplier_site', label: 'Supplier Site' },
      { key: 'location', label: 'Location' },
      { key: 'accounts_incharge', label: 'Accounts Incharge' },
    ],
    buildBody: (row) => ({
      supplier_site: row.supplier_site ?? '',
      location: row.location ?? '',
      accounts_incharge: row.accounts_incharge ?? '',
    }),
    deriveInchargeFromLocation: true,
  },
  {
    key: 'creator',
    title: 'Created-By Mapping',
    addLabel: 'Add creator mapping',
    idField: 'created_by',
    columns: [
      { key: 'created_by', label: 'Created By' },
      { key: 'location', label: 'Location' },
      { key: 'accounts_incharge', label: 'Accounts Incharge' },
    ],
    buildBody: (row) => ({
      created_by: row.created_by ?? '',
      location: row.location ?? '',
      accounts_incharge: row.accounts_incharge ?? '',
    }),
    deriveInchargeFromLocation: true,
  },
]

/** One of the creditors applications' shared mapping tables, read and saved under ``base``. */
export function CreditorMappingSection({ config, base }: { config: CreditorMappingConfig; base: string }) {
  const [rows, setRows] = useState<MappingRow[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [archivedRows, setArchivedRows] = useState<MappingRow[]>([])
  const [archivedLoading, setArchivedLoading] = useState(false)
  const [locationIncharge, setLocationIncharge] = useState<Record<string, string>>({})

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const data = await get<MappingRow[]>(`${base}/mappings/${config.key}`)
      setRows(data)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not load mapping table.')
    } finally {
      setLoading(false)
    }
  }, [base, config.key])

  useEffect(() => {
    void load()
  }, [load])

  useEffect(() => {
    if (!config.deriveInchargeFromLocation) return
    void get<MappingRow[]>(`${base}/mappings/location-incharge`)
      .then((data) => {
        setLocationIncharge(
          Object.fromEntries(data.map((row) => [row.location ?? '', row.accounts_incharge ?? ''])),
        )
      })
      .catch(() => {
        // Non-critical: falls back to manual Accounts Incharge entry.
      })
  }, [base, config.deriveInchargeFromLocation])

  async function handleAdd(row: MappingRow) {
    await post(`${base}/mappings/${config.key}`, config.buildBody(row))
    await load()
  }

  async function handleEdit(index: number, row: MappingRow) {
    const original = rows[index]
    const key = encodeURIComponent(original[config.idField] ?? '')
    await put(`${base}/mappings/${config.key}/${key}`, config.buildBody(row))
    await load()
  }

  async function handleDelete(index: number) {
    const original = rows[index]
    const key = encodeURIComponent(original[config.idField] ?? '')
    await del(`${base}/mappings/${config.key}/${key}`)
    await load()
  }

  async function loadArchived() {
    setArchivedLoading(true)
    try {
      const data = await get<MappingRow[]>(`${base}/mappings/${config.key}/archived`)
      setArchivedRows(data)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not load archived rows.')
    } finally {
      setArchivedLoading(false)
    }
  }

  async function handleRestore(index: number) {
    const original = archivedRows[index]
    const key = encodeURIComponent(original[config.idField] ?? '')
    await post(`${base}/mappings/${config.key}/${key}/restore`)
    await Promise.all([loadArchived(), load()])
  }

  return (
    <div className="flex flex-col gap-3">
      {error && (
        <ErrorBanner>{error}</ErrorBanner>
      )}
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
          archive={{
            rows: archivedRows,
            loading: archivedLoading,
            onOpen: loadArchived,
            onRestore: handleRestore,
          }}
          deriveColumn={
            config.deriveInchargeFromLocation
              ? {
                  targetKey: 'accounts_incharge',
                  sourceKey: 'location',
                  sourceLabel: 'Location',
                  lookup: (location) => locationIncharge[location] || undefined,
                  fallbackHint:
                    "This Location isn’t in Location → Incharge yet - add it there for automatic assignment, or enter an Accounts Incharge here for now.",
                }
              : undefined
          }
        />
      )}
    </div>
  )
}

/** A value found missing while previewing a mail is mapped on the spot, into the shared tables. */
export const CREDITOR_MAIL_FIXES: Record<string, MappingFix> = {
  'Supplier sites with no Location': {
    fieldLabel: 'Location',
    mappingKey: 'site-location',
    suggestionKey: 'location',
    buildBody: (item, value) => ({ supplier_site: item, location: value }),
  },
  'Locations with no Accounts Incharge': {
    fieldLabel: 'Accounts Incharge',
    mappingKey: 'location-incharge',
    suggestionKey: 'accounts_incharge',
    buildBody: (item, value) => ({ location: item, accounts_incharge: value }),
  },
}

export const CREDITOR_UNMAPPED_TEXT = {
  label: 'If a supplier site or location has no mapping',
  send: 'Send anyway (those rows have a blank Location or Accounts Incharge)',
  hold: 'Hold the mail until they are mapped',
}
