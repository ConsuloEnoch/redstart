import { expect, test } from '@playwright/test'

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    const generation = 'synthetic-dockview', path = 'D:/synthetic-dockview'
    const doc = { id: 1, uuid: 'document-one', title: '合成阅览文献', author: '合成作者', publisher: '合成出版社', place: '', archive: '', identifier: '', isbn: '',
      type: '合成资料', year: 1930, pages: 3, ocrDone: 3, vectorDone: 0, vectorEligible: 3, vectorSkipped: 0, vectorPartial: 0, vectorComplete: false,
      tag: '', tags: [], confirmed: false, body: '', searchPages: [] }
    const idle = { task_id: null, state: 'idle', sequence: 0, completed: 0, total: 0, message: '合成空闲' }
    const query = async () => ({ generation, rows: [doc], total: 1, ids: [1], totalHits: 0, hits: {}, publication: [{ year: 1930 }], types: [], tags: [] })
    const read = async (_generation: string, _docId: number, pageNo: number) => ({ generation, doc, page: pageNo, label: null, status: 'done',
      segments: [{ text: `合成正文第${pageNo}页。用于验证标签、分栏与阅读位置。`, hit: false }], totalChars: 28, nextOffset: 28,
      textVersion: 'a'.repeat(64), pageId: pageNo, pageUuid: `page-${pageNo}`, documentUuid: 'document-one', libraryUuid: 'library-one', textFormat: 'plain', sourceRefs: [] })
    const reports: unknown[][] = []
    ;(window as any).__nativeReports = reports
    const pageRequests: number[] = []
    ;(window as any).__readerPageRequests = pageRequests
    const ready = { mode: 'ready', generation, path, libraryUuid: 'library-one', name: '合成阅览库',
      schema_version: 12, target_schema: 12, pending_migrations: [], counts: { documents: 1 }, warnings: [] }
    ;(window as any).shiliao = {
      host: { bootstrap: async () => ({ mode: 'electron', connected: true, renderer: 'electron-chromium', version: '0.5.0a3', trayReady: true, singleInstanceReady: true, protocol: 1, error: '' }),
        reportReady: async () => ({ accepted: true }), onChanged: () => () => {}, diagnostics: async () => ({}) },
      tasks: { snapshot: async () => idle, onChanged: () => () => {}, list: async () => ({ rows: [] }), documents: async () => ({ generation, rows: [], total: 0, offset: 0 }) },
      workspace: { load: async () => ({ values: JSON.parse(localStorage.getItem('synthetic-workspace') || 'null'), warning: '' }),
        save: async (values: unknown) => { localStorage.setItem('synthetic-workspace', JSON.stringify(values)); return { saved: true } } },
      libraries: {
        snapshot: async () => localStorage.getItem('synthetic-library-closed') === '1'
          ? { ...ready, mode: 'none', generation: 'unopened', path: null, libraryUuid: null }
          : ready,
        open: async () => { localStorage.removeItem('synthetic-library-closed'); return ready },
        recent: async () => [{ id: 'synthetic-library', name: ready.name, displayPath: path, kind: 'library', available: true }],
      },
      imports: { ocrStatus: async () => ({ cpu_available: false, mode: 'paused', loaded: false, message: '合成测试' }), pending: async () => ({ rows: [], total: 0, offset: 0 }) },
      catalogue: { query, records: async () => ({ generation, rows: [doc] }), page: read, sources: async () => ({ total: 0, offset: 0, rows: [] }) },
      nativeViews: { reportBounds: async (items: unknown[]) => { reports.push(items); return { accepted: items.length } } },
      reader: { onFlushRequested: () => () => {}, onChanged: () => () => {}, cancel: async () => ({ cancelled: true }), request: async (operation: string, params: any) => {
        if (operation === 'page') { pageRequests.push(params.page); return read(generation, params.doc_id, params.page) }
        if (operation === 'changes') return { generation, token: 'synthetic-token' }
        if (operation === 'identity') return { libraryUuid: 'library-one', doc: { id: 1, uuid: 'document-one', title: doc.title }, pages: [1, 2, 3].map(number => ({ id: number, pageId: number, pageNo: number, uuid: `page-${number}`, pageUuid: `page-${number}`, textVersion: 'a'.repeat(64) })), total: 3, offset: 0, nextOffset: 3 }
        if (operation === 'previous') return { available: false }
        if (operation === 'draft-put') return { saved: true }
        return { generation, rows: [], total: 0, offset: 0, nextOffset: 0 }
      } },
    }
  })
  await page.goto('/')
  await expect(page.locator('tbody tr').first()).toContainText('合成阅览文献')
})

