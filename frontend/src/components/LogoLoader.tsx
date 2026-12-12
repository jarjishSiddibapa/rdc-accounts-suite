import { useEffect, useState } from 'react'
import { Loader2 } from 'lucide-react'
import { cn } from '@/utils/cn'

/** The company logo and the lines of its drawing, as served by /api/branding/loader. */
export interface LoaderMark {
  width: number
  height: number
  pad: number
  logoWidth: number
  logoHeight: number
  strokes?: { d: string; band: number }[]
  /** The single outline an older server sends, until it is restarted. */
  trace?: string
  image: string
}

let cached: LoaderMark | null | undefined
let request: Promise<LoaderMark | null> | null = null

function fetchMark(): Promise<LoaderMark | null> {
  // the number changes with the shape of the answer: browsers keep the old answer for a day
  request ??= fetch('/api/branding/loader?v=2', { credentials: 'same-origin' })
    .then((response) => (response.ok ? response.json() : null))
    .then((mark: Partial<LoaderMark> | null) => (mark?.image ? (mark as LoaderMark) : null))
    .then((mark) => {
      cached = mark
      return mark
    })
    .catch(() => {
      request = null // try again with the next loader
      return null
    })
  return request
}

export function useLoaderMark(): LoaderMark | null | undefined {
  const [mark, setMark] = useState(cached)
  useEffect(() => {
    if (cached !== undefined) return
    let live = true
    void fetchMark().then((next) => live && setMark(next))
    return () => {
      live = false
    }
  }, [])
  return mark
}

/** The word under the logo while something loads, a soft wave running through its letters. */
export function LoadingWord({ className }: { className?: string }) {
  return (
    <span aria-hidden="true" className={cn('loading-word', className)}>
      {[...'Loading'].map((letter, i) => <i key={i} style={{ animationDelay: `${i * 90}ms` }}>{letter}</i>)}
    </span>
  )
}

/**
 * The logo drawing itself line by line and then filling in, over and over, on a moving road, while
 * something loads; with `done` it stays filled and a light sweeps across it. Small ones wipe the logo
 * across instead, as the lines would be too fine to see. Without a logo on the server it is the ordinary
 * spinner. It never delays what it is waiting for.
 */
export function LogoLoader({ size = 200, done = false, className }: { size?: number; done?: boolean; className?: string }) {
  const mark = useLoaderMark()
  if (!mark) {
    return <Loader2 aria-hidden="true" className={cn('h-6 w-6 shrink-0 animate-spin text-accent motion-reduce:animate-none', className)} />
  }
  const small = size < 100
  const strokes = small ? [] : (mark.strokes ?? (mark.trace ? [{ d: mark.trace, band: 0 }] : []))
  const picture = { href: mark.image, x: mark.pad, y: mark.pad, width: mark.logoWidth, height: mark.logoHeight }
  // where the picture sits inside the drawing, for the light that sweeps across it
  const place = {
    left: `${(mark.pad / mark.width) * 100}%`,
    top: `${(mark.pad / mark.height) * 100}%`,
    width: `${(mark.logoWidth / mark.width) * 100}%`,
    height: `${(mark.logoHeight / mark.height) * 100}%`,
  }
  return (
    <span aria-hidden="true" className={cn('logo-loader', done && 'logo-loader-done', small && 'logo-loader-small', className)} style={{ width: size }}>
      <span className="logo-loader-art" style={{ aspectRatio: `${mark.width} / ${mark.height}` }}>
        <svg viewBox={`0 0 ${mark.width} ${mark.height}`}>
          {small && <image className="logo-loader-ghost" {...picture} />}
          <g className="logo-loader-guide">
            {strokes.map((stroke, i) => <path key={i} d={stroke.d} />)}
          </g>
          <g className="logo-loader-lines">
            {strokes.map((stroke, i) => <path key={i} className={`logo-band-${stroke.band}`} d={stroke.d} pathLength={1} />)}
          </g>
          <image className="logo-loader-fill" {...picture} />
        </svg>
        <i className="logo-loader-shine" style={{ ...place, maskImage: `url(${mark.image})` }} />
      </span>
      <i className="logo-loader-road" />
    </span>
  )
}
