// The spec copies this fixture beside the compiled production shortcut handler.
const { app, BrowserWindow, Menu, protocol } = require('electron')
const { once } = require('node:events')
const { writeFile } = require('node:fs/promises')
const { join } = require('node:path')
const { setTimeout: wait } = require('node:timers/promises')
const { installWindowShortcuts } = require('./window-menu')
const { NativeViewCoordinator } = require('./native-views.cjs')

for (const name of ['userData', 'sessionData', 'crashDumps', 'logs']) {
  app.setPath(name, join(__dirname, 'profile'))
}
app.disableHardwareAcceleration()
protocol.registerSchemesAsPrivileged([{ scheme: 'app', privileges: { standard: true, secure: true } }])
app.whenReady().then(async () => {
  Menu.setApplicationMenu(null)
  // The workbench and its native help view share the renderer origin. A nested
  // scroll target simulates a tab strip that consumes wheel events on bubbling.
  protocol.handle('app', () => new Response(`<!doctype html>
    <style>body{margin:0}main{height:400vh}aside{position:fixed;inset:0 0 0 50%}#inner{height:100%}</style>
    <main></main><aside data-local-wheel-zoom><div id="inner"></div></aside>
    <script>
      requestAnimationFrame(() => { window.ready = true })
      window.intercepted = 0
      window.local = { count: 0 }
      document.querySelector('main').addEventListener('wheel', event => {
        if (event.ctrlKey) {
          window.intercepted++
          event.preventDefault()
          event.stopPropagation()
        }
      })
      document.querySelector('aside').addEventListener('wheel', event => {
        if (event.ctrlKey) {
          event.preventDefault()
          local.target = event.target.id
          local.count++
        }
      })
    </script>`, { headers: { 'Content-Type': 'text/html' } }))
  const win = new BrowserWindow({
    width: 1440, height: 900, show: false, skipTaskbar: true,
    titleBarStyle: 'hidden', titleBarOverlay: { height: 36 },
    webPreferences: { preload: join(__dirname, 'wheel-zoom.cjs'),
      backgroundThrottling: false, nodeIntegration: false, contextIsolation: true, sandbox: true },
  })
  const contents = win.webContents
  const presses = []
  contents.on('before-input-event', (_, input) => {
    if (input.type === 'keyDown' && input.control) presses.push(input.key)
  })
  installWindowShortcuts(win, contents)
  await win.loadURL('app://renderer/index.html')
  const width = () => contents.executeJavaScript('window.innerWidth')
  const original = await width()
  async function press(keyCode, changed) {
    for (const type of ['keyDown', 'keyUp']) {
      contents.sendInputEvent({ type, keyCode, modifiers: ['control'] })
    }
    const deadline = Date.now() + 5000
    let current = await width()
    while (!changed(current) && Date.now() < deadline) {
      await wait(25)
      current = await width()
    }
    if (!changed(current)) throw new Error('Ctrl+' + keyCode + ' failed: ' + JSON.stringify({ original, current, presses }))
    return current
  }
  const larger = await press('=', w => w < original)
  const restored = await press('0', w => w === original)
  const smaller = await press('-', w => w > original)
  const reset = await press('0', w => w === original)
  const keyboard = { original, larger, restored, smaller, reset, presses: presses.slice() }
  const commands = []
  const percent = view => Math.round(view.getZoomFactor() * 100)
  const observe = view => view.ipc.on('window-menu:wheel', (_, action) => commands.push(action))
  observe(contents)
  async function until(description, done) {
    const deadline = Date.now() + 5000
    while (Date.now() < deadline) {
      if (await done()) return
      await wait(25)
    }
    throw new Error(description + ' failed: ' + JSON.stringify({ commands, percent: percent(contents) }))
  }
  function roll(view, deltaY, ctrl = true, x = 100) {
    const pointer = { x, y: 100, modifiers: ctrl ? ['control'] : [] }
    view.sendInputEvent({ type: 'mouseMove', ...pointer })
    view.sendInputEvent({ type: 'mouseWheel', ...pointer, deltaX: 0, deltaY, canScroll: true })
  }
  async function step(view, deltaY) {
    const previous = commands.length
    roll(view, deltaY)
    await until('Ctrl+wheel', () => commands.length > previous)
    return percent(contents)
  }
  roll(contents, -120, false)
  await until('ordinary wheel', () => contents.executeJavaScript('scrollY > 0'))
  const ordinary = { percent: percent(contents), scroll: await contents.executeJavaScript('scrollY') }
  roll(contents, 120, true, Math.floor(original * .75))
  await until('local Ctrl+wheel', () => contents.executeJavaScript('local.count > 0'))
  const local = { ...await contents.executeJavaScript('local'), percent: percent(contents), commands: commands.length }
  const up = [], down = [], resets = []
  for (const [direction, levels] of [[120, up], [-120, down]]) {
    for (let i = 0; i < 6; i++) levels.push(await step(contents, direction))
    await until('wheel viewport', async () => direction > 0 ? await width() < original : await width() > original)
    resets.push(await press('0', w => w === original))
  }
  const intercepted = await contents.executeJavaScript('window.intercepted')
  const coordinator = new NativeViewCoordinator(win)
  coordinator.update([{ id: 'help', kind: 'help', x: 0, y: 60, width: 480, height: 360, visible: true }])
  const child = win.contentView.children[0].webContents
  // Wait for the help surface to have a frame and be hit-testable. The parent
  // window is deliberately hidden, so do not throttle its child renderer.
  child.setBackgroundThrottling(false)
  observe(child)
  await once(child, 'did-finish-load')
  child.focus()
  await until('help first frame', () => child.executeJavaScript('window.ready && innerWidth > 200'))
  const helpPercent = await step(child, 120)
  await until('help zoom', async () => percent(child) === 110 && await width() < original)
  const help = { percent: helpPercent, viewPercent: percent(child), width: await width() }
  resets.push(await press('0', w => w === original))
  coordinator.destroy()
  await writeFile(join(__dirname, 'result.json'), JSON.stringify({
    electron: process.versions.electron, ...keyboard, wheel: { ordinary, local, up, down, resets, intercepted, help, commands },
  }))
  app.exit(0)
}).catch(error => {
  console.error(error)
  app.exit(1)
})
