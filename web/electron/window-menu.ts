import type { BrowserWindow, Input, WebContents } from 'electron'
import type { WindowMenuAction } from './contracts'

const zoomSteps = [50, 67, 75, 80, 90, 100, 110, 125, 150, 175, 200]

// Windows can keep reporting the overlay as visible after hiding its buttons.
// Electron on Windows emits the transition before isFullScreen() changes.
export function observeFullScreen(window: BrowserWindow): void {
  const notify = (full: boolean) => {
    if (window.isDestroyed() || window.webContents.isDestroyed()) return
    window.webContents.send('window-menu:full-screen-changed', full)
  }
  window.on('enter-full-screen', () => notify(true))
  window.on('leave-full-screen', () => notify(false))
}

export function runWindowMenu(window: BrowserWindow, action: WindowMenuAction): void {
  const contents = window.webContents
  // Validate the IPC argument at runtime before dispatching any native command.
  switch (action) {
    case 'undo': case 'redo': case 'cut': case 'copy': case 'paste': case 'selectAll':
      // The renderer restores the editor selection before invoking the command.
      contents[action]()
      return
    case 'zoomIn': case 'zoomOut': {
      const current = Math.round(contents.getZoomFactor() * 100)
      const next = action === 'zoomIn'
        ? zoomSteps.find(step => step > current)
        : zoomSteps.findLast(step => step < current)
      if (next !== undefined) contents.setZoomFactor(next / 100)
      return
    }
    case 'resetZoom':
      contents.setZoomFactor(1)
      return
    case 'toggleFullscreen':
      window.setFullScreen(!window.isFullScreen())
      return
    case 'minimize':
      window.minimize()
      return
    case 'close':
      // Keep the existing draft flush, task-to-tray and shutdown handlers.
      window.close()
      return
    default:
      throw new Error('不支持的窗口菜单操作。')
  }
}

function shortcut(input: Input): WindowMenuAction | undefined {
  if (input.type !== 'keyDown' || input.alt || input.meta || input.isComposing) return
  if (!input.control) {
    if (input.key === 'F11' && !input.shift && !input.isAutoRepeat) return 'toggleFullscreen'
    return
  }
  if (input.key === '+' || input.key === '=' || input.code === 'NumpadAdd') return 'zoomIn'
  if (input.key === '-' || input.code === 'NumpadSubtract') return 'zoomOut'
  if (input.key === '0' && !input.shift) return 'resetZoom'
}

export function installWindowShortcuts(window: BrowserWindow, contents: WebContents): void {
  if (process.platform !== 'win32') return
  // Scope the channel to this workbench or help view, never to all renderers.
  contents.ipc.on('window-menu:wheel', (event, action: unknown) => {
    if (window.isDestroyed() || contents.isDestroyed() || event.senderFrame !== contents.mainFrame) return
    if (action === 'zoomIn' || action === 'zoomOut') runWindowMenu(window, action)
  })
  contents.on('before-input-event', (event, input) => {
    const action = shortcut(input)
    if (!action || window.isDestroyed()) return
    event.preventDefault()
    runWindowMenu(window, action)
  })
}
