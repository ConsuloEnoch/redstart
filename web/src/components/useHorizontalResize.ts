import { onBeforeUnmount } from 'vue'

/** A single pointer owns a drag. Keep the last applied width if capture is interrupted. */
export function useHorizontalResize() {
  let stop: (() => void) | undefined

  function start(event: PointerEvent, resize: (delta: number) => void) {
    if (!event.isPrimary || event.button !== 0 || !(event.currentTarget instanceof HTMLElement)) return
    event.preventDefault()
    stop?.()
    const handle = event.currentTarget
    const { pointerId, clientX } = event
    const listeners = new AbortController()
    const options = { signal: listeners.signal }
    function finish() {
      listeners.abort()
      stop = undefined
      if (handle.hasPointerCapture(pointerId)) handle.releasePointerCapture(pointerId)
    }
    stop = finish
    handle.setPointerCapture(pointerId)
    handle.addEventListener('pointermove', next => {
      if (next.pointerId !== pointerId) return
      if (!(next.buttons & 1)) return finish()
      resize(next.clientX - clientX)
    }, options)
    for (const type of ['pointerup', 'pointercancel', 'lostpointercapture'] as const) {
      handle.addEventListener(type, next => {
        if (next.pointerId === pointerId) finish()
      }, options)
    }
    window.addEventListener('blur', finish, options)
    window.addEventListener('keydown', key => {
      if (key.key === 'Escape') finish()
    }, options)
  }

  const cancel = () => stop?.()
  onBeforeUnmount(cancel)
  return { start, cancel }
}

export function resizeWithKeys(
  event: KeyboardEvent,
  width: number,
  min: number,
  max: number,
  direction: 1 | -1,
  apply: (width: number) => void,
) {
  if (event.altKey || event.ctrlKey || event.metaKey) return
  const step = direction * (event.shiftKey ? 32 : 8)
  let next: number
  switch (event.key) {
    case 'ArrowLeft': next = width - step; break
    case 'ArrowRight': next = width + step; break
    case 'Home': next = min; break
    case 'End': next = max; break
    default: return
  }
  event.preventDefault()
  event.stopPropagation()
  apply(Math.min(max, Math.max(min, next)))
}
