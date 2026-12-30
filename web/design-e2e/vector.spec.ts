import { expect, test, type Page } from '@playwright/test'
import { overlapBatch, passageResult, readyStatus, searchResult } from '../e2e/vector-fixture'
import { defaultIngestion } from '../src/domain/ingestion'

test('大库分批补向量 · 可停止核对、试算并调整页码', async ({ page }, info) => {
  const status = readyStatus()
  const doc = searchResult().rows[0].document
  const config = defaultIngestion()
  const candidateIds = Array.from({ length: 4096 }, (_, i) => i + 1)
  Object.assign(status.coverage, { totalDocs: 9500, coveredDocs: 100, uncoveredDocs: 9400, coveredPages: 1200,
    eligiblePages: 98000, embedCandidateIds: candidateIds, embedCandidatesTruncated: true, partialCoverage: true })
  await page.addInitScript(({ status, doc, config }) => {
    const generation = status.generation
    const idle = { task_id: null, state: 'idle', sequence: 0, total: 0, completed: 0, message: '' }
    const service = { id: 'vector', type: 'embedding', provider: 'custom', protocol: 'openai-compatible',
      model: 'synthetic-embedding', name: '本地模拟的文本向量服务', enabled: true, revision: 'test',
      capabilities: { supported_dimensions: [1024], max_input_tokens: 8192, default_dimension: 1024 } }
    const index = { model_id: service.id, dimension: 1024, max_input_tokens: 8192,
      text_chunking: { mode: 'auto', size: 800, overlap: 100 } }
    const data = (window as any).__vectors = { submit: 0, refresh: 0, previews: [] as number[][] }
    ;(window as any).shiliao = {
      host: { bootstrap: async () => ({ mode: 'electron', connected: true, renderer: 'test', protocol: 1 }),
        reportReady: async () => ({ accepted: true }), onChanged: () => () => {} },
      tasks: { snapshot: async () => idle, onChanged: () => () => {} },
      workspace: { load: async () => ({ values: null, warning: '' }), save: async () => ({ saved: true }) },
      nativeViews: { reportBounds: async () => ({ accepted: 0 }) },
      libraries: { snapshot: async () => ({ mode: 'ready', generation, name: '报刊合成库', libraryUuid: status.libraryUuid,
        path: 'D:/synthetic', counts: { documents: 9500 }, warnings: [], schema_version: 18, target_schema: 18 }),
        recent: async () => [] },
      imports: { ocrStatus: async () => ({ cpu_available: false }),
        defaults: async () => ({ generation, config, index_space_id: 'space', index_config: index }) },
      modelServices: { list: async () => ({ services: [service,
        { ...service, id: 'split', type: 'llm', name: '合成切分服务', model: 'example-segmentation' },
      ], errors: [] }), presets: async () => [] },
      catalogue: {
        query: async () => ({ generation, rows: [doc], total: 1, ids: [doc.id], totalHits: 0, hits: {},
          publication: [], types: [], tags: [] }),
        submitProcess: async () => { data.submit++ },
        previewEmbedding: async (_gen: string, ids: number[]) => {
          data.previews.push(ids)
          return { generation, model: 'space', dim: 1024, epoch: 'sample', switches_index: false,
            excluded_documents: 0, source_files: ids.length, eligible_pages: ids.length * 2,
            unavailable_pages: 0, skipped_empty: 0, total_chunks: ids.length * 3,
            reused_chunks: ids.length, pending_chunks: ids.length * 2,
            pending_characters: ids.length * 1400, estimated_batches: ids.length, batch_size: 20 }
        },
      },
      vector: {
        statusPage: async () => {
          if (++data.refresh === 1) return { ok: true, result: { generation, cursor: 'partial',
            queryBinding: { spaceId: status.spaceId, service: status.service },
            coverageProgress: { completed: 500, total: 9500 } } }
          if (data.refresh === 2) await new Promise<void>(resolve => { (window as any).__continueRead = resolve })
          return { ok: true, result: status }
        },
      },
    }
  }, { status, doc, config })
  await page.goto('/')
  await page.getByRole('tab', { name: '向量检索' }).click()
  await expect(page.getByText(/已检查 500 \/ 9500 篇/)).toBeVisible()
  await expect(page.getByRole('button', { name: '向量检索', exact: true })).toBeEnabled()
  await expect(page.getByText(/已可检索当前范围内的有效向量/)).toBeVisible()
  await expect(page.getByRole('button', { name: '分批补向量化' })).toHaveCount(0)
  await info.attach('覆盖核对', {
    body: await page.screenshot({ path: info.outputPath('vector-checking.png'), animations: 'disabled' }), contentType: 'image/png',
  })
  await page.getByRole('button', { name: '停止核对' }).click()
  await page.evaluate(() => (window as any).__continueRead())
  await page.getByRole('button', { name: '刷新向量索引状态' }).click()
  const count = page.getByRole('spinbutton', { name: '本次篇数' })
  const supplement = page.getByRole('button', { name: '分批补向量化' })
  await count.fill('4097')
  await expect(supplement).toBeDisabled()
  await count.fill('100')
  await expect(supplement).toBeEnabled()
  await info.attach('分批处理', {
    body: await page.screenshot({ path: info.outputPath('vector-batches.png'), animations: 'disabled' }), contentType: 'image/png',
  })
  await supplement.click()
  const dialog = page.getByRole('dialog', { name: '补向量化' })
  await expect(dialog.getByLabel('向量模型', { exact: true })).toContainText('synthetic-embedding')
  const range = dialog.getByLabel('向量化原件页码范围')
  await range.fill('2-1')
  await expect(dialog.getByRole('button', { name: '创建 100 个文献任务' })).toBeDisabled()
  await range.fill('1,3')
  await dialog.getByRole('button', { name: '试算向量用量' }).click()
  const measured = dialog.getByText(/可用正文 200 页，复用 100 块，待生成 200 块/)
  await expect(measured).toBeVisible()
  await expect(measured).toBeInViewport({ ratio: 1 })
  expect(await dialog.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  await expect(dialog.getByRole('button', { name: '创建 100 个文献任务' })).toBeInViewport({ ratio: 1 })
  const data = await page.evaluate(() => (window as any).__vectors)
  expect(data.previews.flat()).toEqual(candidateIds.slice(0, 100))
  expect(data.submit).toBe(0)
  await info.attach('补向量试算', {
    body: await page.screenshot({ path: info.outputPath('vector-supplement.png'), animations: 'disabled' }), contentType: 'image/png',
  })
  await range.fill('2')
  await expect(measured).toHaveCount(0)
  await dialog.getByRole('combobox', { name: '文本切块', exact: true }).click()
  await page.getByRole('option', { name: '按结构细分' }).click()
  await expect(dialog.getByLabel('文本切块大小')).toHaveValue('240')
  await dialog.getByRole('combobox', { name: '辅助切分服务' }).click()
  await page.getByRole('option', { name: /合成切分服务/ }).click()
  const grant = dialog.getByRole('checkbox', { name: '授权本次 AI 辅助切分' })
  const create = dialog.getByRole('button', { name: '创建 100 个文献任务' })
  await expect(create).toBeDisabled()
  await grant.click()
  await expect(create).toBeEnabled()
  await grant.scrollIntoViewIfNeeded()
  expect(await dialog.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  await info.attach('按指定页辅助切分', {
    body: await page.screenshot({ path: info.outputPath('vector-segmentation.png'), animations: 'disabled' }), contentType: 'image/png',
  })
  await range.fill('3')
  await expect(grant).not.toBeChecked()
  await expect(create).toBeDisabled()
  expect(await page.evaluate(() => (window as any).__vectors.submit)).toBe(0)
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
})

async function openVectorSearch(page: Page, result = searchResult()) {
  const status = readyStatus()
  status.service!.serviceName = '合成向量服务'
  status.coverage.partialCoverage = false
  status.coverage.coveredPages = status.coverage.eligiblePages
  status.coverage.coveredDocs = status.coverage.totalDocs
  status.coverage.uncoveredDocs = 0
  status.coverage.embedCandidateIds = []
  result.service = status.service
  result.coverage = status.coverage
  const doc = result.rows[0].document
  doc.vectorDone = doc.pages
  doc.vectorComplete = true
  const overlap = result.rankBy === 'passage' && result.rows[0].passageCount > 1 ? overlapBatch(result) : null
  await page.addInitScript(({ status, result, doc, overlap }) => {
    const generation = status.generation
    const idle = { task_id: null, state: 'idle', sequence: 0, total: 0, completed: 0, message: '' }
    const spaces = [
      { spaceId: 'default', modelId: '合成向量服务', dimension: 1024, mode: 'auto', size: 800, overlap: 100, activeChunks: 12000, selected: true, available: true, reason: '' },
      { spaceId: 'structured', modelId: '合成向量服务', dimension: 1024, mode: 'structured', size: 240, overlap: 30, activeChunks: 60000, selected: false, available: true, reason: '' },
    ]
    const rerank = { id: 'rank', type: 'rerank', enabled: true, name: '合成重排', revision: 'r1', model: 'example-rerank', base_url: 'https://example.invalid' }
    let built = false
    const primary = result.rows[0].bestPassage
    const part2 = '本次认股书共计五百份，各县商会分别领发。'
    const pages = overlap
      ? ['合成日报第七期本埠消息。' + primary.text.padEnd(204, '　') + result.rows[1].bestPassage.text + '编后记。']
      : ['沪宁铁路筹款原文片段，跨', '第一页与第二页。' + '沿线各埠纷纷来函，询问筹款及发行办法。'.repeat(14) + part2 + '次日各埠代表会商建路事宜。'.repeat(21)]
    const calls = (window as any).__vectorCalls = { queries: 0, pages: [] as number[] }
    ;(window as any).shiliao = {
      host: {
        bootstrap: async () => ({ mode: 'electron', connected: true, renderer: 'test', protocol: 1 }),
        reportReady: async () => ({ accepted: true }), onChanged: () => () => {},
      },
      tasks: { snapshot: async () => idle, onChanged: () => () => {} },
      workspace: { load: async () => ({ values: null, warning: '' }), save: async () => ({ saved: true }) },
      nativeViews: { reportBounds: async () => ({ accepted: 0 }) },
      libraries: {
        snapshot: async () => ({
          mode: 'ready', generation, name: '合成演示库', libraryUuid: status.libraryUuid,
          path: 'D:/synthetic', counts: { documents: 1 }, warnings: [], schema_version: 18, target_schema: 18,
        }),
        recent: async () => [],
      },
      imports: { ocrStatus: async () => ({ cpu_available: false }) },
      modelServices: { list: async () => ({ services: [rerank], errors: [] }), presets: async () => [] },
      catalogue: { query: async () => ({
        generation, rows: [doc], total: 1, ids: [doc.id], totalHits: 0, hits: {},
        publication: [{ year: 1935 }], types: ['档案', '汇编'], tags: ['经济', '交通'],
      }) },
      reader: {
        request: async (op: string, { page }: { page: number }) => {
          const span = primary.spans.find(s => s.pageNo === page)
          if (!span || op !== 'page') throw new Error('读取范围超出命中来源页')
          calls.pages.push(page)
          const text = pages[page - 1]
          return { ...span, generation, doc, page, nextOffset: text.length, totalChars: text.length, segments: [{ text }] }
        },
        cancel: async () => ({}),
      },
      vector: {
        maintenance: async ({ action, spaceId }: { action: string; spaceId: string }) => {
          if (action === 'spaces') return { ok: true, result: { generation, spaces, currentSpaceId: 'default' } }
          if (action === 'build') built = true
          return { ok: true, result: {
            generation, action, spaceId, state: built ? 'ready' : 'missing', ready: built, verified: built,
            units: action === 'status' ? 0 : 60000, indexBytes: built ? 250000000 : 0,
            requiredBytes: 250000000, freeBytes: 5000000000, reason: '',
          } }
        },
        status: async () => ({ ok: true, result: (window as any).__simulateTls ? {
          ...status,
          coverage: { ...status.coverage, totalDocs: 6, coveredDocs: 5, pendingOcrPages: 2 },
        } : status }),
        search: async (request: { filters: unknown; rankBy?: string; allowRerank?: boolean; retrieval?: string; searchMode?: string }) => {
          calls.queries++
          ;(window as any).__submitted = request.filters
          if (request.rankBy !== (result.rankBy ?? 'document')) throw new Error('排名方式不匹配')
          if (request.retrieval === 'hybrid') {
            if (request.searchMode !== 'fast' || !request.allowRerank) throw new Error('未收到检索参数或授权')
            return { ok: true, result: {
              ...result, requestedMode: 'fast', searchMode: 'exact', retrieval: 'hybrid',
              rerankStatus: 'fallback', rerankReason: '重排未完成，保留原排名。',
              fallbackReason: '快速索引过期，已用精确检索。',
              rows: result.rows.map((row, index) => ({ ...row, scoreKind: 'rrf', score: 0.03 / (index + 1), retrieval: index ? 'fulltext' : 'hybrid' })),
            } }
          }
          if ((window as any).__simulateTimeout) return { ok: false, error: {
            code: 'timeout', message: 'sidecar 请求超时：vector.search', retryable: false,
          } }
          if ((window as any).__simulateTls) return { ok: false, error: {
            code: 'network_error', retryable: true,
            message: 'TLS 连接意外中断（SSLError）。请检查网络及代理到模型服务的连接，恢复后重试。',
          } }
          return { ok: true, result }
        },
        passages: async (_generation: string, queryId: string, target: number | string) => {
          if (queryId !== result.queryId || target !== (overlap?.groupId ?? doc.id)) throw new Error('展开目标不匹配')
          if (overlap) return { ok: true, result: overlap }
          const start = pages[1].indexOf(part2)
          const span = { ...primary.spans[1], ranges: [{ start, end: start + part2.length }] }
          const next = { ...primary, chunkId: 'c-2', score: 0.85, text: part2, snippet: part2,
            pageNo: 2, pageNos: [2], spans: [span], bookPageLabel: span.bookPageLabel }
          return { ok: true, result: { generation, queryId, docId: doc.id, total: 2, offset: 0,
            limit: 5, hasMore: false, stale: false, passages: [primary, next] } }
        },
      },
    }
  }, { status, result, doc, overlap })
  await page.goto('/')
  await expect(page.getByText(doc.title, { exact: true })).toBeVisible()
  await page.getByRole('tab', { name: '向量检索' }).click()
  const main = page.getByRole('main')
  await main.getByLabel('向量检索问题').fill(result.query)
  return main
}

function newspaperResults() {
  const result = passageResult()
  const sources = [
    '商会召开铁路筹款大会，议定认股办法。沿线各县商户代表会同到场，讨论分期缴款及沿途设站事宜。会议决定将认股办法在各埠张贴，并另印简章分送各地商会，以便外埠商民核阅。',
    '铁路局公布公债发行日期与筹款进度。各区收款处应在本月底以前将登记簿造册上报，由总局查核后汇交存款银行。先期募集各项款目，概由会计处按月编报。',
    '本埠各业公会昨议铁路支线筹资事宜。自码头至车站一线，沿途货栈颇多，现有马路已不敷重车往来。与会代表提议先行测量，待工程预算核定后再议集股。',
  ]
  const row = result.rows[0]
  result.rows = Array.from({ length: 20 }, (_, i) => {
    const text = sources[i % sources.length] + '本报将继续刊登各地来函及筹备会的会议记录，供阅者参考。'
    const score = 0.91 - i / 100
    const issue = Math.floor(i / 2)
    const label = '第 ' + (i % 2 + 2) + ' 版'
    const span = { ...row.bestPassage.spans[0], bookPageLabel: label, pageNo: i % 2 + 2,
      docId: 99 + issue, documentUuid: 'paper-' + issue, pageId: 100 + i, pageUuid: 'scan-' + i,
      ranges: [{ start: 0, end: text.length }] }
    return {
      ...row, docId: span.docId, rank: i + 1, hitId: 'h-' + i, groupId: 'g-' + i, score, passageCount: 1,
      document: { ...row.document, id: span.docId, uuid: span.documentUuid,
        title: '合成日报 · 1935 年第 ' + (113 - issue) + ' 期', author: '' },
      bestPassage: { ...row.bestPassage, score, text, snippet: text, spans: [span], chunkId: 'chunk-' + i,
        pageNo: span.pageNo, pageNos: [span.pageNo], bookPageLabel: label },
    }
  })
  return { ...result, total: 20, cachedTotal: 20, matchedDocsTotal: 10,
    retrieval: 'vector' as const, searchMode: 'exact' as const }
}

test('向量检索 · 多篇报刊长摘录、折叠参数与首屏阅读', async ({ page }, info) => {
  const result = newspaperResults()
  const main = await openVectorSearch(page, result)
  await main.getByRole('button', { name: '按片段', exact: true }).click()
  const filter = main.getByRole('button', { name: '调整筛选' })
  await filter.click()
  await main.getByLabel('出版年起', { exact: true }).fill('1935')
  await main.getByLabel('出版年止', { exact: true }).fill('1935')
  await filter.click()
  await main.getByRole('button', { name: '向量检索', exact: true }).click()
  const rows = main.locator('[data-vector-row]')
  await expect(rows).toHaveCount(20)
  await page.evaluate(() => document.fonts.ready.then(() => document.querySelector('main')!.scrollTo(0, 0)))
  await expect(main.getByTestId('vector-options-toggle')).toHaveAttribute('aria-expanded', 'false')
  await expect(rows.first()).toContainText('商会召开铁路筹款大会')
  await expect(rows.first().getByRole('button', { name: '展开原文' })).toBeVisible()
  expect(await main.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  expect(await main.getByTestId('vector-results-scroll').evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  await info.attach('长摘录首屏', {
    body: await page.screenshot({ path: info.outputPath('vector-first-screen.png'), animations: 'disabled' }), contentType: 'image/png',
  })
  await main.getByRole('button', { name: '显示工作区' }).click()
  await expect(page.getByLabel('右侧工作区')).toBeVisible()
  await rows.first().scrollIntoViewIfNeeded()
  expect(await main.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  expect(await main.getByTestId('vector-results-scroll').evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  await info.attach('长摘录与阅读工作区', {
    body: await page.screenshot({ path: info.outputPath('vector-dock.png'), animations: 'disabled' }), contentType: 'image/png',
  })
  await page.getByRole('button', { name: '收起导航' }).click()
  await expect(page.getByRole('button', { name: '展开导航' })).toBeVisible()
  expect(await main.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  await main.getByRole('button', { name: '收起工作区' }).click()
  await main.getByLabel('向量检索问题').fill('编辑中的新问题')
  await expect(main.getByTestId('vector-options-changed')).toBeVisible()
  await expect(main.getByLabel('向量检索结果')).toContainText(result.query)
  expect(await page.evaluate(() => (window as any).__vectorCalls.queries)).toBe(1)
})

test('向量检索 · 同一期同版多条结果独立排名，重叠片段可核对', async ({ page }, info) => {
  const main = await openVectorSearch(page, passageResult())
  const rank = main.getByRole('button', { name: '按片段', exact: true })
  await rank.click()
  await expect(rank).toHaveAttribute('aria-pressed', 'true')
  expect(await page.evaluate(() => (window as any).__submitted)).toBeUndefined()
  await main.getByRole('button', { name: '向量检索', exact: true }).click()
  const reports = main.locator('[data-vector-row][data-vector-doc="99"]')
  await expect(reports).toHaveCount(2)
  await expect(reports.nth(0)).toContainText('商会召开铁路筹款大会')
  await expect(reports.nth(1)).toContainText('铁路局公布公债发行日期')
  await expect(reports.nth(1).locator('[data-vector-overlap]')).toHaveCount(0)
  await expect(reports.nth(1).getByRole('button', { name: '展开原文' })).toBeVisible()
  await expect(main.getByText(/涉及 1 部文献/)).toBeVisible()
  expect(await main.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  await page.evaluate(() => document.fonts.ready.then(() => document.querySelector('main')!.scrollTo(0, 0)))
  await info.attach('同版片段排名', {
    body: await page.screenshot({ path: info.outputPath('vector-passages.png'), animations: 'disabled' }), contentType: 'image/png',
  })
  await reports.first().press('ArrowDown')
  await expect(reports.nth(1)).toBeFocused()
  await reports.nth(1).press('ArrowUp')
  await reports.first().press('Space')
  const expanded = main.locator('[data-vector-expanded="group-0"]')
  await expect(expanded).toContainText('本埠消息')
  await expect(expanded).not.toContainText('铁路局公布')
  await expanded.scrollIntoViewIfNeeded()
  expect(await main.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  await info.attach('展开重叠片段', {
    body: await page.screenshot({ path: info.outputPath('vector-overlap.png'), animations: 'disabled' }), contentType: 'image/png',
  })
  await expanded.getByRole('button', { name: '展开原文' }).click()
  await reports.nth(1).getByRole('button', { name: '展开原文' }).click()
  await expect(expanded.locator('mark')).toHaveText('本埠消息。商会召开铁路筹款大会，议定认股办法。')
  await expect(reports.nth(1).locator('mark')).toHaveText('铁路局公布公债发行日期与筹款进度。')
  expect(await page.evaluate(() => (window as any).__vectorCalls)).toEqual({ queries: 1, pages: [1] })
  await reports.first().press('Space')
  await expect(expanded).toHaveCount(0)
})

test('向量检索 · 混合与重排授权、快速索引切换前预览和试算', async ({ page }, info) => {
  const main = await openVectorSearch(page, passageResult())
  const button = (name: string) => main.getByRole('button', { name, exact: true })
  await button('按片段').click()
  const parameters = main.getByTestId('vector-options-toggle')
  await expect(parameters).toHaveText('精确 · 仅向量 · 不重排')
  await expect(button('快速')).toBeHidden()
  await parameters.click()
  await button('快速').click()
  await button('混合').click()
  await main.getByLabel('全文关键词').fill('商会 公债')
  await main.getByRole('combobox', { name: '重排服务' }).click()
  await page.getByRole('option', { name: /合成重排/ }).click()
  const consent = main.getByRole('checkbox', { name: '授权本次重排' })
  await expect(button('向量检索')).toBeDisabled()
  await consent.click()
  await expect(button('向量检索')).toBeEnabled()
  await parameters.click()
  await expect(parameters).toContainText('快速 · 混合 · 重排')
  await expect(consent).toBeChecked()
  await expect(main.getByLabel('全文关键词')).toHaveValue('商会 公债')
  await main.getByLabel('全文关键词').fill('商会')
  await expect(consent).not.toBeChecked()
  await main.getByLabel('全文关键词').fill('商会 公债')
  await consent.click()
  expect(await page.evaluate(() => (window as any).__vectorCalls.queries)).toBe(0)
  await info.attach('重排授权', {
    body: await page.screenshot({ path: info.outputPath('vector-rerank.png'), animations: 'disabled' }), contentType: 'image/png',
  })
  await button('向量检索').click()
  await expect(consent).not.toBeChecked()
  await expect(main.getByText('快速索引过期，已用精确检索。')).toBeVisible()
  await expect(main.getByText('重排未完成，保留原排名。')).toBeVisible()
  await expect(main.locator('[data-vector-row]').first()).toContainText('融合分')
  await main.locator('[data-vector-row]').first().scrollIntoViewIfNeeded()
  expect(await main.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  await info.attach('混合检索回退', {
    body: await page.screenshot({ path: info.outputPath('vector-hybrid-fallback.png'), animations: 'disabled' }), contentType: 'image/png',
  })
  await button('检索空间与索引').click()
  const dialog = page.getByRole('dialog', { name: '检索空间与索引' })
  await dialog.getByRole('combobox', { name: '检索空间' }).click()
  await page.getByRole('option', { name: /按结构细分/ }).click()
  await expect(dialog.getByRole('button', { name: '切换到此空间' })).toBeVisible()
  await dialog.getByRole('button', { name: '试算磁盘空间' }).click()
  await expect(dialog.getByText(/构建需/)).toBeVisible()
  expect(await dialog.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  await info.attach('检索空间与快速索引', {
    body: await page.screenshot({ path: info.outputPath('vector-index.png'), animations: 'disabled' }), contentType: 'image/png',
  })
  await dialog.getByRole('button', { name: '构建快速索引' }).click()
  await expect(dialog.getByText('快速索引已校验通过。')).toBeVisible()
  await dialog.getByRole('button', { name: '关闭', exact: true }).click()
  await expect(main.getByText('资料库已更新，建议重新检索')).toBeVisible()
})

test('向量检索 · 已就绪的合成服务、筛选、结果和片段', async ({ page }, info) => {
  const result = searchResult()
  const main = await openVectorSearch(page, result)
  await main.getByRole('button', { name: '调整筛选' }).click()
  await main.getByLabel('题名', { exact: true }).fill('铁路')
  await main.getByLabel('责任者', { exact: true }).fill('合成编者')
  await main.getByLabel('馆藏', { exact: true }).fill('合成馆藏')
  await main.getByLabel('档号', { exact: true }).fill('A-1')
  await main.getByRole('combobox', { name: '类型' }).click()
  await page.getByRole('option', { name: '档案' }).click()
  await main.getByLabel('出版年起', { exact: true }).fill('1920')
  await main.getByLabel('出版年止', { exact: true }).fill('1949')
  await main.getByRole('button', { name: '向量检索', exact: true }).click()
  await expect(main.locator('[data-vector-row]')).toContainText('沪宁铁路筹款档')
  expect(await page.evaluate(() => (window as any).__submitted)).toMatchObject({
    docType: '档案', pubFrom: '1920', pubTo: '1949',
    title: '铁路', author: '合成编者', archive: '合成馆藏', identifier: 'A-1',
  })
  await page.evaluate(() => document.fonts.ready.then(() => document.querySelector('main')!.scrollTo(0, 0)))
  await info.attach('向量筛选与结果', {
    body: await page.screenshot({ path: info.outputPath('向量筛选与结果.png'), animations: 'disabled' }), contentType: 'image/png',
  })
  await main.getByRole('button', { name: '调整筛选' }).click()
  await main.getByRole('button', { name: '展开原文' }).click()
  await expect(main.locator('[data-vector-preview]')).toContainText('原文片段')
  await expect(main.locator('[data-vector-preview] mark')).toHaveCount(2)
  await main.getByRole('button', { name: '下一片段' }).click()
  await expect(main.locator('[data-vector-preview] mark')).toHaveText('本次认股书共计五百份，各县商会分别领发。')
  await expect(main.getByRole('button', { name: '下一片段' })).toBeDisabled()
  await main.getByRole('button', { name: '向前多读' }).click()
  await main.getByRole('button', { name: '向后多读' }).click()
  const preview = main.locator('[data-vector-preview]')
  await expect(preview).toContainText('已到本页末尾')
  await preview.scrollIntoViewIfNeeded()
  await info.attach('同篇切换与行内扩读', {
    body: await page.screenshot({ path: info.outputPath('vector-preview.png'), animations: 'disabled' }), contentType: 'image/png',
  })
  const row = main.locator('[data-vector-row]')
  await row.press('ArrowLeft')
  await expect(row.locator('mark')).toHaveCount(2)
  await row.press('ArrowRight')
  await expect(preview).toContainText('已到本页末尾')
  expect(await page.evaluate(() => (window as any).__vectorCalls)).toEqual({ queries: 1, pages: [1, 2] })
  await main.getByRole('button', { name: '收起原文' }).click()
  expect(await main.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  await page.evaluate(() => { (window as any).__simulateTls = true })
  await main.getByRole('button', { name: '刷新向量索引状态' }).click()
  const coverage = main.getByTestId('vector-partial-coverage')
  await expect(coverage).toContainText('2 页尚未完成 OCR')
  await expect(coverage).toContainText('30 / 30 正文页')
  await expect(coverage.getByRole('button')).toHaveCount(0)
  await main.getByRole('button', { name: '向量检索', exact: true }).click()
  const error = main.getByTestId('vector-error-alert')
  await expect(error).toContainText('TLS 连接意外中断')
  await expect(error.getByRole('button', { name: '重试' })).toBeVisible()
  await expect(error.getByRole('button', { name: '模型服务设置' })).toHaveCount(0)
  await expect(main.locator('[data-vector-row]')).toContainText('沪宁铁路筹款档')
  expect(await main.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  await info.attach('向量连接异常与待识别页面', {
    body: await page.screenshot({ path: info.outputPath('向量连接异常与待识别页面.png'), animations: 'disabled' }), contentType: 'image/png',
  })
  await page.evaluate(() => { (window as any).__simulateTimeout = true })
  await error.getByRole('button', { name: '重试' }).click()
  await expect(error).toContainText('等待超过 45 秒')
  await expect(error).not.toContainText('sidecar')
  await expect(error.getByRole('button', { name: '重试' })).toBeEnabled()
  await expect(main.getByLabel('向量检索问题')).toHaveValue(result.query)
  await expect(main.locator('[data-vector-row]')).toContainText('沪宁铁路筹款档')
  expect(await main.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  await info.attach('向量检索超时', {
    body: await page.screenshot({ path: info.outputPath('vector-timeout.png'), animations: 'disabled' }), contentType: 'image/png',
  })
})
