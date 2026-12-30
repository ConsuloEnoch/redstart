import { expect, test, type Page, type TestInfo } from '@playwright/test'
import { openImport } from '../e2e/import-preflight'

async function capture(page: Page, info: TestInfo, name: string) {
  await page.mouse.move(0, 0)
  await page.evaluate(() => document.fonts.ready.then(() => undefined))
  const overflow = await page.evaluate(() =>
    Array.from(document.querySelectorAll(
      'html,.main-area,.document-import-layout,.document-import-list,.document-import-settings,.document-task-list,.task-row,[role="dialog"]',
    )).filter(node => node.scrollWidth > node.clientWidth + 1).map(node => node.className),
  )
  expect(overflow).toEqual([])
  await info.attach(name, {
    body: await page.screenshot({ path: info.outputPath(name + '.png'), animations: 'disabled' }),
    contentType: 'image/png',
  })
}

test('直接导入 · 初始入口与任务在同一页，单篇自动入队', async ({ page }, info) => {
  await openImport(page, 'ready')
  const layout = page.locator('.document-import-layout')
  const file = layout.getByRole('button', { name: '导入文件', exact: true })
  const directory = layout.getByRole('button', { name: '导入目录', exact: true })
  await expect(file).toHaveCSS('height', '40px')
  await expect(directory).toHaveCSS('height', '40px')
  await expect(layout.getByRole('combobox', { name: '目录拆篇方式' })).toHaveText('每文件一篇')
  await expect(layout.getByRole('table')).toHaveCount(0)
  await expect(layout.getByLabel('导入摘要')).toHaveCount(0)
  await expect(layout.getByRole('button', { name: /预填|排序|批填|重新检查/ })).toHaveCount(0)
  await expect(layout.getByRole('group', { name: '文献任务状态筛选' })).toHaveCount(0)
  await capture(page, info, 'direct-import')
  const list = (await layout.locator('.document-import-list').boundingBox())!
  const settings = (await layout.locator('.document-import-settings').boundingBox())!
  const tasks = (await layout.locator('.document-import-tasks').boundingBox())!
  const width = (await layout.boundingBox())!.width
  expect(Math.abs(list.x - tasks.x)).toBeLessThanOrEqual(1)
  if (width >= 1080) {
    expect(Math.abs(settings.width - 352)).toBeLessThanOrEqual(1)
    expect(Math.abs(settings.y - list.y)).toBeLessThanOrEqual(1)
    expect(Math.abs(tasks.y - list.y - list.height - 24)).toBeLessThanOrEqual(1)
  } else {
    expect(settings.y).toBeGreaterThanOrEqual(list.y + list.height - 1)
    expect(tasks.y).toBeGreaterThanOrEqual(settings.y + settings.height - 1)
  }
  await file.click()
  const row = layout.getByRole('article', { name: '文献任务 QA铁路交通' })
  await expect(row).toBeVisible()
  await expect(row.getByRole('button', { name: '暂停文献 QA铁路交通' })).toHaveCSS('height', '32px')
  await expect(row.getByRole('button', { name: '取消文献 QA铁路交通' })).toHaveCSS('height', '32px')
  await expect(layout.getByRole('table')).toHaveCount(0)
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(file).toBeEnabled()
  await row.scrollIntoViewIfNeeded()
  await capture(page, info, 'import-running')
  await row.getByRole('button', { name: '暂停文献 QA铁路交通' }).click()
  await expect(row.getByRole('button', { name: '继续文献 QA铁路交通' })).toBeEnabled()
  await capture(page, info, 'import-paused')
  await row.getByRole('button', { name: '继续文献 QA铁路交通' }).click()
  await expect(row.getByRole('button', { name: '暂停文献 QA铁路交通' })).toBeEnabled()
  expect(await page.evaluate(() => (window as any).__reviewQA.submitted)).toBe(1)
})

