import { useCallback, useEffect, useRef, useState } from 'react'
import { Pencil, Plus, RotateCcw, Save, Search, Trash2 } from 'lucide-react'
import { Button } from '@/components/Button'
import { GlassCard } from '@/components/GlassCard'
import { Modal } from '@/components/Modal'
import { Pagination } from '@/components/Pagination'
import { del, get, post, put } from '@/lib/api'
import { HoldToConfirmButton } from '@/components/HoldToConfirmButton'
import { BASE, Field, Flash, errorText, type FlashMessage, type Page } from './shared'

interface QueueRow {
  id: number
  location: string
  responsible_person: string
  queue_label: string
  queue_key: string
  sort_order: number
  is_active: boolean
  is_deleted: boolean
}

const emptyQueue: Omit<QueueRow, 'id' | 'is_deleted'> = {
  location: '', responsible_person: '', queue_label: '', queue_key: '', sort_order: 0, is_active: true,
}

const failure = (error: unknown): FlashMessage => ({ ok: false, text: errorText(error, true) })

/** The DMS work queues the tracker reads (administrators only). Every change here is saved at once. */
export function QueuesPanel() {
  const [rows, setRows] = useState<QueueRow[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(25)
  const [search, setSearch] = useState('')
  const [archived, setArchived] = useState(false)
  const [loading, setLoading] = useState(true)
  const [draft, setDraft] = useState(emptyQueue)
  const [editingId, setEditingId] = useState<number | null>(null)
  const [formOpen, setFormOpen] = useState(false)
  const [formMessage, setFormMessage] = useState<FlashMessage>(null)
  const [archiving, setArchiving] = useState<QueueRow | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [message, setMessage] = useState<FlashMessage>(null)
  const latestRequest = useRef(0)

  const load = useCallback(async () => {
    const request = ++latestRequest.current
    const params = new URLSearchParams({ limit: String(pageSize), offset: String((page - 1) * pageSize), archived: String(archived) })
    if (search.trim()) params.set('search', search.trim())
    try {
      const data = await get<Page<QueueRow>>(`${BASE}/mappings?${params}`)
      if (request !== latestRequest.current) return
      // Archiving the last row of the last page leaves that page empty: step back.
      if (data.items.length === 0 && page > 1) { setPage(Math.max(1, Math.ceil(data.total / pageSize))); return }
      setRows(data.items); setTotal(data.total)
    } catch (error) { if (request === latestRequest.current) setMessage(failure(error)) }
    finally { if (request === latestRequest.current) setLoading(false) }
  }, [page, pageSize, search, archived])

  useEffect(() => { void load() }, [load])

  function openForm(row: QueueRow | null) {
    setDraft(row ? { location: row.location, responsible_person: row.responsible_person, queue_label: row.queue_label, queue_key: row.queue_key, sort_order: row.sort_order, is_active: row.is_active } : emptyQueue)
    setEditingId(row?.id ?? null); setFormMessage(null); setFormOpen(true)
  }

  async function save() {
    setBusy('form'); setFormMessage(null)
    try {
      if (editingId) await put(`${BASE}/mappings/${editingId}`, draft)
      else await post(`${BASE}/mappings`, draft)
      setFormOpen(false); setMessage({ ok: true, text: editingId ? 'Work queue updated.' : 'Work queue added.' })
      await load()
    } catch (error) { setFormMessage(failure(error)) }
    finally { setBusy(null) }
  }

  async function restore(row: QueueRow) {
    setBusy(`row-${row.id}`); setMessage(null)
    try { await post(`${BASE}/mappings/${row.id}/restore`); setMessage({ ok: true, text: `"${row.location}" restored.` }); await load() }
    catch (error) { setMessage(failure(error)) }
    finally { setBusy(null) }
  }

  async function archive() {
    if (!archiving) return
    const row = archiving
    setBusy(`row-${row.id}`); setMessage(null)
    try { await del(`${BASE}/mappings/${row.id}`); setArchiving(null); setMessage({ ok: true, text: `"${row.location}" archived.` }); await load() }
    catch (error) { setArchiving(null); setMessage(failure(error)) }
    finally { setBusy(null) }
  }

  return (
    <GlassCard padding="lg" className="flex flex-col gap-4">
      <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-end">
        <div><h2 className="font-display text-xl font-semibold text-ink">Work queues</h2><p className="mt-1 text-sm text-ink-dim">The DMS queues each check reads. Changes here are saved straight away.</p></div>
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
          <div className="relative"><Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-faint" /><input className="field-control w-full pl-9" aria-label="Search work queues" placeholder="Search" value={search} onChange={(event) => { setSearch(event.target.value); setPage(1) }} /></div>
          {!archived && <Button icon={<Plus className="h-4 w-4" />} onClick={() => openForm(null)}>Add queue</Button>}
        </div>
      </div>
      <label className="flex min-h-9 items-center gap-2 text-sm text-ink-dim"><input type="checkbox" className="accent-accent" checked={archived} onChange={(event) => { setArchived(event.target.checked); setPage(1) }} />Show archived queues</label>
      <Flash message={message} />
      <div className="table-shell">
        <table className="w-full min-w-[56rem] text-left text-sm">
          <thead><tr className="border-b border-border text-xs text-ink-faint"><th className="px-3 py-3">Order</th><th className="px-3 py-3">Location</th><th className="px-3 py-3">Responsible person</th><th className="px-3 py-3">DMS work queue</th><th className="px-3 py-3">Active</th><th className="px-3 py-3 text-right">Actions</th></tr></thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.id} className="border-b border-border/60 align-top">
                <td className="px-3 py-3 tabular-nums text-ink-dim">{row.sort_order}</td>
                <td className="px-3 py-3 font-semibold text-ink">{row.location}</td>
                <td className="px-3 py-3 text-ink-dim">{row.responsible_person}</td>
                <td className="max-w-lg break-words px-3 py-3 text-xs leading-5 text-ink-dim"><span className="block">{row.queue_label}</span><span className="text-ink-faint">{row.queue_key}</span></td>
                <td className="px-3 py-3 text-ink-dim">{row.is_active ? 'Yes' : 'Paused'}</td>
                <td className="whitespace-nowrap px-3 py-3 text-right">
                  {row.is_deleted
                    ? <button type="button" className="inline-flex min-h-9 items-center gap-1 rounded-lg px-2 text-xs font-semibold text-emerald-600 hover:bg-emerald-500/10" disabled={busy === `row-${row.id}`} onClick={() => void restore(row)}><RotateCcw className="h-3.5 w-3.5" />Restore</button>
                    : <><button type="button" className="mr-2 inline-flex min-h-9 items-center gap-1 rounded-lg px-2 text-xs font-semibold text-accent hover:bg-accent/10" onClick={() => openForm(row)}><Pencil className="h-3.5 w-3.5" />Edit</button><button type="button" className="inline-flex min-h-9 items-center gap-1 rounded-lg px-2 text-xs font-semibold text-red-500 hover:bg-red-500/10" disabled={busy === `row-${row.id}`} onClick={() => setArchiving(row)}><Trash2 className="h-3.5 w-3.5" />Archive</button></>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {rows.length === 0 && <p className="py-8 text-center text-sm text-ink-faint">{loading ? 'Loading…' : archived ? 'No archived queues.' : 'No work queues match.'}</p>}
      </div>
      <Pagination page={page} pageCount={Math.max(1, Math.ceil(total / pageSize))} pageSize={pageSize} totalItems={total} itemLabel="queues" onPageChange={setPage} onPageSizeChange={(size) => { setPageSize(size); setPage(1) }} />

      <Modal open={formOpen} onClose={() => setFormOpen(false)} title={editingId ? 'Edit work queue' : 'Add work queue'} className="max-w-2xl">
        <div className="flex flex-col gap-4">
          <Flash message={formMessage} />
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Location"><input className="field-control" value={draft.location} onChange={(event) => setDraft({ ...draft, location: event.target.value })} /></Field>
            <Field label="Responsible person"><input className="field-control" value={draft.responsible_person} onChange={(event) => setDraft({ ...draft, responsible_person: event.target.value })} /></Field>
            <Field label="DMS work-queue name"><input className="field-control" value={draft.queue_label} onChange={(event) => setDraft({ ...draft, queue_label: event.target.value })} /></Field>
            <Field label="Queue key (fallback)" hint="Used if the name cannot be matched on the DMS."><input className="field-control" value={draft.queue_key} onChange={(event) => setDraft({ ...draft, queue_key: event.target.value })} /></Field>
            <Field label="Order"><input type="number" min={0} className="field-control" value={draft.sort_order} onChange={(event) => setDraft({ ...draft, sort_order: Number(event.target.value) })} /></Field>
            <label className="flex items-center gap-2 self-end pb-2 text-sm text-ink-dim"><input type="checkbox" className="accent-accent" checked={draft.is_active} onChange={(event) => setDraft({ ...draft, is_active: event.target.checked })} />Active</label>
          </div>
          <div className="mt-2 flex flex-col-reverse gap-3 sm:flex-row sm:justify-end">
            <Button variant="secondary" onClick={() => setFormOpen(false)}>Cancel</Button>
            <Button icon={<Save className="h-4 w-4" />} loading={busy === 'form'} disabled={!draft.location.trim() || !draft.responsible_person.trim() || !draft.queue_label.trim()} onClick={() => void save()}>{editingId ? 'Save changes' : 'Add queue'}</Button>
          </div>
        </div>
      </Modal>

      <Modal open={archiving !== null} onClose={() => setArchiving(null)} title="Archive work queue">
        <p className="mb-6 text-sm text-ink-dim">Archive “{archiving?.location}”? It is left out of every check until restored from “Show archived queues”.</p>
        <div className="flex flex-col-reverse gap-3 sm:flex-row sm:justify-end">
          <Button variant="secondary" onClick={() => setArchiving(null)}>Cancel</Button>
          <HoldToConfirmButton loading={busy === `row-${archiving?.id}`} onConfirm={() => void archive()}>Archive</HoldToConfirmButton>
        </div>
      </Modal>
    </GlassCard>
  )
}
