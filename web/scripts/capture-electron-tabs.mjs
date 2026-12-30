import { desktopAppArgs, desktopExecutable } from './desktop-executable.mjs'
import { chromium } from 'playwright'
import { spawn } from 'node:child_process'
import { mkdir, mkdtemp } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

process.env.NO_PROXY = '127.0.0.1,localhost'
process.env.no_proxy = '127.0.0.1,localhost'
const web = fileURLToPath(new URL('../', import.meta.url))
const root = path.resolve(web, '..')
const assets = path.join(root, 'docs', 'gui', 'assets')
await mkdir(path.join(root, '.tmp'), { recursive: true })
await mkdir(assets, { recursive: true })
const userData = await mkdtemp(path.join(root, '.tmp', 'electron-tabs-'))
const port = 9342
const proc = spawn(desktopExecutable(), desktopAppArgs(), {
  cwd: web, windowsHide: true,
  env: { ...process.env, SK_ELECTRON_USER_DATA: userData, SK_RUNTIME_DIR: path.join(userData, 'python'), SK_ELECTRON_TEST: '1', SK_ELECTRON_TEST_PORT: String(port) },
})
let browser
try {
  for (let index = 0; index < 100; index++) {
    try { browser = await chromium.connectOverCDP(`http://127.0.0.1:${port}`); break }
    catch { await new Promise((resolve) => setTimeout(resolve, 100)) }
  }
  if (!browser) throw new Error('Electron CDP unavailable')
  const context = browser.contexts()[0]
  let page
  for (let index = 0; index < 100; index++) {
    page = context.pages().find((item) => item.url().startsWith('app://renderer/index.html'))
    if (page) break
    await new Promise((resolve) => setTimeout(resolve, 100))
  }
  if (!page) throw new Error('renderer unavailable')
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.getByText('Electron 已连接', { exact: true }).waitFor()
  await page.getByRole('button', { name: '收起导航' }).click()
  await page.locator('tbody tr').first().dblclick()
  await page.getByTitle('原件预览（合成占位）', { exact: true }).click()
  await page.locator('tbody tr').nth(3).dblclick()
  const divider = await page.locator('.app-panel-splitter').boundingBox()
  if (divider) {
    await page.mouse.move(divider.x + 2, divider.y + 200); await page.mouse.down()
    await page.mouse.move(divider.x - 338, divider.y + 200, { steps: 8 }); await page.mouse.up()
  }
  await page.getByRole('button', { name: '新建标签页', exact: true }).click()
  await page.locator('.newtab-panel').waitFor()
  await page.locator('.browser-tabbar').screenshot({ path: path.join(assets, 'electron-stage1-r2-tabs.png') })
  await page.getByRole('tab', { name: '报刊剪辑（演示 004）', exact: true }).click()
  await page.evaluate(() => window.getSelection()?.removeAllRanges())
  await page.screenshot({ path: path.join(assets, 'electron-stage1-r2-workspace.png') })
  console.log('Captured browser-style tab strip and reading workspace from Electron.')
  await page.evaluate(() => window.shiliao?.host.quitForTest?.())
} finally {
  await browser?.close().catch(() => {})
  setTimeout(() => proc.kill(), 500)
}
