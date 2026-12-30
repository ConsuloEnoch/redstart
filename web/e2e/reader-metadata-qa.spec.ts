import { expect, test, type Page } from '@playwright/test'
import { demoDocuments } from '../src/domain/catalogue'

const originalTitle = 'QA合成铁路交通资料'
const longText = `首段\n铁路\n${'史料阅读应当随着栏宽折行并保留原有文字。'.repeat(35)}\n${'UnbrokenHistoricalSource'.repeat(90)}\n${Array.from({ length: 80 }, (_, index) => `第${index + 1}段合成资料：${'交通与地方经济史料。'.repeat(10)}`).join('\n')}\n末行\n`

declare global {
  interface Window {
    __readerMetadataQa: {
      pageReads: number
      metadataWrites: number
      layout: any
    }
  }
}

test.beforeEach(async ({ page }, testInfo) => {
  // Keep each project's scale factor. This is browser viewport emulation, not
  // a Windows system-DPI check; widen narrow projects only to exercise both rails.
  const viewport = page.viewportSize()!
  if (viewport.width < 1280) {
    await page.setViewportSize({ width: 1440, height: viewport.height })
    testInfo.annotations.push({ type: 'viewport', description: `Browser viewport widened from ${viewport.width} to 1440px for real 420/620px divider drags; system DPI unchanged.` })
  }
  await page.route('**/reader-qa-source-*.*', route => route.fulfill({ contentType: 'text/plain; charset=utf-8', body: longText }))
  await page.addInitScript(({ base, text, title }) => {
    const generation = 'reader-metadata-qa', libraryPath = 'D:/synthetic-reader-metadata'
    const document = { ...base, id: 7, title, author: '合成责任者', publisher: '合成出版社', year: 1930, pages: 4, ocrDone: 4, body: '', searchPages: [] }
    const state = window.__readerMetadataQa = { pageReads: 0, metadataWrites: 0, layout: null }
    const library = { mode: 'ready', generation, path: libraryPath, name: '隔离合成阅读库', schema_version: 11, target_schema: 11, pending_migrations: [], counts: { documents: 1, pages: 4 }, warnings: [] }
    const idle = { task_id: null, state: 'idle', sequence: 0, completed: 0, total: 0, message: '', session_id: 'reader-fixture' }
    const files = ['.txt', '.md'].map((format, index) => ({ file_id: 12 + index, document_id: 7, title, name: `合成原件${format}`, format, bytes: text.length, generation, url: `${location.origin}/reader-qa-source-${12 + index}${format}` }))
    const copy = () => structuredClone(document)
    ;(window as any).shiliao = {
      host: { bootstrap: async () => ({ mode: 'electron', connected: true, renderer: 'synthetic-browser-fixture', version: 'qa', protocol: 1, trayReady: true, singleInstanceReady: true, error: '' }), reportReady: async () => ({ accepted: true }), onChanged: () => () => {} },
      tasks: { snapshot: async () => idle, onChanged: () => () => {} },
      workspace: { load: async () => ({ values: null, warning: '' }), save: async (value: any) => { state.layout = structuredClone(value.layout); return { saved: true } } },
      nativeViews: { reportBounds: async () => ({ accepted: 0 }) },
      libraries: { snapshot: async () => library, recent: async () => [] },
      imports: { ocrStatus: async () => ({ cpu_available: false, mode: 'synthetic', message: '不启动模型' }) },
      catalogue: {
        query: async (_generation: string, query: { keyword: string }) => ({ generation, rows: [copy()], ids: [7], total: 1, totalHits: query.keyword ? 2 : 0,
          hits: query.keyword ? { 7: { pages: [1, 4], labels: { 1: 'p.1*', 4: 'p.4*' }, snippet: '铁路合成命中', segments: [{ text: '铁路', hit: true }, { text: '合成命中', hit: false }] } } : {}, publication: [{ year: 1930 }], types: ['汇编'], tags: [] }),
        records: async () => ({ generation, rows: [copy()] }),
        page: async (_generation: string, _id: number, page: number) => {
          state.pageReads++
          const prefix = '首段\n', keyword = '铁路', tail = text.slice(prefix.length + keyword.length)
          return { generation, doc: copy(), page, label: page === 4 ? '十二' : null, status: 'done', segments: [{ text: prefix, hit: false }, { text: keyword, hit: true }, { text: tail, hit: false }], totalChars: text.length, nextOffset: text.length, textVersion: 'synthetic-v1' }
        },
        metadata: async (_generation: string, _id: number, fields?: Record<string, string>) => {
          if (!fields) return { title: document.title, author: document.author, publisher: document.publisher, pub_year: String(document.year), doc_type: document.type, pub_place: document.place, source_archive: document.archive, identifier: document.identifier, isbn: document.isbn, date_display: '' }
          state.metadataWrites++
          Object.assign(document, { title: fields.title, author: fields.author, publisher: fields.publisher, year: Number(fields.pub_year) || null, type: fields.doc_type, place: fields.pub_place, archive: fields.source_archive, identifier: fields.identifier, isbn: fields.isbn })
          return { updated: true, library }
        },
        sources: async () => ({ total: files.length, offset: 0, rows: files }),
      },
    }
  }, { base: demoDocuments[0], text: longText, title: originalTitle })
  await page.goto('/')
  await expect(page.locator('tr[data-row-id="7"] .title-cell strong')).toHaveText(originalTitle)
})

