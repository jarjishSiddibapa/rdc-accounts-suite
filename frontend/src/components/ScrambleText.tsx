import { useEffect, useRef, useState } from 'react'

const SYMBOLS = 'ABCDEFGHJKLMNPQRSTUVWXYZ0123456789#%&*+=?'
const STEP_MS = 24

const scramble = (text: string, from: number) =>
  text.slice(0, from) + text.slice(from).replace(/[A-Za-z]/g, () => SYMBOLS[Math.floor(Math.random() * SYMBOLS.length)])

/**
 * Text that, when it changes, shows scrambled and reads itself out one character at a time.
 * Only letters are scrambled, so counts such as "1,200 of 2,500" stay readable the whole time.
 */
export function ScrambleText({ text, className }: { text: string; className?: string }) {
  const [shown, setShown] = useState(text)
  const previous = useRef(text)

  useEffect(() => {
    const before = previous.current
    previous.current = text
    let at = 0
    while (at < text.length && text[at] === before[at]) at++
    const onlyNumbersMoved = before.replace(/[\d,.]+/g, '#') === text.replace(/[\d,.]+/g, '#')
    if (onlyNumbersMoved || window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      setShown(text)
      return
    }
    const perStep = Math.max(1, Math.ceil((text.length - at) / 18))
    setShown(scramble(text, at))
    const timer = window.setInterval(() => {
      at += perStep
      setShown(scramble(text, at))
      if (at >= text.length) window.clearInterval(timer)
    }, STEP_MS)
    return () => window.clearInterval(timer)
  }, [text])

  return (
    <span className={className}>
      <span aria-hidden="true">{shown}</span>
      <span className="sr-only">{text}</span>
    </span>
  )
}
