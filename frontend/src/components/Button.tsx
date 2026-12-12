import { useLayoutEffect, useRef, useState, type ButtonHTMLAttributes, type ReactNode } from 'react'
import { Loader2 } from 'lucide-react'
import { AnimatePresence, motion } from 'motion/react'
import { cn } from '@/utils/cn'

type Variant = 'primary' | 'secondary' | 'ghost' | 'danger'

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant
  loading?: boolean
  icon?: ReactNode
}

const base =
  'relative inline-flex min-h-11 w-full items-center justify-center gap-2 whitespace-nowrap rounded-xl px-5 py-2.5 text-sm font-semibold tracking-[-0.01em] disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent sm:w-auto'

// Every variant but "ghost" is tactile: a face standing on a darker edge that it sinks into when pressed.
const variants: Record<Variant, string> = {
  primary: 'btn-shine btn-tactile btn-tactile-primary border border-accent-soft-2 bg-accent-soft text-accent-soft-ink hover:bg-accent-soft-2',
  secondary: 'btn-tactile btn-tactile-secondary border border-border bg-surface text-ink hover:border-accent/40 hover:text-accent',
  ghost: 'border border-transparent text-ink-dim transition duration-200 hover:border-border hover:bg-bg-soft/80 hover:text-ink active:scale-[0.97]',
  danger: 'btn-shine btn-tactile btn-tactile-danger border border-red-600 bg-red-600 text-white hover:bg-red-700 hover:border-red-700 disabled:saturate-50',
}

function textOf(node: ReactNode): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  return Array.isArray(node) ? node.map(textOf).join('') : ''
}

/** The icon and label. When they change, the button eases to its new width and the old label slides out. */
function Face({ stateKey, children }: { stateKey: string; children: ReactNode }) {
  const measure = useRef<HTMLSpanElement>(null)
  const [width, setWidth] = useState<number | null>(null)

  useLayoutEffect(() => {
    const el = measure.current
    if (!el) return
    const read = () => setWidth(el.offsetWidth || null)
    read()
    const observer = new ResizeObserver(read)
    observer.observe(el)
    return () => observer.disconnect()
  }, [stateKey])

  return (
    <motion.span
      className="relative inline-flex justify-center"
      initial={false}
      animate={{ width: width ?? 'auto' }}
      transition={{ type: 'spring', bounce: 0, duration: 0.26 }}
    >
      <AnimatePresence initial={false} mode="popLayout">
        <motion.span
          key={stateKey}
          ref={measure}
          className="inline-flex w-max shrink-0 items-center gap-2"
          initial={{ opacity: 0, y: 8 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, y: -8 }}
          transition={{ duration: 0.18, ease: [0.23, 1, 0.32, 1] }}
        >
          {children}
        </motion.span>
      </AnimatePresence>
    </motion.span>
  )
}

export function Button({
  variant = 'primary',
  loading = false,
  icon,
  className,
  children,
  disabled,
  ...rest
}: ButtonProps) {
  return (
    <button
      className={cn(base, variants[variant], className)}
      disabled={disabled || loading}
      {...rest}
    >
      <Face stateKey={`${loading}|${textOf(children)}`}>
        {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : icon}
        {children}
      </Face>
    </button>
  )
}
