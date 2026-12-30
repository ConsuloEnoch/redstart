import { expect, test, type Locator, type Page } from '@playwright/test'
import { openImport } from './import-preflight'

const button = (root: Page | Locator, name: string) => root.getByRole('button', { name, exact: true })
const calls = (page: Page) => page.evaluate(() => (window as any).__reviewQA)
const tasks = (page: Page) => page.locator('.document-task-list article')

async function checkWidths(page: Page) {
  await page.evaluate(() => document.fonts.ready.then(() => undefined))
  const overflow = await page.evaluate(() => {
    const areas = [
      'html', '.main-area', '.document-import-layout', '.document-import-list', '.document-import-settings',
      '.document-import-tasks', '.document-task-list', '.document-task-list article', '[role="dialog"]',
    ]
    return areas.flatMap(selector => Array.from(document.querySelectorAll(selector))
      .filter(element => element.scrollWidth > element.clientWidth + 1)
      .map(element => ({ selector, overflow: element.scrollWidth - element.clientWidth })))
  })
  expect(overflow).toEqual([])
}

async function checkPicker(page: Page) {
  const picker = page.locator('.document-import-list')
  await expect(button(picker, '导入文件')).toBeEnabled()
  await expect(button(picker, '导入目录')).toBeEnabled()
  await expect(picker.getByRole('table')).toHaveCount(0)
  await expect(picker.getByRole('textbox')).toHaveCount(0)
  await expect(picker.locator('.document-import-table,.document-import-row')).toHaveCount(0)
  await expect(page.getByLabel('导入摘要', { exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', {
    name: /批填元数据|预填元数据|保存原件顺序|调整归组|查看原件|取消待导入|清空待导入|重新检查|导入 \d+ 篇/,
  })).toHaveCount(0)
  await expect(button(page, '刷新文献任务')).toBeVisible()
  await checkWidths(page)
}

async function checkIssue(page: Page, name: string) {
  const dialog = page.getByRole('dialog', { name, exact: true })
  await expect(dialog).toBeVisible()
  const close = button(dialog, '返回导入')
  await expect(close).toBeInViewport({ ratio: 1 })
  const box = (await dialog.boundingBox())!
  const { width, height } = page.viewportSize()!
  expect(box.x).toBeGreaterThanOrEqual(15)
  expect(box.y).toBeGreaterThanOrEqual(15)
  expect(box.x + box.width).toBeLessThanOrEqual(width - 15)
  expect(box.y + box.height).toBeLessThanOrEqual(height - 15)
  expect(box.width).toBeLessThanOrEqual(513)
  expect(await dialog.evaluate(node => node.scrollHeight - node.clientHeight)).toBeLessThanOrEqual(1)
  await checkWidths(page)
  return dialog
}

test('a duplicate can open its exact catalogue record after a visit to task history', async ({ page }) => {
  await openImport(page, 'duplicate')
  await button(page, '任务历史').click()
  await expect(page.getByRole('heading', { name: '任务历史', level: 1 })).toBeVisible()
  await button(page, '导入文献').click()
  await button(page, '导入文件').click()
  const dialog = await checkIssue(page, '未能导入')
  await expect(dialog).toContainText('QA铁路交通')
  await expect(dialog).toContainText(/已在库|重复|已入库/)
  await button(dialog, '在全目查看').click()
  await expect(page.getByRole('heading', { name: '全目', level: 1 })).toBeVisible()
  await expect(button(page, '圈定范围：1 部')).toBeVisible()
  await expect(page.getByRole('table').getByText('重复来源对应的合成文献', { exact: true })).toBeVisible()
  expect(await calls(page)).toMatchObject({ submitted: 0, accepted: [], taskCancels: 0 })
})

test('mixed sources immediately queue ready documents and explain only the blocked scan', async ({ page }) => {
  await openImport(page)
  await checkPicker(page)
  await button(page, '导入文件').click()
  const dialog = await checkIssue(page, '部分文献未导入')
  await expect(dialog).toContainText('QA待识别扫描件')
  await expect(dialog).toContainText('请先选择解析模型')
  await expect(dialog).not.toContainText('QA铁路交通')
  await expect(dialog).not.toContainText('QA教育资料')
  await button(dialog, '返回导入').click()
  await expect(dialog).toBeHidden()
  await expect(tasks(page)).toHaveCount(2)
  await expect(tasks(page).first()).toContainText('QA铁路交通')
  await expect(tasks(page).last()).toContainText('QA教育资料')
  await checkPicker(page)
  expect(await calls(page)).toMatchObject({
    chooseModes: ['files'], preflightCalls: 1, submitted: 1, accepted: ['txt-1', 'md-1'], taskCancels: 0,
  })
})

