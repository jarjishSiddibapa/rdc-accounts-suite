import { useSyncExternalStore } from 'react'
import { LoadingWord, LogoLoader } from '@/components/LogoLoader'
import { getGlobalLoadingSnapshot, subscribeGlobalLoading } from '@/lib/loading-state'
import { cn } from '@/utils/cn'

/** Loading shows the logo drawing itself with "Loading" under it; what exactly is loading is read out to screen readers. */
export function LoadingNotice({ className, detail, size = 200 }: { className?: string; detail?: string; size?: number }) {
  return (
    <div
      className={cn('flex flex-col items-center justify-center py-8', className)}
      role="status"
      aria-live="polite"
      aria-busy="true"
    >
      <LogoLoader size={size} />
      <LoadingWord className={size < 100 ? 'loading-word-small' : undefined} />
      <span className="sr-only">{detail ?? 'Loading'}</span>
    </div>
  )
}

export function GlobalLoadingIndicator() {
  const active = useSyncExternalStore(
    subscribeGlobalLoading,
    getGlobalLoadingSnapshot,
    getGlobalLoadingSnapshot,
  )

  if (!active) return null

  return (
    <div className="pointer-events-none fixed inset-x-3 bottom-3 z-[100] flex justify-center sm:inset-x-auto sm:right-5 sm:bottom-5">
      <LoadingNotice size={84} className="glass rounded-xl px-4 py-3 shadow-lg" />
    </div>
  )
}
