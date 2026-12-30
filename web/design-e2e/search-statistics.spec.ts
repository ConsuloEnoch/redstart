import { expect, test } from '@playwright/test'
import { start } from './library-fixture'

test('普通检索 · 词次超限保留命中页，圈定后恢复统计', async ({ page }, info) => {
  await start(page, 'ready')
  await expect(page.locator('tr[data-row-id="1"]')).toBeVisible()
  await page.evaluate(() => {
    const api = window.shiliao!
    const query = api.catalogue.query
    api.catalogue.query = async (generation, criteria, scope, offset, limit, sort, descending) => {
      const base = await query(generation, criteria, scope, offset, limit, sort, descending)
      const ids = scope ?? Array.from({ length: 4097 }, (_, index) => index + 1)
      const limited = ids.length > 4096
      const rows = ids.slice(offset, offset + limit).map(id => ({
        ...base.rows[0]!, id, title: '运河漕运档案 · 第 ' + id + ' 册',
      }))
      const hit = { pages: [1], labels: {}, snippet: '运河漕运与运河水务', segments: [] }
      return {
        ...base, rows, ids, total: ids.length, totalHits: ids.length,
        hits: Object.fromEntries(rows.map(row => [row.id, hit])),
        statistics: {
          epoch: 'snapshot', queryKey: 'canal', complete: false, limited, totalOccurrences: null,
          documents: limited ? [] : ids.map(id => ({ id, revision: 1 })), ready: {},
        },
      }
    }
    Object.assign(api, { reader: {
      request: async (_operation: string, target: { doc_id: number }) => ({
        docId: target.doc_id, documentRevision: 1, count: 2, pages: [1], paragraphs: 1,
        matches: true, terms: [{ text: '运河', count: 2 }],
      }),
    } })
  })
  const input = page.getByLabel('全文检索式')
  await input.fill('运河')
  await input.press('Enter')
  const summary = page.locator('.search-results-summary')
  const row = page.locator('tr[data-row-id="1"]')
  const sort = page.getByRole('button', { name: '命中次数', exact: true })
  await expect(summary).toContainText('4097 部文献')
  await expect(summary).toContainText('4097 个命中页')
  await expect(summary).not.toContainText('次关键词出现')
  await expect(summary.getByRole('alert')).toContainText(/未统计.*4096.*缩小范围/)
  await expect(summary.getByRole('button')).toHaveCount(0)
  await expect(row.locator('.occurrence-total')).toHaveText('未统计')
  await expect(sort).toBeDisabled()
  await expect(page.getByRole('button', { name: '命中页数', exact: true })).toBeEnabled()

  async function capture(name: string) {
    await page.evaluate(() => document.fonts.ready.then(() => undefined))
    await summary.scrollIntoViewIfNeeded()
    expect(await page.getByRole('main').evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
    await info.attach(name, {
      body: await page.screenshot({ path: info.outputPath(name + '.png'), animations: 'disabled' }),
      contentType: 'image/png',
    })
  }
  await capture('词次超限')
  await row.getByRole('checkbox').check()
  await page.getByRole('button', { name: '在所选中检索' }).click()
  await expect(summary).toContainText('1 部文献')
  await expect(summary).toContainText('1 个命中页')
  await expect(summary).toContainText('2 次关键词出现')
  await expect(summary.getByRole('alert')).toHaveCount(0)
  await expect(row.locator('.occurrence-total')).toHaveText('2')
  await expect(sort).toBeEnabled()
  await capture('圈定后统计')
})


test('普通检索 · 大库同页批量统计超过四千篇仍可排序', async ({ page }, info) => {
  await start(page, 'ready')
  await expect(page.locator('tr[data-row-id="1"]')).toBeVisible()
  await page.evaluate(() => {
    const api = window.shiliao!
    const original = api.catalogue.query
    const total = 130000
    const ids = Array.from({ length: total }, (_, i) => i + 1)
    let finished = false
    api.catalogue.query = async (generation, criteria, scope, offset, limit, sort, descending) => {
      const base = await original(generation, criteria, scope, offset, limit, sort, descending)
      const rows = ids.slice(offset, offset + limit).map(id => ({ ...base.rows[0]!, id, title: '月报第 ' + id + ' 期' }))
      const hit = { pages: [1], labels: {}, snippet: '关税调查与关税调整', segments: [] }
      const ready = Object.fromEntries(rows.filter(r => finished || r.id > 1).map(r => [r.id, {
        docId: r.id, count: 2, terms: [{ text: '关税', count: 2 }], paragraphs: 1, pages: [1], matches: true,
      }]))
      return {
        ...base, rows, ids, total, totalHits: total, publication: [{ year: 1935, count: total }],
        hits: Object.fromEntries(rows.map(row => [row.id, hit])),
        statistics: {
          epoch: 'e', queryKey: 'q', batchMode: true, totalDocs: total, completedDocs: finished ? total : total - 1,
          completedOccurrences: finished ? total * 2 : (total - 1) * 2, documents: [], ready, limited: false,
          complete: finished, totalOccurrences: finished ? total * 2 : null,
          ...(finished ? { pendingIds: [] } : { pendingMask: btoa(String.fromCharCode(1) + String.fromCharCode(0).repeat(total / 8 - 1)) }),
        },
      }
    }
    Object.assign(api, { reader: {
      request: async (_operation: string, params: { doc_ids: number[] }) => {
        if (params.doc_ids.length !== 1 || params.doc_ids[0] !== 1) throw new Error('待统计范围有误')
        finished = true
        return { epoch: 'e', queryKey: 'q', counts: { 1: { count: 2, terms: [], termRefs: [[0, 2]] } }, termTable: ['关税'] }
      },
    } })
  })
  const input = page.getByLabel('全文检索式')
  await input.fill('关税')
  await input.press('Enter')
  const summary = page.locator('.search-results-summary')
  await expect(summary).toContainText('130000 部文献')
  await expect(summary).toContainText('130000 个命中页')
  await expect(summary).toContainText('260000 次关键词出现')
  const scale = page.locator('.timeline-chart g text')
  await expect(scale).toHaveText(['0', '65000', '130000'])
  await expect.poll(() => scale.evaluateAll(labels => Math.min(...labels.map(label =>
    label.getBoundingClientRect().left - label.closest('svg')!.getBoundingClientRect().left
  )))).toBeGreaterThanOrEqual(0)
  await expect(page.locator('tr[data-row-id="1"] .occurrence-total')).toHaveText('2')
  await page.getByRole('button', { name: '命中次数', exact: true }).click()
  await expect(summary).toContainText('260000 次关键词出现')
  await expect(page.getByRole('main')).toBeVisible()
  expect(await page.getByRole('main').evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  await info.attach('大库词次排序', {
    body: await page.screenshot({ path: info.outputPath('大库词次排序.png'), animations: 'disabled' }),
    contentType: 'image/png',
  })
})