async function openFourthHit(page: Page) {
  await page.getByLabel('全文检索式').fill('铁路')
  await page.getByRole('button', { name: '检索', exact: true }).click()
  const hit = page.locator('tr[data-row-id="7"] .hit-pages').getByRole('button', { name: '打开原书 p.4* · 扫描 4', exact: true })
  await expect(hit).toHaveText('p.4*')
  await hit.click()
  await expect(page.getByLabel('文献扫描页')).toHaveValue('4')
  await expect(page.locator('.document-panel .reader-text')).toBeVisible()
  await page.getByRole('button', { name: '关闭命中导航', exact: true }).click()
  await expect(page.getByRole('dialog', { name: '命中页导航' })).toHaveCount(0)
}

async function dragReaderWidth(page: Page, width: number) {
  const dock = page.locator('.panel-dock'), divider = page.locator('.app-panel-splitter')
  const box = await divider.boundingBox(), before = await dock.boundingBox()
  if (!box || !before) throw new Error('Reading divider bounds are unavailable')
  const x = box.x + box.width / 2, y = box.y + Math.min(box.height / 2, 240)
  await page.mouse.move(x, y); await page.mouse.down()
  await page.mouse.move(x + before.width - width, y, { steps: 12 }); await page.mouse.up()
  await expect.poll(async () => Math.abs((await dock.boundingBox())!.width - width)).toBeLessThanOrEqual(2)
}

async function readerState(page: Page) {
  return page.evaluate(() => {
    const collect = (node: any): any[] => !node ? [] : node.type === 'group' ? node.tabs : [...collect(node.first), ...collect(node.second)]
    const tab = collect(window.__readerMetadataQa.layout?.root).find(tab => tab.kind === 'document')
    return tab ? { page: tab.state.page, scrollTop: tab.state.scrollTop, scrollLeft: tab.state.scrollLeft, searchContext: tab.state.searchContext, hitNavigator: tab.state.hitNavigator } : null
  })
}

async function editMetadata(page: Page) {
  await page.locator('tr[data-row-id="7"] .title-cell strong').click({ button: 'right' })
  await page.getByRole('menu', { name: '文献操作' }).getByRole('menuitem', { name: '修改元数据', exact: true }).click()
  const editor = page.getByRole('dialog', { name: '修改元数据', exact: true })
  await expect(editor.getByLabel('元数据题名', { exact: true })).toHaveValue(originalTitle)
  return editor
}

