import { desktopAppArgs, desktopExecutable } from './desktop-executable.mjs'
import { chromium } from 'playwright'
import { spawn } from 'node:child_process'
import { mkdir, mkdtemp, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

process.env.NO_PROXY = '127.0.0.1,localhost'; process.env.no_proxy = '127.0.0.1,localhost'
const web = fileURLToPath(new URL('../', import.meta.url)); const root = path.resolve(web, '..')
const assets = path.join(root, 'docs', 'gui', 'assets')
await mkdir(path.join(root, '.tmp'), { recursive: true }); await mkdir(assets, { recursive: true })
const userData = await mkdtemp(path.join(root, '.tmp', 'electron-layout-'))
const group = (id, docId) => ({ type: 'group', id, activeTabId: `tab-${id}`, tabs: [{ id: `tab-${id}`, kind: 'document', title: `文献 #${docId}`, resourceKey: `document:demo:${docId}`, pinned: true, dirty: false, stateVersion: 1, state: { docId, page: 1, scrollTop: 0, scrollLeft: 0 } }] })
const layout = { version: 1, dockOpen: true, dockWidth: 900, activeGroupId: 'bottom-right', root: {
  type: 'split', id: 'rows', direction: 'vertical', ratio: .5,
  first: { type: 'split', id: 'top', direction: 'horizontal', ratio: .5, first: group('top-left', 1), second: group('top-right', 2) },
  second: { type: 'split', id: 'bottom', direction: 'horizontal', ratio: .5, first: group('bottom-left', 3), second: group('bottom-right', 4) },
} }
await writeFile(path.join(userData, 'workspace-layout.v1.json'), JSON.stringify({ layout, preferences: { version: 1, sidebarCollapsed: true, timelineOpen: false } }))
const port = 9343
const proc = spawn(desktopExecutable(), desktopAppArgs(), {
  cwd: web, windowsHide: true, env: { ...process.env, SK_ELECTRON_USER_DATA: userData, SK_RUNTIME_DIR: path.join(userData, 'python'), SK_ELECTRON_TEST: '1', SK_ELECTRON_TEST_PORT: String(port) },
})
let browser
try {
  for (let index = 0; index < 100; index++) { try { browser = await chromium.connectOverCDP(`http://127.0.0.1:${port}`); break } catch { await new Promise((resolve) => setTimeout(resolve, 100)) } }
  if (!browser) throw new Error('Electron CDP unavailable')
  const context = browser.contexts()[0]; let page
  for (let index = 0; index < 100; index++) { page = context.pages().find((item) => item.url().startsWith('app://renderer/index.html')); if (page) break; await new Promise((resolve) => setTimeout(resolve, 100)) }
  if (!page) throw new Error('renderer unavailable')
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.locator('.panel-group').nth(3).waitFor()
  await page.screenshot({ path: path.join(assets, 'electron-stage1-r3-layout.png') })
  await page.locator('[data-group-id="top-left"]').getByRole('button', { name: '新建标签页', exact: true }).click()
  await page.locator('.newtab-panel').waitFor()
  await page.screenshot({ path: path.join(assets, 'electron-stage1-r3-new-tab.png') })
  const source = await page.locator('tr[data-row-id="6"] .title-cell strong').boundingBox()
  const target = await page.locator('[data-group-id="top-left"]').getByRole('tab', { name: '铁路资料汇编（演示 001）', exact: true }).boundingBox()
  if (!source || !target) throw new Error('document drop bounds missing')
  await page.mouse.move(source.x + source.width / 2, source.y + source.height / 2); await page.mouse.down()
  await page.mouse.move(target.x + target.width / 2, target.y + target.height / 2, { steps: 15 })
  await page.mouse.move(target.x + target.width / 2, target.y + target.height / 2)
  await page.locator('.document-drop-target').waitFor()
  await page.screenshot({ path: path.join(assets, 'electron-stage1-r3-drop-target.png') })
  await page.mouse.up()
  await page.evaluate(() => window.getSelection()?.removeAllRanges())
  console.log('Captured four-pane bounds, contained new tab and document drop target in Electron.')
  await page.evaluate(() => window.shiliao?.host.quitForTest?.())
} finally { await browser?.close().catch(() => {}); setTimeout(() => proc.kill(), 500) }
