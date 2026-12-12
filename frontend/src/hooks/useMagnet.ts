import { useEffect, useRef, useState } from 'react'
import { useMotionValue, useReducedMotion, useSpring } from 'motion/react'

const REACH = 180 // how far away a dragged file starts to pull the area
const PULL = 10 // the most the area moves towards it, in px
const SPRING = { damping: 24, mass: 0.65, stiffness: 280 }

/**
 * A drop area that leans towards a file being dragged near it. Spread `style` on a motion element
 * carrying `ref`; `near` is true while a file is within reach. The pointer position is left in the
 * CSS variables --drop-x / --drop-y for the glow.
 */
export function useMagnet<T extends HTMLElement = HTMLDivElement>() {
  const ref = useRef<T>(null)
  const [near, setNear] = useState(false)
  const reduced = useReducedMotion()
  const rawX = useMotionValue(0)
  const rawY = useMotionValue(0)
  const x = useSpring(rawX, SPRING)
  const y = useSpring(rawY, SPRING)

  useEffect(() => {
    const rest = () => {
      rawX.set(0)
      rawY.set(0)
      setNear(false)
    }
    const onDragOver = (event: DragEvent) => {
      const el = ref.current
      if (!el || !event.dataTransfer?.types.includes('Files')) return
      const box = el.getBoundingClientRect()
      if (!box.width) return
      const dx = event.clientX - (box.left + box.width / 2 - x.get())
      const dy = event.clientY - (box.top + box.height / 2 - y.get())
      const outside = Math.hypot(Math.max(Math.abs(dx) - box.width / 2, 0), Math.max(Math.abs(dy) - box.height / 2, 0))
      if (outside > REACH) return rest()
      const strength = 1 - outside / REACH
      const length = Math.hypot(dx, dy) || 1
      if (!reduced) {
        rawX.set((dx / length) * PULL * strength)
        rawY.set((dy / length) * PULL * strength)
      }
      el.style.setProperty('--drop-x', `${event.clientX - box.left}px`)
      el.style.setProperty('--drop-y', `${event.clientY - box.top}px`)
      setNear(true)
    }
    const onLeave = (event: DragEvent) => {
      if (!event.relatedTarget) rest() // the file left the window
    }
    window.addEventListener('dragover', onDragOver)
    window.addEventListener('dragleave', onLeave)
    window.addEventListener('drop', rest)
    window.addEventListener('dragend', rest)
    return () => {
      window.removeEventListener('dragover', onDragOver)
      window.removeEventListener('dragleave', onLeave)
      window.removeEventListener('drop', rest)
      window.removeEventListener('dragend', rest)
    }
  }, [rawX, rawY, x, y, reduced])

  return { ref, near, style: { x, y } }
}
