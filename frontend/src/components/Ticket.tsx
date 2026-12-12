import type { PointerEvent, ReactNode } from 'react'
import { cn } from '@/utils/cn'

/** A card with a tear-off stub, divided by a perforated line. It leans very slightly towards the pointer. */
export function Ticket({ children, stub, className }: { children: ReactNode; stub: ReactNode; className?: string }) {
  const lean = (event: PointerEvent<HTMLDivElement>) => {
    if (event.pointerType === 'touch') return
    const box = event.currentTarget.getBoundingClientRect()
    event.currentTarget.style.setProperty('--lean', `${(((event.clientX - box.left) / box.width - 0.5) * 1.2).toFixed(2)}deg`)
  }
  return (
    <div className={cn('ticket', className)} onPointerMove={lean} onPointerLeave={(e) => e.currentTarget.style.setProperty('--lean', '0deg')}>
      <div className="ticket-body">{children}</div>
      <div className="ticket-stub">{stub}</div>
    </div>
  )
}
