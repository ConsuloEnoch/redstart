import { expect, type Locator, type Page } from '@playwright/test'

export { desktopAppArgs, desktopExecutable } from '../scripts/desktop-executable.mjs'

/** Select through the modal's portaled list, using the stored enum rather than translated copy. */
export async function selectModelChoice(dialog: Locator, label: '模型类型' | '模型平台', value: string) {
  const trigger = dialog.getByRole('combobox', { name: label, exact: true })
  await trigger.click()
  await dialog.page().locator(`[role="option"][data-value=${JSON.stringify(value)}]`).click()
  await expect(trigger).toHaveAttribute('aria-expanded', 'false')
}

/** Open the visible business section without changing its independent enable switch. */
export async function expandImportSettings(page: Page, scope: 'ocr' | 'embedding') {
  const trigger = page.getByRole('button', {
    name: scope === 'ocr' ? 'OCR / 文档解析设置' : '向量化设置', exact: true,
  })
  if (await trigger.count() && await trigger.getAttribute('aria-expanded') === 'false') await trigger.click()
}

async function revealImportField(page: Page, label: string) {
  if (['解析模型', 'OCR模式', '文档语言', '处理范围', '原文件页码', '调用分片', '每片页数'].includes(label)) {
    await expandImportSettings(page, 'ocr')
    if (['调用分片', '每片页数'].includes(label)) {
      const advanced = page.getByRole('button', { name: '高级 OCR 设置', exact: true })
      if (await advanced.count() && await advanced.getAttribute('aria-expanded') === 'false') await advanced.click()
    }
  }
  if (['向量模型', '业务向量维度', '文本切块', '文本切块大小', '文本重叠大小'].includes(label)) await expandImportSettings(page, 'embedding')
}

/** Exercise the visible production control; service values remain opaque IDs. */
export async function selectImportValue(page: Page, label: string, value: string) {
  await revealImportField(page, label)
  const control = page.getByLabel(label, { exact: true })
  if (await control.evaluate(element => element.tagName === 'SELECT')) {
    await control.selectOption(value)
    return
  }
  await control.click()
  await page.locator(`[role="option"][data-value=${JSON.stringify(value || (['向量模型', '解析模型'].includes(label) ? '0' : 'none'))}]`).click()
}

export async function expectImportValue(page: Page, label: string, value: string) {
  await revealImportField(page, label)
  const control = page.getByLabel(label, { exact: true })
  if (await control.evaluate(element => element.tagName === 'SELECT')) {
    await expect(control).toHaveValue(value)
    return
  }
  await control.click()
  await expect(page.locator(`[role="option"][data-value=${JSON.stringify(value || (['向量模型', '解析模型'].includes(label) ? '0' : 'none'))}]`)).toHaveAttribute('data-state', 'checked')
  await page.keyboard.press('Escape')
}

export async function setImportToggle(page: Page, label: string, checked: boolean) {
  const control = page.getByLabel(label, { exact: true })
  if (await control.evaluate(element => element.tagName === 'INPUT')) await control.setChecked(checked)
  else if (await control.getAttribute('aria-checked') !== String(checked)) await control.click()
  await expect(control).toBeChecked({ checked })
}

export async function importSource(page: Page, source: string) {
  const modern = await page.evaluate(() => !!window.shiliao!.imports.submit)
  const previousIds = modern
    ? await page.evaluate(async () => (await window.shiliao!.tasks.list!()).rows.map(row => row.task_id))
    : []
  await page.evaluate(file => window.shiliao!.host.registerPathsForTest!([file], 'file'), source)
  await page.getByRole('button', { name: modern ? '导入文件' : '选择文件…', exact: true }).click()
  if (modern) {
    await expect.poll(() => page.evaluate(async ids => {
      const { rows } = await window.shiliao!.tasks.list!()
      return rows.filter(row => row.kind === 'ingest' && !ids.includes(row.task_id)).length
    }, previousIds)).toBe(1)
    await expect(page.getByRole('button', { name: '导入文件', exact: true })).toBeEnabled()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect(page.locator('.document-import-table')).toHaveCount(0)
  } else {
    await page.getByRole('button', { name: /^(开始|刷新)预检$/ }).click()
    await expect(page.locator('.import-plan table')).toBeVisible()
    await expect(page.locator('.import-estimate-summary')).not.toContainText('—')
    const confirm = page.getByRole('button', { name: '确认导入 1 部', exact: true })
    await expect(confirm).toBeEnabled()
    await confirm.click()
  }
}

export function documentTask(page: Page, title: string): Locator {
  return page.getByRole('article', { name: `文献任务 ${title}`, exact: true })
}
