import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from 'react'
import { Check, Loader2, Trash2 } from 'lucide-react'
import { cn } from '@/utils/cn'

export const HOLD_MS = 1600
const LEAVE_PADDING = 8

interface Props {
  onConfirm: () => void
  /** What is being deleted, for screen readers and the tooltip, e.g. "Delete the saved list North". */
  label?: string
  /** Button text. Leave out for a round icon-only button. */
  children?: ReactNode
  icon?: ReactNode
  disabled?: boolean
  loading?: boolean
  size?: 'md' | 'sm'
  className?: string
  tabIndex?: number
}

/**
 * A delete button that acts only after being held down, so one stray click never removes anything.
 * Letting go or sliding off cancels. Keyboard: hold Enter or Space.
 */
export function HoldToConfirmButton({ onConfirm, label, children, icon, disabled, loading, size = 'md', className, tabIndex }: Props) {
  const [state, setState] = useState<'idle' | 'holding' | 'confirmed'>('idle')
  const timer = useRef<number | undefined>(undefined)
  const reset = useRef<number | undefined>(undefined)
  const iconOnly = children === undefined
  const blocked = disabled || loading

  const stop = () => {
    window.clearTimeout(timer.current)
    timer.current = undefined
    setState((now) => (now === 'holding' ? 'idle' : now))
  }

  const start = () => {
    if (blocked || timer.current !== undefined || state === 'confirmed') return
    setState('holding')
    timer.current = window.setTimeout(() => {
      timer.current = undefined
      setState('confirmed')
      onConfirm()
      reset.current = window.setTimeout(() => setState('idle'), 1200)
    }, HOLD_MS)
  }

  useEffect(() => () => {
    window.clearTimeout(timer.current)
    window.clearTimeout(reset.current)
  }, [])

  useEffect(() => {
    if (blocked) stop()
  }, [blocked])

  const onPointerDown = (e: PointerEvent<HTMLButtonElement>) => {
    if (e.button !== 0) return
    e.currentTarget.setPointerCapture?.(e.pointerId)
    start()
  }

  const onPointerMove = (e: PointerEvent<HTMLButtonElement>) => {
    if (timer.current === undefined) return
    const box = e.currentTarget.getBoundingClientRect()
    if (
      e.clientX < box.left - LEAVE_PADDING || e.clientX > box.right + LEAVE_PADDING ||
      e.clientY < box.top - LEAVE_PADDING || e.clientY > box.bottom + LEAVE_PADDING
    ) stop()
  }

  const isKey = (e: KeyboardEvent) => e.key === 'Enter' || e.key === ' '

  const shownIcon = loading ? (
    <Loader2 className="h-4 w-4 animate-spin" />
  ) : state === 'confirmed' ? (
    <Check className="h-4 w-4" />
  ) : (
    icon ?? <Trash2 className="h-4 w-4" />
  )
  const face = (
    <>
      {shownIcon}
      {!iconOnly && <span>{children}</span>}
    </>
  )
  const name = label ?? (typeof children === 'string' ? children : 'Delete')

  return (
    <button
      type="button"
      tabIndex={tabIndex}
      disabled={blocked}
      aria-label={iconOnly ? `${name} (press and hold)` : undefined}
      title={`Press and hold to ${name.charAt(0).toLowerCase()}${name.slice(1)}`}
      data-state={state}
      data-hold-to-confirm=""
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={stop}
      onPointerCancel={stop}
      onLostPointerCapture={stop}
      onBlur={stop}
      onContextMenu={(e) => e.preventDefault()}
      onKeyDown={(e) => {
        if (!isKey(e)) return
        e.preventDefault()
        if (!e.repeat) start()
      }}
      onKeyUp={(e) => {
        if (!isKey(e)) return
        e.preventDefault()
        stop()
      }}
      // A screen reader "activate" sends a click with no press or key behind it, so ask in words instead.
      onClick={(e) => {
        if (e.detail === 0 && timer.current === undefined && state === 'idle' && window.confirm(`${name}?`)) onConfirm()
      }}
      className={cn(
        'hold-confirm relative inline-flex shrink-0 touch-none select-none items-center justify-center gap-2 overflow-hidden whitespace-nowrap border border-red-500/45 bg-red-500/10 font-semibold text-red-600 transition-colors hover:bg-red-500/15 focus-visible:outline-2 focus-visible:outline-red-500 disabled:cursor-not-allowed disabled:opacity-50',
        iconOnly
          ? cn('rounded-full', size === 'sm' ? 'h-9 w-9' : 'h-11 w-11')
          : cn('rounded-xl', size === 'sm' ? 'min-h-9 px-3 py-1.5 text-xs' : 'min-h-11 w-full px-5 py-2.5 text-sm sm:w-auto'),
        className,
      )}
    >
      <span className="inline-flex items-center gap-2">{face}</span>
      <span aria-hidden="true" className="hold-confirm-fill absolute inset-0 flex items-center justify-center gap-2 bg-red-600 text-white">
        {face}
      </span>
      <span className="sr-only" aria-live="polite">{state === 'holding' ? 'Keep holding' : state === 'confirmed' ? 'Confirmed' : ''}</span>
    </button>
  )
}
