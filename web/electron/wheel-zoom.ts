import { ipcRenderer } from 'electron'

// Loaded in the isolated world of the workbench and as the only help preload.
// Intercept before nested scrollers (e.g. the tab strip) can consume the gesture.
if (process.platform === 'win32') {
  let lastDirection = 0
  let lastStep = -Infinity
  window.addEventListener('wheel', event => {
    if (!event.ctrlKey || event.altKey || event.metaKey || event.shiftKey || !event.deltaY ||
        event.defaultPrevented || !event.isTrusted) return
    if (event.composedPath().some(node => node instanceof Element && node.hasAttribute('data-local-wheel-zoom'))) return

    event.preventDefault()
    event.stopPropagation()

    // Keep discrete wheel notches and reversals responsive. Coalesce small,
    // closely spaced pixel deltas from high-resolution wheels and trackpads.
    const direction = Math.sign(event.deltaY)
    const fine = event.deltaMode === WheelEvent.DOM_DELTA_PIXEL && Math.abs(event.deltaY) < 40
    if (fine && direction === lastDirection && event.timeStamp - lastStep < 90) return
    lastDirection = direction
    lastStep = event.timeStamp
    ipcRenderer.send('window-menu:wheel', direction < 0 ? 'zoomIn' : 'zoomOut')
  }, { capture: true, passive: false })
}
