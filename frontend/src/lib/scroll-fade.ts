/**
 * Fades the edge of any scrolling area where there is more to see, in one place for the whole app.
 * The fade grows with the distance from that edge (up to FADE px) and leaves scrollbars and sticky
 * table headings alone. Add `data-no-fade` to an element to opt it out.
 */
const FADE = 56
const AREAS = '[class*="overflow-auto"], [class*="overflow-y-auto"], [class*="overflow-x-auto"], .segmented-control, .scroll-fade'

function stickyHeadHeight(el: HTMLElement): number {
  const head = el.querySelector<HTMLElement>(':scope > table > thead')
  return head && getComputedStyle(head).position === 'sticky' ? head.offsetHeight : 0
}

function apply(el: HTMLElement) {
  const moreY = el.scrollHeight - el.clientHeight
  const moreX = el.scrollWidth - el.clientWidth
  const styles = getComputedStyle(el)
  const scrollsY = moreY > 1 && styles.overflowY !== 'visible' && styles.overflowY !== 'hidden'
  const scrollsX = moreX > 1 && styles.overflowX !== 'visible' && styles.overflowX !== 'hidden'
  const top = scrollsY ? Math.min(FADE, el.scrollTop) : 0
  const bottom = scrollsY ? Math.min(FADE, Math.max(0, moreY - el.scrollTop)) : 0
  const left = scrollsX ? Math.min(FADE, el.scrollLeft) : 0
  const right = scrollsX ? Math.min(FADE, Math.max(0, moreX - el.scrollLeft)) : 0

  if (top < 1 && bottom < 1 && left < 1 && right < 1) {
    if (el.dataset.fading) {
      el.style.maskImage = el.style.maskSize = el.style.maskPosition = el.style.maskRepeat = el.style.maskComposite = ''
      delete el.dataset.fading
    }
    return
  }

  const borderX = parseFloat(styles.borderLeftWidth) + parseFloat(styles.borderRightWidth)
  const borderY = parseFloat(styles.borderTopWidth) + parseFloat(styles.borderBottomWidth)
  const barWidth = Math.max(0, el.offsetWidth - el.clientWidth - borderX)
  const barHeight = Math.max(0, el.offsetHeight - el.clientHeight - borderY)
  const head = top > 0 ? stickyHeadHeight(el) : 0

  const vertical = `linear-gradient(to bottom, ${head ? `#000 0 ${head}px, ` : ''}transparent ${head}px, #000 ${head + top}px, #000 calc(100% - ${bottom + barHeight}px), transparent calc(100% - ${barHeight}px))`
  const horizontal = `linear-gradient(to right, transparent 0, #000 ${left}px, #000 calc(100% - ${right + barWidth}px), transparent calc(100% - ${barWidth}px))`
  const solid = 'linear-gradient(#000, #000)'

  // Layers, first on top: the two scrollbar strips are added back over (vertical intersect horizontal).
  el.style.maskImage = [solid, solid, vertical, horizontal].join(', ')
  el.style.maskSize = `${barWidth}px 100%, 100% ${barHeight}px, 100% 100%, 100% 100%`
  el.style.maskPosition = '100% 0, 0 100%, 0 0, 0 0'
  el.style.maskRepeat = 'no-repeat'
  el.style.maskComposite = 'add, add, intersect, add'
  el.dataset.fading = '1'
}

export function installScrollFade() {
  const watched = new Set<HTMLElement>()
  const dirty = new Set<HTMLElement>()
  let frame = 0
  let rescan = true

  const sizes = new ResizeObserver((entries) => {
    for (const entry of entries) {
      const area = (entry.target as HTMLElement).closest<HTMLElement>(AREAS)
      if (area) dirty.add(area)
    }
    schedule()
  })

  function run() {
    frame = 0
    if (rescan) {
      rescan = false
      for (const el of watched) {
        if (!el.isConnected) {
          watched.delete(el)
          sizes.unobserve(el)
        }
      }
      document.querySelectorAll<HTMLElement>(AREAS).forEach((el) => {
        if (el.tagName === 'TEXTAREA' || el.hasAttribute('data-no-fade')) return
        if (!watched.has(el)) {
          watched.add(el)
          sizes.observe(el)
          if (el.firstElementChild) sizes.observe(el.firstElementChild)
        }
        dirty.add(el)
      })
    }
    for (const el of dirty) if (el.isConnected) apply(el)
    dirty.clear()
  }

  function schedule() {
    if (!frame) frame = window.requestAnimationFrame(run)
  }

  document.addEventListener(
    'scroll',
    (event) => {
      const el = event.target as HTMLElement
      if (watched.has(el)) {
        dirty.add(el)
        schedule()
      }
    },
    { capture: true, passive: true },
  )
  new MutationObserver(() => {
    rescan = true
    schedule()
  }).observe(document.body, { childList: true, subtree: true, characterData: true })
  window.addEventListener('resize', () => {
    rescan = true
    schedule()
  })
  schedule()
}
