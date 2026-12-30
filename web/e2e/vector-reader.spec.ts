import { expect, test } from '@playwright/test'
import { installReaderLibrary } from './reader-fixture'
import { overlapBatch, passageResult, readyStatus } from './vector-fixture'

test('同一期同版的两个命中和折叠片段分别定位到对应正文范围', async ({ page }) => {
  const result = passageResult()
  const { title, author } = result.rows[0].document
  await installReaderLibrary(page, { title, author, keyword: '铁路' })
  await page.goto('/')
  await expect(page.locator('tbody tr').first()).toContainText(title)
  const status = readyStatus('reader-browser-qa')
  result.generation = status.generation
  const [first, second] = result.rows.map(row => row.bestPassage.text)
  const text = '合成日报第七期本埠消息。' + first
  const fullPage = text.padEnd(216, '　') + second
  for (const row of result.rows) {
    row.docId = row.document.id = 1
    row.document.uuid = 'document-one'
    Object.assign(row.bestPassage.spans[0], {
      libraryUuid: 'library-one', documentUuid: 'document-one', pageUuid: 'page-1',
      docId: 1, pageId: 1, textVersion: '1'.padStart(64, '0'),
    })
  }
  const overlap = overlapBatch(result)
  await page.evaluate(({ fullPage, status, result, overlap }) => {
    const { state } = (window as any).__readerQa
    state.pages[1].text = fullPage
    state.formats = { 1: 'plain' }
    ;(window as any).shiliao.vector = {
      status: async () => ({ ok: true, result: status }),
      search: async () => ({ ok: true, result }),
      passages: async () => ({ ok: true, result: overlap }),
    }
  }, { fullPage, status, result, overlap })

  await page.getByRole('tab', { name: '向量检索' }).click()
  const workspace = page.getByTestId('vector-search-workspace')
  await workspace.getByRole('button', { name: '按片段', exact: true }).click()
  await workspace.getByLabel('向量检索问题').fill(result.query)
  await workspace.getByRole('button', { name: '向量检索', exact: true }).click()
  const reports = workspace.locator('[data-vector-row]')
  await expect(reports).toHaveCount(2)
  await reports.nth(1).press('Enter')
  const highlight = page.locator('.reader-session:visible .cm-content .reader-search-hit')
  await expect(highlight).toHaveText(second)
  await reports.first().getByRole('button', { name: /第 2 版/ }).click()
  await expect(highlight).toHaveText(first)
  await reports.first().press('Space')
  await workspace.locator('[data-vector-expanded]').getByRole('button', { name: /第 2 版/ }).click()
  await expect(highlight).toHaveText(overlap.passages[0].text)
  await expect(page.locator('.reader-dock-tab')).toHaveCount(1)
})