test('现代工作区展开、真实横竖分栏、拖放和v2恢复', async ({ page }, testInfo) => {
  await page.getByRole('button', { name: '显示工作区', exact: true }).click()
  await expect(page.locator('.reader-dock-tab')).toHaveCount(1)
  await expect(page.locator('.reader-session:visible .cm-content')).toContainText('合成正文第1页')
  await page.locator('.main-area').evaluate(element => { element.setAttribute('data-retained', 'same-main') })
  await page.locator('.reader-dock-tab').first().click({ button: 'right' })
  await page.getByRole('menuitem', { name: '复制本标签页', exact: true }).click()
  await expect(page.locator('.reader-dock-tab')).toHaveCount(2)
  await expect(page.locator('.reader-group-actions')).toHaveCount(1)
  await expect(page.locator('.reader-session:visible .cm-content')).toContainText('合成正文第1页')
  await page.getByRole('button', { name: '关闭 合成阅览文献', exact: true }).last().click()
  await expect(page.locator('.reader-dock-tab')).toHaveCount(1)
  await expect(page.locator('.main-area')).toBeVisible()
  await page.getByRole('button', { name: '展开阅览工作区', exact: true }).click()
  await expect(page.locator('.main-area')).toBeHidden()
  await expect(page.getByLabel('主导航')).toBeVisible()
  await expect(page.locator('.main-area')).toHaveAttribute('data-retained', 'same-main')
  await page.getByRole('button', { name: '向右新建分栏', exact: true }).first().click()
  await page.getByRole('button', { name: '向下新建分栏', exact: true }).first().click()
  await expect(page.locator('.reader-group-actions')).toHaveCount(3)
  await page.screenshot({ path: testInfo.outputPath('dockview-expanded.png') })
  const tabs = page.locator('.reader-dock-tab')
  await tabs.nth(1).dragTo(tabs.nth(2), { sourcePosition: { x: 24, y: 16 }, targetPosition: { x: 24, y: 16 } })
  await expect(page.locator('.reader-group-actions')).toHaveCount(2)
  await page.getByRole('button', { name: '返回侧边阅览', exact: true }).click()
  await expect(page.locator('.main-area')).toBeVisible()
  await page.locator('tbody tr').first().dragTo(page.locator('.reader-dock-tab').last(), { sourcePosition: { x: 120, y: 20 }, targetPosition: { x: 24, y: 16 } })
  await expect(page.locator('.reader-dock-title').filter({ hasText: '合成阅览文献' })).toHaveCount(2)
  await expect.poll(() => page.evaluate(() => {
    const layout = JSON.parse(localStorage.getItem('synthetic-workspace') || '{}').layout
    return layout?.version === 2 ? layout.sessionTabs.filter((tab: { kind: string }) => tab.kind === 'document').length : 0
  })).toBe(2)
  await page.reload()
  await expect(page.locator('.reader-group-actions')).toHaveCount(2)
  await expect(page.locator('.reader-dock-title').filter({ hasText: '合成阅览文献' })).toHaveCount(2)
  await page.screenshot({ path: testInfo.outputPath('dockview-restored.png') })
})

