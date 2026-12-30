import { BrowserWindow, WebContentsView } from 'electron'
import { join } from 'node:path'
import type { NativeViewRect } from './contracts'
import { installWindowShortcuts } from './window-menu'

const ID_RE = /^[A-Za-z0-9_.:-]{1,128}$/

export class NativeViewCoordinator {
  private views = new Map<string, WebContentsView>()
  constructor(private readonly window: BrowserWindow) {}
  count():number{return this.views.size}
  urls():string[]{return[...this.views.values()].map((view)=>view.webContents.getURL())}

  private createHelp(id: string): WebContentsView {
    const view = new WebContentsView({ webPreferences: {
      preload: join(__dirname, 'wheel-zoom.cjs'), nodeIntegration: false,
      contextIsolation: true, sandbox: true, webSecurity: true } })
    installWindowShortcuts(this.window, view.webContents)
    view.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
    view.webContents.on('will-navigate', (event, url) => { if (!url.startsWith('app://renderer/')) event.preventDefault() })
    void view.webContents.loadURL('app://renderer/help.html')
    this.window.contentView.addChildView(view)
    this.views.set(id, view)
    return view
  }

  update(rects: NativeViewRect[]): number {
    if (!Array.isArray(rects) || rects.length > 32) throw new Error('原生视图边界列表无效。')
    const content = this.window.getContentBounds(); const seen = new Set<string>()
    // Renderer rectangles are CSS pixels. Native child bounds are window DIPs.
    const scale = this.window.webContents.getZoomFactor()
    for (const item of rects) {
      if (!item || item.kind !== 'help' || !ID_RE.test(item.id)) throw new Error('原生视图描述无效。')
      seen.add(item.id)
      let view = this.views.get(item.id)
      if (!item.visible) { view?.setVisible(false); continue }
      view ??= this.createHelp(item.id)
      const x = Math.max(0, Math.min(content.width, Math.round(item.x * scale)))
      const y = Math.max(0, Math.min(content.height, Math.round(item.y * scale)))
      const width = Math.max(0, Math.min(content.width - x, Math.round((item.x + item.width) * scale) - x))
      const height = Math.max(0, Math.min(content.height - y, Math.round((item.y + item.height) * scale) - y))
      if (width < 1 || height < 1) { view.setVisible(false); continue }
      view.setBounds({ x, y, width, height }); view.setVisible(true)
    }
    for (const [id, view] of this.views) if (!seen.has(id)) view.setVisible(false)
    return rects.length
  }

  destroy(): void {
    for (const view of this.views.values()) {
      try { this.window.contentView.removeChildView(view); view.webContents.close() } catch { /* window teardown */ }
    }
    this.views.clear()
  }
}
