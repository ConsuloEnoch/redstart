import { expect, test, type Page, type TestInfo } from '@playwright/test'
import { defaultIngestion } from '../src/domain/ingestion'
import { example, start } from './library-fixture'

async function check(page: Page, info: TestInfo, name: string) {
  await page.mouse.move(0, 0)
  await page.evaluate(() => document.fonts.ready.then(() => undefined))
  expect(await page.locator('html, .workspace, [role="dialog"], [aria-label="本地 OCR 试算"]').evaluateAll(
    nodes => nodes.filter(node => node.scrollWidth > node.clientWidth + 1).map(node => node.className),
  )).toEqual([])
  await info.attach(name, {
    body: await page.screenshot({ path: info.outputPath(name + '.png'), animations: 'disabled' }),
    contentType: 'image/png',
  })
}

test('待 OCR · 按当前检索结果限量补缺，试算未提交且改动后失效', async ({ page }, info) => {
  await start(page, 'ready', false, example, true)
  await expect(page.locator('tbody tr')).toHaveCount(3)
  await page.evaluate(config => {
    const api = window.shiliao!
    const service = { id: 'scan', name: '馆藏扫描件解析', type: 'ocr', enabled: true, revision: 'one',
      provider: 'paddleocr', protocol: 'paddleocr-api', model: 'PP-StructureV3',
      base_url: 'https://synthetic.invalid', capabilities: { supports_page_range: true, max_pages_per_request: 200 } }
    Object.assign(api, { modelServices: {
      list: async () => ({ services: [service], errors: [] }), presets: async () => [],
    } })
    config.parser.model_id = service.id
    api.imports.defaults = async generation => ({ generation, config, index_space_id: null })
    api.catalogue.submitProcess = async () => { throw Error('试算不应提交') }
    api.catalogue.previewOcr = async (generation, ids, options) => {
      window.__libraryQa.calls.push({ action: 'local-preview', args: [ids, options] })
      return {
        task_id: 'trial', library_generation: generation, kind: 'ocr-preview', state: 'done',
        message: '完成', completed: 1, total: 1, sequence: 1,
        result: { ocr_preview: {
          generation, token: 'trial-only', model: service.model, eligible_documents: 1, skipped_documents: 0,
          excluded_documents: 0, excluded: [], target_pages: 122, selected: 136, protected: 11,
          local: 14, cached: 6, resumable: 2, unknown: 0, planned: 100, fragments: 8, seconds: 95,
        } },
      }
    }
  }, defaultIngestion())
  await page.getByRole('button', { name: '待 OCR', exact: true }).click()
  const pending = page.getByRole('dialog', { name: '筛选待 OCR 文献' })
  await expect(pending).toContainText('待补 2 部')
  await expect(pending).toContainText('5 页识别失败')
  const limit = pending.getByLabel('本次处理篇数', { exact: false })
  await limit.fill('3')
  await expect(pending.getByRole('button', { name: '设置补 OCR' })).toBeDisabled()
  await limit.fill('1')
  await check(page, info, 'ocr-filter')
  await pending.getByRole('button', { name: '设置补 OCR' }).click()
  const dialog = page.getByRole('dialog', { name: '补 OCR / 文档解析' })
  await dialog.getByRole('button', { name: '试算 OCR 用量' }).click()
  await expect(dialog).toContainText('预计新发送 100 页')
  await dialog.getByLabel('试算单价（元／页）').fill('0.015')
  const total = dialog.getByText('预计费用 约 1.50 元')
  await expect(total).toBeInViewport()
  await expect(dialog).toContainText('预计耗时 约 2 分钟')
  await expect(dialog.getByRole('button', { name: '创建 1 个文献任务' })).toBeInViewport({ ratio: 1 })
  const calls = await page.evaluate(() => window.__libraryQa.calls.filter(c => c.action === 'local-preview'))
  expect(calls).toHaveLength(1)
  expect(calls[0]?.args[0]).toEqual([2])
  expect(calls[0]?.args[1]).not.toHaveProperty('remote_confirmed')
  await check(page, info, 'ocr-supplement')
  await dialog.getByLabel('OCR 处理方式').click()
  await page.getByRole('option', { name: '仅重试失败页' }).click()
  await expect(total).toHaveCount(0)
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
})