test('a ready file stays in the task list across widths with no preflight or confirmation screen', async ({ page }, info) => {
  await openImport(page, 'ready')
  const settings = page.getByLabel('入库业务设置', { exact: true })
  await expect(button(settings, 'OCR / 文档解析设置')).toHaveAttribute('aria-expanded', 'false')
  await expect(button(settings, '向量化设置')).toHaveAttribute('aria-expanded', 'false')
  await button(page, '导入文件').click()
  await expect(tasks(page)).toHaveCount(1)
  const task = page.locator('[data-task-id="job-7"]')
  for (const width of [800, 1093, 1366, 1920]) {
    await page.setViewportSize({ width, height: 900 })
    await checkPicker(page)
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect(task).toContainText('QA铁路交通')
    await expect(task.getByLabel('文献任务阶段', { exact: true })).toBeVisible()
    await expect(button(task, '暂停文献 QA铁路交通')).toHaveCSS('height', '32px')
    await expect(button(task, '取消文献 QA铁路交通')).toBeEnabled()
    expect((await task.boundingBox())!.height).toBeLessThanOrEqual(104)
    if (width === 800 || width === 1366) {
      await page.screenshot({ path: info.outputPath('direct-import-' + width + '.png'), animations: 'disabled' })
    }
  }
  expect(await calls(page)).toMatchObject({ preflightCalls: 1, submitted: 1, accepted: ['txt-1'] })
})

test('a 620px workspace leaves blocked-file feedback and the return action reachable', async ({ page }, info) => {
  await page.setViewportSize({ width: 1429, height: 900 })
  await openImport(page, 'blocked')
  await button(page, '帮助与连接状态').click()
  const dock = page.getByLabel('右侧工作区')
  const before = (await dock.boundingBox())!
  const splitter = (await page.locator('.app-panel-splitter').boundingBox())!
  const x = splitter.x + splitter.width / 2, y = splitter.y + 100
  await page.mouse.move(x, y)
  await page.mouse.down()
  await page.mouse.move(x - (620 - before.width), y)
  await page.mouse.up()
  expect((await page.locator('.document-import-list').boundingBox())!.width).toBeLessThan(700)
  await button(page, '导入文件').click()
  const dialog = await checkIssue(page, '未能导入')
  await expect(dialog).toContainText('QA待识别扫描件')
  const reason = dialog.getByText('请先选择解析模型', { exact: false })
  await expect(reason).toBeInViewport({ ratio: 1 })
  expect(await reason.evaluate(element => {
    const bounds = element.getBoundingClientRect()
    const target = document.elementFromPoint(bounds.left + bounds.width / 2, bounds.top + bounds.height / 2)
    return target === element || !!target && element.contains(target)
  })).toBe(true)
  if (info.project.name === 'edge-1366') {
    await page.screenshot({ path: info.outputPath('blocked-scan-workspace.png'), animations: 'disabled' })
  }
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  await checkPicker(page)
  await expect(tasks(page)).toHaveCount(0)
  expect(await calls(page)).toMatchObject({ submitted: 0, taskCancels: 0 })
})

test('stopping the local scan cancels just the unsubmitted check and never replays it after navigation', async ({ page }) => {
  await openImport(page, 'slow')
  await button(page, '导入文件').click()
  const stop = button(page, '停止检查')
  await expect(stop).toBeEnabled()
  await expect(tasks(page)).toHaveCount(0)
  await stop.click()
  await expect(stop).toBeHidden()
  await checkPicker(page)
  await button(page, '全目').click()
  await button(page, '文献管理').click()
  await checkPicker(page)
  await expect(tasks(page)).toHaveCount(0)
  expect(await calls(page)).toMatchObject({
    preflightCalls: 1, submitted: 0, reviews: [], taskCancels: 1, cancelled: ['qa-preflight-1'],
  })
})

test('a narrow window with an open workspace can import a directory and control its tasks independently', async ({ page }) => {
  await page.setViewportSize({ width: 800, height: 900 })
  await openImport(page, 'ready')
  await button(page, '帮助与连接状态').click()
  await checkPicker(page)
  const directory = button(page, '导入目录')
  await directory.scrollIntoViewIfNeeded()
  await expect(directory).toBeInViewport({ ratio: 1 })
  await directory.click({ timeout: 3000 })
  await expect(tasks(page)).toHaveCount(2)
  await expect(page.getByRole('dialog')).toHaveCount(0)
  const first = page.locator('[data-task-id="job-7"]')
  const second = page.locator('[data-task-id="job-8"]')
  await button(first, '暂停文献 QA铁路交通').click({ timeout: 3000 })
  await expect(first.getByLabel('文献任务阶段', { exact: true })).toHaveText('已暂停')
  await expect(button(second, '暂停文献 QA教育资料')).toBeEnabled()
  await button(first, '继续文献 QA铁路交通').click({ timeout: 3000 })
  await button(second, '取消文献 QA教育资料').click({ timeout: 3000 })
  await expect(tasks(page)).toHaveCount(1)
  await expect(first).toBeVisible()
  await checkWidths(page)
  expect(await calls(page)).toMatchObject({
    chooseModes: ['directory'], preflightCalls: 1, submitted: 1, accepted: ['txt-1', 'md-1'], cancelled: ['job-8'],
  })
})