test('可选 OCR 用量预览与原请求、批次用量及任务搜索', async ({ page }, info) => {
  await openImport(page, 'ready')
  await page.getByRole('checkbox', { name: '提交前估算 OCR 用量' }).click()
  await page.getByRole('button', { name: '导入文件', exact: true }).click()
  const preview = page.getByRole('dialog', { name: '核对导入用量' })
  await expect(preview).toContainText('预计发送 100 页')
  await preview.getByLabel('试算单价').fill('0.015')
  await expect(preview).toContainText('1.50 元')
  expect(await page.evaluate(() => (window as any).__reviewQA.submitted)).toBe(0)
  await capture(page, info, 'ocr-review')
  await preview.getByRole('button', { name: '提交所列文献' }).click()
  await expect(preview).toBeHidden()
  await page.getByRole('button', { name: '搜索任务', exact: true }).click()
  const search = page.getByLabel('搜索文献任务')
  await search.fill('未选择的文献')
  await expect(page.getByText('没有符合条件的文献任务。')).toBeVisible()
  await search.press('Escape')
  await expect(page.getByRole('article', { name: '文献任务 QA铁路交通' })).toBeVisible()
  await page.getByRole('button', { name: 'OCR 用量', exact: true }).click()
  const usage = page.getByRole('dialog', { name: '按批次核对 OCR 用量' })
  await expect(usage).toContainText('结果未明 1 片')
  await expect(usage).toContainText('复用 2 片')
  await expect(usage).toContainText('合计 32.00 MiB · 最大 6.00 MiB')
  await expect(usage).toContainText('从版面补入 7 条脚注或刊印出处')
  await expect(usage).toContainText('建议核对 3 页')
  await expect(usage).toContainText('文献 #12 的扫描第 35 页')
  await capture(page, info, 'ocr-usage')
  await page.keyboard.press('Escape')
  expect(await page.evaluate(() => (window as any).__reviewQA.submitted)).toBe(1)
})

test('入库向量化 · 正文和空白分开试算，确认前不创建任务', async ({ page }, info) => {
  await openImport(page, 'vectors')
  await page.getByRole('button', { name: '向量化设置' }).click()
  await expect(page.getByLabel('文本切块预览')).toContainText('800 字符')
  await page.getByRole('checkbox', { name: '提交前估算向量用量' }).click()
  await capture(page, info, 'vector-import-settings')
  await page.getByRole('button', { name: '导入文件', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '核对导入用量' })
  await expect(dialog).toContainText('预计 4 块、1 批')
  await expect(dialog).toContainText('可用正文 3 页，跳过空白 1 页')
  await expect(dialog.getByLabel('试算单价')).toHaveCount(0)
  await expect(dialog).not.toContainText('预计 OCR 费用')
  await expect(dialog).not.toContainText('选中 0 页')
  expect(await page.evaluate(() => (window as any).__reviewQA.submitted)).toBe(0)
  await expect(dialog.getByRole('button', { name: '提交所列文献' })).toBeInViewport({ ratio: 1 })
  await capture(page, info, 'vector-import-preview')
  await dialog.getByRole('button', { name: '提交所列文献' }).click()
  await expect(dialog).toBeHidden()
  expect(await page.evaluate(() => (window as any).__reviewQA.submitted)).toBe(1)
})

test('混合目录 · 按文件分篇并核对已入队来源与跳过的辅助文件', async ({ page }, info) => {
  await openImport(page, 'directory')
  const picker = page.getByRole('button', { name: '导入目录', exact: true })
  await picker.click()
  const dialog = page.getByRole('dialog', { name: '目录导入结果' })
  await expect(dialog).toContainText('2 篇已加入任务')
  await expect(dialog).toContainText('已跳过 3 项')
  await expect(dialog).toContainText('资料汇编/第1册/.lock')
  await expect(dialog).toContainText('资料汇编/第2册/.lock')
  await expect(dialog).toContainText('资料汇编/第1册/QA铁路交通.txt')
  await expect(dialog).toContainText('资料汇编/第2册/QA教育资料.md')
  await expect(dialog.getByRole('button', { name: '返回导入' })).toBeInViewport({ ratio: 1 })
  await capture(page, info, 'import-mixed-directory')
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  await expect(picker).toBeFocused()
  expect(await page.evaluate(() => (window as any).__reviewQA)).toMatchObject({
    submitted: 1, folderModes: ['by_file'], accepted: ['txt-1', 'md-1'],
  })
})

test('直接导入 · 检查中停止后立即返回，切页不重放', async ({ page }, info) => {
  await openImport(page, 'slow')
  const file = page.getByRole('button', { name: '导入文件', exact: true })
  await file.click()
  const stop = page.getByRole('button', { name: '停止检查' })
  await expect(stop).toBeEnabled()
  await expect(file).toBeDisabled()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await capture(page, info, 'checking')
  await stop.click()
  await expect(file).toBeEnabled()
  await expect(stop).toHaveCount(0)
  await page.getByRole('button', { name: '任务历史', exact: true }).click()
  await page.getByRole('button', { name: '导入文献', exact: true }).click()
  await expect(file).toBeEnabled()
  await expect(page.getByRole('table')).toHaveCount(0)
  await expect(page.getByRole('dialog')).toHaveCount(0)
  expect(await page.evaluate(() => (window as any).__reviewQA)).toMatchObject({
    preflightCalls: 1, submitted: 0, taskCancels: 1,
  })
})
