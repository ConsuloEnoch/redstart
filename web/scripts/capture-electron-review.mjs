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
const userData = await mkdtemp(path.join(root, '.tmp', 'electron-review-'))
const port = 9341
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
  await page.getByLabel('主检索字段').selectOption('title')
  await page.getByLabel('全文检索式').fill('铁路')
  await page.getByRole('button', { name: '添加条件' }).click()
  await page.getByLabel('第 2 行全文关键词').fill('人物活动')
  await page.getByRole('button', { name: '检索', exact: true }).click()
  await page.locator('.status-message').waitFor({ state: 'hidden' })
  await page.screenshot({ path: path.join(assets, 'electron-stage1-r1-search.png') })
  await page.getByRole('button', { name: '清空条件' }).click()
  const left = await page.locator('.year-bar[data-year="1930"]').boundingBox()
  const right = await page.locator('.year-bar[data-year="1938"]').boundingBox()
  if (!left || !right) throw new Error('timeline unavailable')
  await page.mouse.move(left.x + left.width / 2, left.y + 5); await page.mouse.down()
  await page.mouse.move(right.x + right.width / 2, right.y + 5, { steps: 8 }); await page.mouse.up()
  await page.locator('.status-message').waitFor({ state: 'hidden' })
  await page.screenshot({ path: path.join(assets, 'electron-stage1-r1-timeline.png') })
  await page.getByRole('button', { name: '收起导航' }).click()
  await page.locator('tbody tr').first().dblclick()
  await page.locator('tbody tr').nth(1).dblclick()
  const divider = await page.locator('.app-panel-splitter').boundingBox()
  if (divider) {
    await page.mouse.move(divider.x + 2, divider.y + 200); await page.mouse.down()
    await page.mouse.move(divider.x - 160, divider.y + 200, { steps: 8 }); await page.mouse.up()
  }
  await page.getByRole('button', { name: '文献下一页' }).click()
  await page.evaluate(() => window.getSelection()?.removeAllRanges())
  await page.screenshot({ path: path.join(assets, 'electron-stage1-r1-reader.png') })
  console.log('Captured Electron condition, timeline and compact reader screenshots.')
  await page.evaluate(() => window.shiliao?.host.quitForTest?.())
} finally {
  await browser?.close().catch(() => {})
  setTimeout(() => proc.kill(), 500)
}
