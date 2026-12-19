import { useEffect, useId, useRef } from 'react'
import { useChristmas } from '@/lib/christmas'

export function ChristmasOrnaments() {
  const { enabled } = useChristmas()
  const id = useId().replace(/:/g, '')
  const art = useRef<SVGSVGElement>(null)

  useEffect(() => {
    const svg = art.current
    if (!svg) return
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)')
    const balls = Array.from(svg.querySelectorAll<SVGGElement>('[data-pivot]'), node => ({
      node, pivot: Number(node.dataset.pivot), speed: 0, angle: 0,
      // Longer threads take more time to complete a swing.
      frequency: Math.sqrt(9000 / Number(node.dataset.length)),
    }))
    let frame = 0
    let previous = 0
    let lastX: number | undefined

    function tick(now: number) {
      const dt = Math.min(0.032, (now - previous) / 1000)
      previous = now
      let moving = false
      for (const ball of balls) {
        ball.speed -= (ball.angle * ball.frequency ** 2 + 4.8 * ball.speed) * dt
        ball.angle += ball.speed * dt
        if (Math.abs(ball.speed) + Math.abs(ball.angle) < 0.08) {
          ball.angle = ball.speed = 0
          ball.node.removeAttribute('transform')
        } else {
          moving = true
          ball.node.setAttribute('transform', `rotate(${ball.angle} ${ball.pivot} 0)`)
        }
      }
      frame = moving ? requestAnimationFrame(tick) : 0
    }

    const nudge = (event: PointerEvent) => {
      if (reduced.matches) return
      const box = svg.getBoundingClientRect()
      const scale = Math.min(box.width / 190, box.height / 166)
      if (!scale) return
      const x = (event.clientX - box.left - box.width / 2) / scale + 95
      const y = (event.clientY - box.top) / scale
      const dx = event.clientX - (lastX ?? event.clientX)
      lastX = event.clientX
      const tap = event.type === 'pointerdown'
      if (!tap && !dx) return
      let touched = false
      for (const ball of balls) {
        const distance = Math.hypot(x - ball.pivot, y - Number(ball.node.dataset.length))
        if (distance >= 90) continue
        const weight = Math.cos(distance * Math.PI / 180) ** 2
        const impulse = tap ? (x <= ball.pivot ? 78 : -78) : Math.max(-36, Math.min(36, dx))
        ball.speed = Math.max(-80, Math.min(80, ball.speed - impulse * weight))
        touched = true
      }
      if (touched && !frame) {
        previous = performance.now()
        frame = requestAnimationFrame(tick)
      }
    }
    function leave() { lastX = undefined }
    function stop() {
      cancelAnimationFrame(frame)
      frame = 0
      for (const ball of balls) {
        ball.angle = ball.speed = 0
        ball.node.removeAttribute('transform')
      }
    }
    svg.addEventListener('pointermove', nudge)
    svg.addEventListener('pointerleave', leave)
    svg.addEventListener('pointerdown', nudge)
    reduced.addEventListener('change', stop)
    return () => {
      stop()
      svg.removeEventListener('pointermove', nudge)
      svg.removeEventListener('pointerleave', leave)
      svg.removeEventListener('pointerdown', nudge)
      reduced.removeEventListener('change', stop)
    }
  }, [enabled])

  if (!enabled) return null
  return (
    <svg ref={art} className="winter-art" aria-hidden="true" preserveAspectRatio="xMidYMin meet" viewBox="0 0 190 166">
      <defs>
        <radialGradient id={`${id}-ruby`} cx=".31" cy=".23" r=".8">
          <stop stop-color="#ff8880"/><stop offset=".48" stop-color="#ce3547"/><stop offset=".9" stop-color="#8f1833"/><stop offset="1" stop-color="#ae3440"/>
        </radialGradient>
        <radialGradient id={`${id}-pine`} cx=".3" cy=".22" r=".81">
          <stop stop-color="#72c7a3"/><stop offset=".51" stop-color="#167361"/><stop offset=".9" stop-color="#07483f"/><stop offset="1" stop-color="#286659"/>
        </radialGradient>
        <linearGradient id={`${id}-gold`}>
          <stop stop-color="#ac7022"/><stop offset=".29" stop-color="#ffdf87"/><stop offset=".48" stop-color="#fff1b8"/><stop offset=".8" stop-color="#dfa03a"/><stop offset="1" stop-color="#9d6022"/>
        </linearGradient>
        <g id={`${id}-cap`}>
          <circle cy="-7" r="3.5" fill="none" stroke="#b18436" strokeWidth="1.5"/>
          <rect x="-7" y="-6" width="14" height="9" rx="2" fill={`url(#${id}-gold)`}/>
        </g>
        <path id={`${id}-star`} d="M0-9Q1-1 7 0Q1 1 0 9Q-1 1-7 0Q-1-1 0-9Z"/>
        <path id={`${id}-arm`} d="M0 0V-19M-5-15L0-10 5-15M-3-7L0-4 3-7"/>
      </defs>
      <g data-pivot="35" data-length="76">
        <path d="M35 0V43" stroke="#bd903e" strokeWidth="1.3"/>
        <use href={`#${id}-cap`} x="35" y="53"/>
        <circle cx="35" cy="76" r="24" fill={`url(#${id}-gold)`}/>
        <path d="M35 53C12 62 12 90 35 99C58 90 58 62 35 53M35 53Q25 76 35 99Q45 76 35 53" stroke="#fff6d7" strokeWidth="2" fill="none"/>
      </g>
      <g data-pivot="92" data-length="123">
        <path d="M92 0V83" stroke="#bd903e" strokeWidth="1.3"/>
        <use href={`#${id}-cap`} x="92" y="93"/>
        <circle cx="92" cy="123" r="32" fill={`url(#${id}-ruby)`}/>
        <g transform="translate(92 123)" stroke="#fff6d9" strokeWidth="1.8" strokeLinecap="round" fill="none">
          <use href={`#${id}-arm`}/><use href={`#${id}-arm`} transform="rotate(60)"/><use href={`#${id}-arm`} transform="rotate(120)"/>
          <use href={`#${id}-arm`} transform="rotate(180)"/><use href={`#${id}-arm`} transform="rotate(240)"/><use href={`#${id}-arm`} transform="rotate(300)"/>
        </g>
        <path d="M70 111Q73 104 81 101" fill="none" stroke="white" opacity=".52" strokeWidth="4" strokeLinecap="round"/>
      </g>
      <g data-pivot="153" data-length="70">
        <path d="M153 0V34" stroke="#bd903e" strokeWidth="1.3"/>
        <use href={`#${id}-cap`} x="153" y="44"/>
        <circle cx="153" cy="70" r="27" fill={`url(#${id}-pine)`}/>
        <g fill="#ffe3a0">
          <use href={`#${id}-star`} x="151" y="67"/><use href={`#${id}-star`} transform="translate(166 80) scale(.63)"/>
          <use href={`#${id}-star`} transform="translate(138 79) scale(.52)"/>
          <circle cx="166" cy="59" r="2"/><circle cx="152" cy="87" r="1.6"/><circle cx="135" cy="64" r="1.6"/>
        </g>
        <path d="M136 58L141 54" fill="none" stroke="white" opacity=".52" strokeWidth="4" strokeLinecap="round"/>
      </g>
      <g className="winter-stars" fill="#d9a340">
        <use href={`#${id}-star`} x="64" y="34"/><use href={`#${id}-star`} x="151" y="137"/>
        <use href={`#${id}-star`} transform="translate(23 119) scale(.7)"/><use href={`#${id}-star`} transform="translate(116 57) scale(.55)"/>
        <circle cx="45" cy="134" r="2"/><circle cx="126" cy="22" r="2"/><circle cx="174" cy="111" r="2"/>
      </g>
    </svg>
  )
}