test('420/620px reading rails wrap long text and preserve page, highlights and scroll when original lines toggle', async ({ page }, testInfo) => {
  await openFourthHit(page)
  const body = page.locator('.document-panel .document-text'), text = page.locator('.document-panel .reader-text')
  const original = await text.textContent(), reads = await page.evaluate(() => window.__readerMetadataQa.pageReads)
  for (const width of [420, 620]) {
    await dragReaderWidth(page, width)
    await expect.poll(() => body.evaluate(element => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1)
    await body.evaluate(element => { element.scrollTop = 240; element.dispatchEvent(new Event('scroll')) })
    // Workspace persistence is intentionally debounced; wait for its acknowledgement.
    await expect.poll(() => readerState(page)).toMatchObject({ page: 4, scrollTop: 240 })
    const saved = await readerState(page)
    expect(saved?.page).toBe(4); expect(saved?.scrollTop).toBe(240)
    const toggle = page.locator('.document-panel').getByRole('button', { name: '保留原行', exact: true })
    await toggle.click(); await expect(toggle).toHaveAttribute('aria-pressed', 'true')
    await expect.poll(() => body.evaluate(element => element.scrollWidth - element.clientWidth)).toBeGreaterThan(100)
    await toggle.click(); await expect(toggle).toHaveAttribute('aria-pressed', 'false')
    await expect.poll(() => body.evaluate(element => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1)
    await expect(page.getByLabel('文献扫描页')).toHaveValue('4')
    await expect(text.locator('mark')).toHaveText('铁路')
    expect(await text.textContent()).toBe(original)
    expect(await readerState(page)).toEqual(saved)
    expect(await body.evaluate(element => element.scrollTop)).toBe(240)
    expect(await page.evaluate(() => window.__readerMetadataQa.pageReads)).toBe(reads)
    await page.screenshot({ path: testInfo.outputPath(`reader-wrap-${width}.png`) })
  }
})

test('metadata close, Escape and backdrop guard drafts; saving updates list, tab and live reader without page reads', async ({ page }, testInfo) => {
  await openFourthHit(page); await dragReaderWidth(page, 620)
  const body = page.locator('.document-panel .document-text')
  await body.evaluate(element => { element.scrollTop = 240; element.dispatchEvent(new Event('scroll')) })
  await expect.poll(() => readerState(page)).toMatchObject({ page: 4, scrollTop: 240 })
  const saved = await readerState(page), reads = await page.evaluate(() => window.__readerMetadataQa.pageReads)
  let editor = await editMetadata(page)
  await editor.getByLabel('元数据题名', { exact: true }).fill('QA未保存草稿')
  await editor.getByRole('button', { name: '关闭弹窗', exact: true }).click()
  const prompt = page.getByRole('alertdialog', { name: '保存元数据修改？', exact: true })
  for (const name of ['继续编辑', '放弃修改', '保存并关闭']) await expect(prompt.getByRole('button', { name, exact: true })).toBeVisible()
  await prompt.getByRole('button', { name: '继续编辑', exact: true }).click()
  await expect(editor.getByLabel('元数据题名', { exact: true })).toHaveValue('QA未保存草稿')
  await editor.getByLabel('元数据题名', { exact: true }).focus(); await page.keyboard.press('Escape')
  await expect(prompt).toBeVisible(); await prompt.getByRole('button', { name: '继续编辑', exact: true }).click()
  const bounds = await editor.boundingBox()
  if (!bounds) throw new Error('Metadata editor is unavailable')
  await page.mouse.click(Math.max(2, bounds.x - 16), bounds.y + 24)
  await expect(prompt).toBeVisible(); await prompt.getByRole('button', { name: '放弃修改', exact: true }).click()
  await expect(editor).toHaveCount(0)
  expect(await page.evaluate(() => window.__readerMetadataQa.metadataWrites)).toBe(0)
  editor = await editMetadata(page)
  const nextTitle = `QA保存后长题名：${'铁路交通与地方经济史料汇编'.repeat(5)}`
  await editor.getByLabel('元数据题名', { exact: true }).fill(nextTitle)
  await editor.getByLabel('元数据责任者', { exact: true }).fill('保存后的合成责任者')
  await editor.getByLabel('元数据出版年', { exact: true }).fill('1954')
  await editor.getByRole('button', { name: '关闭弹窗', exact: true }).click()
  await prompt.getByRole('button', { name: '保存并关闭', exact: true }).click()
  await expect(editor).toHaveCount(0)
  await expect(page.locator('tr[data-row-id="7"] .title-cell strong')).toHaveText(nextTitle)
  await expect(page.getByRole('tab', { name: nextTitle, exact: true })).toBeVisible()
  await expect(page.locator('.document-heading strong')).toHaveText(nextTitle)
  await expect(page.locator('.document-heading small')).toContainText('保存后的合成责任者 · 1954')
  await expect(page.getByLabel('文献扫描页')).toHaveValue('4')
  await expect(page.locator('.document-panel .reader-text mark')).toHaveText('铁路')
  expect(await readerState(page)).toEqual(saved)
  expect(await body.evaluate(element => element.scrollTop)).toBe(240)
  expect(await page.evaluate(() => window.__readerMetadataQa.pageReads)).toBe(reads)
  expect(await page.evaluate(() => window.__readerMetadataQa.metadataWrites)).toBe(1)
  await page.screenshot({ path: testInfo.outputPath('metadata-saved-reader.png') })
})

test('TXT and Markdown originals wrap by default and original-line toggles preserve the source text', async ({ page }, testInfo) => {
  await page.locator('tr[data-row-id="7"] .title-cell strong').click({ button: 'right' })
  await page.getByRole('menuitem', { name: '查看源文件', exact: true }).click()
  const picker = page.getByRole('dialog', { name: '查看源文件', exact: true })
  await picker.locator('.source-candidate-list > div').filter({ hasText: '合成原件.txt' }).getByRole('button', { name: '打开原件', exact: true }).click()
  await picker.getByRole('button', { name: '关闭条目操作', exact: true }).click()
  await dragReaderWidth(page, 420)
  const source = page.locator('.source-panel'), body = source.locator('.source-actual-content')
  for (const format of ['.txt', '.md']) {
    if (format === '.md') await source.getByRole('button', { name: '合成原件.md', exact: true }).click()
    await expect(source.locator('pre')).toHaveText(longText)
    const toggle = source.getByRole('button', { name: '保留原行', exact: true })
    await expect(toggle).toHaveAttribute('aria-pressed', 'false')
    await expect.poll(() => body.evaluate(element => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1)
    await toggle.click(); await expect(toggle).toHaveAttribute('aria-pressed', 'true')
    await expect.poll(() => body.evaluate(element => element.scrollWidth - element.clientWidth)).toBeGreaterThan(100)
    await toggle.click(); await expect(toggle).toHaveAttribute('aria-pressed', 'false')
    expect(await source.locator('pre').textContent()).toBe(longText)
  }
  await page.screenshot({ path: testInfo.outputPath('source-text-wrap.png') })
})

test('兼容阅览在正文衬线字体迟到时保持已记录的滚动位置', async ({ page }) => {
  let release!: () => void
  const ready = new Promise<void>(resolve => { release = resolve })
  let fontRequested = false
  await page.route('**/NotoSerifSC-*.ttf', async route => {
    fontRequested = true
    await ready
    await route.continue()
  })
  const body = page.locator('.document-panel .document-text')
  try {
    await openFourthHit(page)
    await expect.poll(() => fontRequested).toBe(true)
    await body.evaluate(element => { element.scrollTop = 240 })
    await expect.poll(() => readerState(page)).toMatchObject({ page: 4, scrollTop: 240 })
  } finally {
    release()
  }
  await page.evaluate(async () => {
    await document.fonts.ready
    await new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())))
  })
  expect(await body.evaluate(element => element.scrollTop)).toBe(240)
  expect(await readerState(page)).toMatchObject({ page: 4, scrollTop: 240 })
})
