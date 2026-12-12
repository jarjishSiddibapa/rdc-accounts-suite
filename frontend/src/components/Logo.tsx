import { useId } from 'react'
import { cn } from '@/utils/cn'

interface LogoMarkProps {
  className?: string
}

/**
 * The suite's mark: an account sheet with the rupee on it and a green "reconciled" tick. The rupee and
 * the tick draw themselves once, and a light crosses the tile on hover. public/favicon.svg is the same
 * drawing, still.
 */
export function LogoMark({ className }: LogoMarkProps) {
  const id = useId().replace(/:/g, '')
  return (
    <svg
      viewBox="0 0 64 64"
      role="img"
      aria-label="RDC Accounts Suite"
      className={cn('logo-mark block shrink-0 drop-shadow-[0_6px_10px_rgba(15,60,80,0.35)]', className)}
    >
      <defs>
        <linearGradient id={`${id}-face`} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#3fb6c9" />
          <stop offset="0.5" stopColor="#1d6a86" />
          <stop offset="1" stopColor="#123e5c" />
        </linearGradient>
        <clipPath id={`${id}-tile`}>
          <rect width="64" height="64" rx="17" />
        </clipPath>
      </defs>
      <g clipPath={`url(#${id}-tile)`}>
        <rect width="64" height="64" fill={`url(#${id}-face)`} />
        <path d="M15 8h23l11 11v34a3 3 0 0 1-3 3H15a3 3 0 0 1-3-3V11a3 3 0 0 1 3-3z" fill="#fff" />
        <path d="M38 8v8a3 3 0 0 0 3 3h8z" fill="#b3ebf2" />
        <g className="logo-mark-glyph" fill="none" stroke="#123e5c" strokeWidth="4.2" strokeLinecap="round" strokeLinejoin="round">
          <path pathLength={1} d="M20 22h19" />
          <path pathLength={1} d="M20 29h19" />
          <path pathLength={1} d="M20 22h6c11 0 11 14 0 14h-6l14 13" />
        </g>
        <circle cx="49" cy="49" r="10.5" fill="#10a532" stroke="#fff" strokeWidth="2" />
        <path className="logo-mark-tick" pathLength={1} d="m44 49 3.4 3.6 6.6-7" fill="none" stroke="#fff" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" />
        <rect className="logo-mark-sweep" y="-4" width="16" height="72" fill="#fff" opacity="0.35" />
      </g>
    </svg>
  )
}
