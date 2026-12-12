import { useCallback, useId, useRef, useState, type DragEvent } from 'react'
import { UploadCloud, FileText, X } from 'lucide-react'
import { motion } from 'motion/react'
import { useMagnet } from '@/hooks/useMagnet'
import { LogoLoader } from '@/components/LogoLoader'
import { cn } from '@/utils/cn'
import { formatIndianNumber } from '@/lib/regional'
import { Pagination } from '@/components/Pagination'
import { usePagination } from '@/hooks/usePagination'
import { ErrorBanner } from '@/components/ErrorBanner'

interface FileDropzoneProps {
  onFilesSelected: (files: File[]) => void
  multiple?: boolean
  accept?: string
  label?: string
  hint?: string
  className?: string
  files?: File[]
  onRemove?: (index: number) => void
  /** A slim one-line area, for a page where choosing the file is one small step. */
  compact?: boolean
  disabled?: boolean
  /** Shown while the chosen file is being read. */
  busy?: boolean
  inputLabel?: string
  /** False where the page itself says, file by file, what it could not take. */
  checkTypes?: boolean
}

export function FileDropzone({
  onFilesSelected,
  multiple = false,
  accept,
  label = 'Drag & drop a file here, or click to browse',
  hint,
  className,
  files,
  onRemove,
  compact = false,
  disabled = false,
  busy = false,
  inputLabel,
  checkTypes = true,
}: FileDropzoneProps) {
  const inputId = useId()
  const inputRef = useRef<HTMLInputElement>(null)
  const [isDragging, setIsDragging] = useState(false)
  const [fileTypeError, setFileTypeError] = useState<string | null>(null)
  const { ref: magnetRef, near, style: magnetStyle } = useMagnet()
  const blocked = disabled || busy
  const filePagination = usePagination(
    (files ?? []).map((file, index) => ({ file, originalIndex: index })),
    5,
  )

  const handleFiles = useCallback(
    (fileList: FileList | null) => {
      if (blocked || !fileList || fileList.length === 0) return
      const arr = Array.from(fileList)
      // The native "accept" attribute is only enforced by the browser's file
      // picker, not on drag-and-drop, so re-check the dropped file's
      // extension ourselves and surface a message instead of silently
      // accepting a file the backend will later reject.
      const acceptedExtensions = accept && checkTypes
        ? accept
            .split(',')
            .map((entry) => entry.trim().toLowerCase())
            .filter((entry) => entry.startsWith('.'))
        : []
      const isAcceptedFile = (file: File) =>
        acceptedExtensions.length === 0 ||
        acceptedExtensions.some((ext) => file.name.toLowerCase().endsWith(ext))
      const rejectedFile = arr.find((file) => !isAcceptedFile(file))
      if (rejectedFile) {
        const extensionList =
          acceptedExtensions.length <= 1
            ? acceptedExtensions[0]
            : `${acceptedExtensions.slice(0, -1).join(', ')} or ${acceptedExtensions[acceptedExtensions.length - 1]}`
        setFileTypeError(
          acceptedExtensions.length > 4
            ? `"${rejectedFile.name}" is not a supported file type. Please upload one of: ${extensionList}.`
            : `Please upload a ${extensionList} file.`,
        )
        return
      }
      setFileTypeError(null)
      onFilesSelected(multiple ? arr : [arr[0]])
    },
    [accept, blocked, checkTypes, multiple, onFilesSelected],
  )

  const onDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault()
    setIsDragging(false)
    handleFiles(e.dataTransfer.files)
  }

  if (!multiple && files && files.length === 1) {
    const file = files[0]
    return (
      <div className={cn('flex flex-col gap-3', className)}>
        <div className="subpanel flex items-center gap-3 px-3.5 py-2.5 text-sm" onDragOver={(e) => e.preventDefault()} onDrop={onDrop}>
          <FileText className="h-4 w-4 shrink-0 text-accent" />
          <span className="min-w-0 flex-1 truncate text-ink">{file.name}</span>
          <span className="hidden shrink-0 text-xs text-ink-faint sm:inline">
            {formatIndianNumber(Math.round(file.size / 1024))} KB
          </span>
          <button
            type="button"
            onClick={() => inputRef.current?.click()}
            className="shrink-0 rounded-full px-3 py-1.5 text-xs font-semibold text-accent transition hover:bg-accent/10"
          >
            Change file
          </button>
          {onRemove && (
            <button
              type="button"
              onClick={() => onRemove(0)}
              aria-label={`Remove ${file.name}`}
              className="grid h-11 w-11 shrink-0 place-items-center rounded-full text-ink-faint transition hover:bg-bg-soft hover:text-ink sm:h-9 sm:w-9"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </div>
        <input
          ref={inputRef}
          type="file"
          accept={accept}
          aria-label={inputLabel}
            onClick={(e) => e.stopPropagation()}
            onChange={(e) => {
              handleFiles(e.target.files)
              e.target.value = '' // so the same file can be chosen again
            }}
          className="hidden"
        />
      </div>
    )
  }

  const hasFiles = !!files && files.length > 0

  return (
    <div className={cn('flex flex-col gap-3', className)}>
      {hasFiles ? (
        <motion.div
          ref={magnetRef}
          style={magnetStyle}
          animate={{ scale: isDragging ? 1.025 : near ? 1.01 : 1 }}
          data-near={near || isDragging}
          role="button"
          tabIndex={blocked ? -1 : 0}
          aria-disabled={blocked || undefined}
          onClick={() => !blocked && inputRef.current?.click()}
          onKeyDown={(e) => {
            if (!blocked && (e.key === 'Enter' || e.key === ' ')) {
              e.preventDefault()
              inputRef.current?.click()
            }
          }}
          onDragOver={(e) => {
            e.preventDefault()
            setIsDragging(true)
          }}
          onDragLeave={() => setIsDragging(false)}
          onDrop={onDrop}
          className={cn(
            'drop-glow subpanel relative flex cursor-pointer items-center justify-center gap-2 border-dashed px-3.5 py-2.5 text-sm font-semibold text-accent transition-[border-color,background-color]',
            blocked && 'pointer-events-none opacity-50',
            isDragging ? 'border-accent bg-accent/8' : 'hover:bg-accent/5',
          )}
        >
          {busy ? <LogoLoader size={52} /> : <UploadCloud className="h-4 w-4" />}
          {busy ? 'Reading the file…' : 'Add another file'}
          <input
            id={inputId}
            ref={inputRef}
            type="file"
            accept={accept}
            multiple={multiple}
            aria-label={inputLabel}
            onClick={(e) => e.stopPropagation()}
            onChange={(e) => {
              handleFiles(e.target.files)
              e.target.value = '' // so the same file can be chosen again
            }}
            className="hidden"
          />
        </motion.div>
      ) : (
        <motion.div
          ref={magnetRef}
          style={magnetStyle}
          animate={{ scale: isDragging ? 1.025 : near ? 1.01 : 1 }}
          data-near={near || isDragging}
          role="button"
          tabIndex={blocked ? -1 : 0}
          aria-disabled={blocked || undefined}
          onClick={() => !blocked && inputRef.current?.click()}
          onKeyDown={(e) => {
            if (!blocked && (e.key === 'Enter' || e.key === ' ')) {
              e.preventDefault()
              inputRef.current?.click()
            }
          }}
          onDragOver={(e) => {
            e.preventDefault()
            setIsDragging(true)
          }}
          onDragLeave={() => setIsDragging(false)}
          onDrop={onDrop}
          className={cn(
            'drop-glow group relative flex cursor-pointer overflow-hidden rounded-2xl border border-dashed border-border text-center transition-[border-color,background-color,box-shadow] duration-300',
            compact
              ? 'min-h-16 flex-row items-center justify-center gap-3 px-4 py-3'
              : 'min-h-40 flex-col items-center justify-center gap-2 px-4 py-7 sm:min-h-0 sm:px-6 sm:py-11',
            isDragging || near
              ? 'border-accent bg-accent/8 shadow-[0_18px_45px_-24px_color-mix(in_oklab,var(--color-accent)_70%,transparent)]'
              : 'bg-surface/35 hover:border-accent/50 hover:bg-surface/60 hover:shadow-[0_18px_45px_-30px_rgba(var(--shadow-rgb),0.55)]',
            blocked && 'pointer-events-none opacity-60',
          )}
        >
          {busy ? (
            <LogoLoader size={compact ? 64 : 120} />
          ) : (
            <span className={cn('icon-tile relative grid shrink-0 place-items-center rounded-2xl transition-transform duration-300 group-hover:-translate-y-0.5 group-hover:scale-105', compact ? 'h-9 w-9' : 'h-12 w-12')}>
              <UploadCloud className={compact ? 'h-5 w-5' : 'h-6 w-6'} />
            </span>
          )}
          <span className={cn('relative flex min-w-0 flex-col', compact ? 'items-start text-left' : 'items-center')}>
            <span className={cn('text-sm font-semibold text-ink', !compact && 'mt-1')}>{busy ? 'Reading the file…' : label}</span>
            {hint && <span className="text-xs text-ink-faint">{hint}</span>}
          </span>
          <input
            id={inputId}
            ref={inputRef}
            type="file"
            accept={accept}
            multiple={multiple}
            aria-label={inputLabel}
            onClick={(e) => e.stopPropagation()}
            onChange={(e) => {
              handleFiles(e.target.files)
              e.target.value = '' // so the same file can be chosen again
            }}
            className="hidden"
          />
        </motion.div>
      )}

      {fileTypeError && <ErrorBanner>{fileTypeError}</ErrorBanner>}

      {files && files.length > 0 && (
        <div className="flex flex-col gap-3">
          <ul className="flex flex-col gap-2">
            {filePagination.pagedItems.map(({ file, originalIndex }) => (
              <li
                key={`${file.name}-${originalIndex}`}
                className="subpanel flex items-center gap-3 px-3.5 py-2.5 text-sm"
              >
                <FileText className="h-4 w-4 shrink-0 text-accent" />
                <span className="min-w-0 flex-1 truncate text-ink">{file.name}</span>
                <span className="hidden shrink-0 text-xs text-ink-faint sm:inline">
                  {formatIndianNumber(Math.round(file.size / 1024))} KB
                </span>
                {onRemove && (
                  <button
                    type="button"
                    onClick={() => onRemove(originalIndex)}
                    aria-label={`Remove ${file.name}`}
                  className="grid h-11 w-11 shrink-0 place-items-center rounded-full text-ink-faint transition hover:bg-bg-soft hover:text-ink sm:h-9 sm:w-9"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                )}
              </li>
            ))}
          </ul>
          <Pagination
            page={filePagination.page}
            pageCount={filePagination.pageCount}
            pageSize={filePagination.pageSize}
            totalItems={filePagination.totalItems}
            pageSizeOptions={[5, 10, 25]}
            itemLabel="files"
            onPageChange={filePagination.setPage}
            onPageSizeChange={filePagination.setPageSize}
          />
        </div>
      )}
    </div>
  )
}