test('重启先显示欢迎页，同库恢复展开布局与页位，窄栏可滚动查看分栏', async ({ page }) => {
  await page.getByRole('button', { name: '显示工作区', exact: true }).click()
  const reader = page.locator('.reader-session:visible')
  await expect(reader.locator('.cm-content')).toContainText('合成正文第1页')
  await reader.getByRole('button', { name: '下一页', exact: true }).click()
  await expect(reader.locator('.cm-content')).toContainText('合成正文第2页')
  await page.getByRole('button', { name: '展开阅览工作区', exact: true }).click()
  await expect.poll(() => page.evaluate(() => JSON.parse(localStorage.getItem('synthetic-workspace') || '{}').layout?.dockExpanded)).toBe(true)
  await page.evaluate(() => localStorage.setItem('synthetic-library-closed', '1'))
  await page.reload()
  await expect(page.locator('.library-welcome')).toBeVisible()
  await expect(page.getByLabel('右侧工作区')).toBeHidden()
  await expect.poll(() => page.evaluate(() => (window as any).__readerPageRequests)).toEqual([])
  await page.getByRole('button', { name: '帮助与连接状态', exact: true }).click()
  await expect(page.getByLabel('内部帮助', { exact: true })).toBeVisible()
  await expect(page.locator('.library-welcome')).toBeVisible()
  await page.getByRole('button', { name: '关闭帮助', exact: true }).click()
  await page.locator('.recent-library').filter({ hasText: '合成阅览库' }).click()
  await expect(reader.locator('.cm-content')).toContainText('合成正文第2页')
  await expect(page.locator('.main-area')).toBeHidden()
  await page.getByRole('button', { name: '返回侧边阅览', exact: true }).click()
  await page.getByRole('button', { name: '向右新建分栏', exact: true }).click()
  const viewport = page.getByRole('group', { name: '分栏滚动区域', exact: true })
  await expect.poll(() => viewport.evaluate(el => el.scrollWidth > el.clientWidth && el.scrollLeft > 0)).toBe(true)
  await expect(page.getByRole('textbox', { name: '查找要打开的文献' })).toBeInViewport()
  await viewport.evaluate(el => { el.scrollLeft = 0 })
  await expect(reader.locator('.cm-content')).toContainText('合成正文第2页')
  await expect(page.getByRole('button', { name: '展开阅览工作区', exact: true })).toBeInViewport()
  const splitter = await page.locator('.app-panel-splitter').boundingBox()
  expect(splitter).not.toBeNull()
  await page.mouse.move(splitter!.x + 3, splitter!.y + 32)
  await page.mouse.down()
  await page.mouse.move(splitter!.x + 3 - 200, splitter!.y + 32, { steps: 5 })
  await page.mouse.up()
  await expect.poll(() => viewport.evaluate(el => el.clientWidth)).toBeGreaterThan(600)
  await expect.poll(() => viewport.evaluate(el => el.scrollWidth === el.clientWidth)).toBe(true)
  await expect(page.getByRole('textbox', { name: '查找要打开的文献' })).toBeInViewport()
  await expect(reader.locator('.cm-content')).toContainText('合成正文第2页')

  if (page.viewportSize()!.width === 911) {
    await expect(page.getByRole('button', { name: '展开导航', exact: true })).toBeVisible()
    const main = page.getByRole('main')
    expect(await main.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
    await page.getByRole('button', { name: '收起工作区', exact: true }).first().click()
    await expect(page.getByRole('button', { name: '收起导航', exact: true })).toBeVisible()
    await main.getByRole('button', { name: '显示工作区' }).click()
    await expect.poll(() => viewport.evaluate(el => el.clientWidth)).toBeGreaterThan(600)
    await page.getByRole('button', { name: '展开导航', exact: true }).click()
    await expect(page.getByRole('button', { name: '收起导航', exact: true })).toBeVisible()
    await page.setViewportSize({ width: 1366, height: 768 })
    await expect.poll(() => viewport.evaluate(el => el.clientWidth)).toBeGreaterThan(600)
  }
})

test('展开工作区在分数像素尺寸下打开辅助页时保持网格稳定', async ({ page }) => {
  await page.getByRole('button', { name: '显示工作区', exact: true }).click()
  const reader = page.locator('.reader-session:visible')
  await expect(reader.locator('.cm-content')).toContainText('合成正文第1页')
  await page.getByRole('button', { name: '展开阅览工作区', exact: true }).click()
  // A classic scrollbar and a fractional client box reproduce Windows DPI
  // layout even on a headless browser that otherwise hides scrollbars.
  await page.addStyleTag({ content: `
    .reader-dockview-viewport { margin-inline-end: .4px; margin-block-end: .4px; }
    .reader-dockview-viewport::-webkit-scrollbar { width: 15px; height: 15px; }
  ` })
  const viewport = page.getByRole('group', { name: '分栏滚动区域', exact: true })
  const fits = (element: HTMLElement) => {
    const rect = element.getBoundingClientRect()
    return Math.abs(rect.width - element.clientWidth) < 1 && Math.abs(rect.height - element.clientHeight) < 1
  }
  await expect.poll(() => viewport.evaluate(fits)).toBe(true)
  const auxiliary = reader.getByRole('button', { name: '目录与标记', exact: true })
  await auxiliary.click()
  await expect(reader.getByRole('tablist', { name: '阅读辅助栏目' })).toBeVisible()
  const stable = await viewport.evaluate(async element => {
    const grid = element.querySelector<HTMLElement>('.reader-dockview')!
    const sizes = new Set<string>()
    for (let frame = 0; frame < 15; frame++) {
      await new Promise<void>(resolve => requestAnimationFrame(() => resolve()))
      sizes.add(`${element.clientWidth}:${element.clientHeight}:${grid.offsetWidth}:${grid.offsetHeight}`)
      const rect = element.getBoundingClientRect()
      const gridRect = grid.getBoundingClientRect()
      if (gridRect.width > rect.width || gridRect.height > rect.height) return false
      if (rect.width - element.clientWidth > 1 || rect.height - element.clientHeight > 1) return false
    }
    return sizes.size === 1
  })
  expect(stable).toBe(true)
  await expect(reader.locator('.cm-content')).toContainText('合成正文第1页')
})

test('隐藏帮助标签会释放原生视图槽，收起再展开不丢标签', async ({ page }) => {
  await page.getByRole('button', { name: '显示工作区', exact: true }).click()
  await page.getByRole('button', { name: '帮助与连接状态', exact: true }).click()
  await expect(page.locator('.native-help-slot')).toBeVisible()
  await expect.poll(() => page.evaluate(() => ((window as any).__nativeReports.at(-1) || []).some((item: any) => item.visible))).toBe(true)
  await page.locator('.reader-dock-title').filter({ hasText: '合成阅览文献' }).click()
  await expect(page.locator('.native-help-slot')).toHaveCount(0)
  await expect.poll(() => page.evaluate(() => ((window as any).__nativeReports.at(-1) || []).some((item: any) => item.visible))).toBe(false)
  const count = await page.locator('.reader-dock-tab').count()
  await page.getByRole('complementary', { name: '右侧工作区' }).getByRole('button', { name: '收起工作区', exact: true }).click()
  await expect(page.getByLabel('右侧工作区')).toBeHidden()
  await page.getByRole('button', { name: '显示工作区', exact: true }).click()
  await expect(page.locator('.reader-dock-tab')).toHaveCount(count)
})
