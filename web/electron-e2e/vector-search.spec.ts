import { chromium, expect, test, type Browser, type Page } from '@playwright/test'
import { spawn, type ChildProcess } from 'node:child_process'
import { mkdir } from 'node:fs/promises'
import http from 'node:http'
import { createServer } from 'node:net'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { desktopAppArgs } from './desktop-import-helpers'

const root = fileURLToPath(new URL('../../', import.meta.url))
const boundary = path.join(root, '.tmp', `vector-desktop-${Date.now()}-${process.pid}`)
const library = path.join(boundary, 'library')
const runtimeDir = path.join(boundary, 'runtime')
const executable = process.env.SK_ELECTRON_EXECUTABLE

let browser: Browser | undefined
let child: ChildProcess | undefined
let page: Page
let mockServer: http.Server | undefined
let mockPort = 0
const recordedRequests: Array<{ url: string; body: any }> = []

function vecFor(text: string): number[] {
  const vec = new Array<number>(8).fill(0)
  if (text.includes('铁路垄断')) { vec[0] = 1 }
  else if (text.includes('沪宁筹款')) { vec[0] = 0.8; vec[1] = 0.6 }
  else if (text.includes('铁路问题')) { vec[0] = 1 }
  else if (text.includes('赈灾')) { vec[2] = 1 }
  else {
    for (const ch of text) vec[ch.codePointAt(0)! % 8] += 1
  }
  const norm = Math.hypot(...vec) || 1
  return vec.map(v => v / norm)
}

test.beforeAll(async () => {
  if (!executable) throw new Error('SK_ELECTRON_EXECUTABLE must name the built Electron EXE')
  await mkdir(boundary, { recursive: true })

  // Start local OpenAI-compatible mock embedding server
  mockServer = http.createServer((req, res) => {
    const chunks: Buffer[] = []
    req.on('data', chunk => chunks.push(chunk))
    req.on('end', () => {
      const body = JSON.parse(Buffer.concat(chunks).toString('utf8'))
      recordedRequests.push({ url: req.url || '', body })
      if (req.url?.endsWith('/chat/completions')) {
        const content = JSON.stringify({ boundaries: [8] })
        res.writeHead(200, { 'Content-Type': 'application/json' })
        res.end(JSON.stringify({ choices: [{ message: { role: 'assistant', content } }] }))
        return
      }
      if (req.url?.endsWith('/rerank')) {
        const results = body.documents.map((doc: string, index: number) => ({
          index, relevance_score: doc.includes('公债') ? 0.95 : 0.25,
        }))
        res.writeHead(200, { 'Content-Type': 'application/json' })
        res.end(JSON.stringify({ results }))
        return
      }
      const inputs: string[] = Array.isArray(body.input) ? body.input : []
      const payload = JSON.stringify({
        data: inputs.map((text, index) => ({ index, embedding: vecFor(text) })),
      })
      res.writeHead(200, { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(payload) })
      res.end(payload)
    })
  })
  await new Promise<void>(resolve => mockServer!.listen(0, '127.0.0.1', resolve))
  mockPort = (mockServer.address() as { port: number }).port

  const seedScript = `
import hashlib, os, sys
from pathlib import Path
from src import chunk_index, repo
from src.business_pipeline import bind_index
from src.db import LIB_DB_NAME, connect, init_library
from src.model_access.services import get_service, record_test_result, save_service, service_capabilities
from src.textnorm import prepare_for_index

lib = Path(sys.argv[1])
base_url = sys.argv[2]
conn, _ = init_library(lib)
conn.close()

svc = save_service({
    'id': 'emb-e2e',
    'name': 'Local E2E Embed',
    'type': 'embedding',
    'provider': 'custom',
    'protocol': 'openai-compatible',
    'model': 'e2e-emb-v1',
    'base_url': base_url,
    'key_env': 'SK_VECTOR_TEST_KEY',
    'enabled': True,
    'capabilities': {'max_input_tokens': 512},
})
record_test_result(svc['id'], {'success': True, 'actual_dim': 8})
svc = get_service(svc['id'])
svc['capabilities'] = service_capabilities(svc)
save_service({
    'id': 'segment-e2e', 'name': 'Local E2E Segment', 'type': 'llm',
    'provider': 'custom', 'protocol': 'openai-compatible', 'model': 'synthetic-split',
    'base_url': base_url, 'key_env': 'SK_VECTOR_TEST_KEY', 'enabled': True,
})
save_service({
    'id': 'rank-e2e', 'name': 'Local E2E Rerank', 'type': 'rerank',
    'provider': 'Cohere', 'protocol': 'cohere-rerank', 'model': 'synthetic-reranker',
    'base_url': base_url, 'key_env': 'SK_VECTOR_TEST_KEY', 'enabled': True,
})
business = {'dimension': 8, 'max_input_tokens': 512, 'text_chunking': {'mode': 'custom', 'size': 36, 'overlap': 6}}

def add_doc(title, pages, doc_type='档案', labels=None):
    with connect(lib / LIB_DB_NAME) as c, c:
        did = repo.create_document(c, title)
        repo.apply_meta(c, did, {'author': '合成编者', 'pub_year': '1935', 'doc_type': doc_type}, 'manual')
        source = f'storage/{did}.txt'
        data = '\\f'.join(pages).encode('utf-8')
        (lib / source).write_bytes(data)
        fid = repo.add_file(c, did, 'source', source, '.txt', hashlib.sha256(data).hexdigest())
        for idx, text in enumerate(pages, 1):
            repo.ensure_page_placeholder(c, did, idx, fid)
            pid = c.execute('SELECT id FROM pages WHERE document_id=? AND page_no=?', (did, idx)).fetchone()[0]
            norm, seg = prepare_for_index(text)
            repo.fill_page(c, pid, text=text, norm=norm, seg=seg, engine='test', conf=1.0)
        repo.update_document_status(c, did)
        if labels:
            for pno, lbl in labels.items():
                c.execute('INSERT INTO page_labels(document_id,scan_page_no,book_page_label) VALUES(?,?,?)', (did, pno, lbl))
        return did

add_doc('铁路垄断全集', [f'铁路垄断史料第{i}条详述经费与建设。' * 2 for i in range(25)])
add_doc('沪宁铁路筹款档', ['沪宁筹款第一页正文内容记录。' * 2, '沪宁筹款第二页跨页续文内容。' * 2], labels={1: '页甲', 2: '页乙'})
add_doc('南京地方教育志', ['南京学校与师资调查报告。'], doc_type='调查')
# At 36 characters per chunk and 6 shared characters, the last 7-character
# window overlaps the second report by 6/7, but the first two stay distinct.
issue = ('商会发起赈灾义演，票款全部交付救济会。'.ljust(30, '─')
         + '本埠专电。赈灾公债本月发行，募集资金用于修复堤防。'.ljust(30, '─')
         + '赈灾续讯公报。')
add_doc('合成日报第七期', [issue], doc_type='报刊', labels={1: '第二版'})

with connect(lib / LIB_DB_NAME) as c, c:
    bind_index(c, {
        'config': {'parser': {'enabled': False, 'model_id': None}, 'embedding': {'enabled': True, 'model_id': svc['id'], **business}},
        'services': {'embedding': svc},
    })

emb = chunk_index.ChunkEmbedder(svc, business)
try:
    res = chunk_index.embed_missing(lib, emb)
    assert res['embedded'] > 25, res
finally:
    emb.close()

# Register a second, unselected space for one issue. The two reports fit in a
# single window and can only be distinguished by their paragraph break.
issue_id = add_doc('合成日报第八期', ['本埠商会举办赈灾义演。\\n\\n本埠公债今日发行，所得悉数用于赈灾。'], doc_type='报刊')
structured = business | {'text_chunking': {'mode': 'structured', 'size': 240, 'overlap': 30}}
with connect(lib / LIB_DB_NAME) as c, c:
    bind_index(c, {
        'config': {'parser': {'enabled': False, 'model_id': None}, 'embedding': {'enabled': True, 'model_id': svc['id'], **structured}},
        'services': {'embedding': svc},
    })
emb = chunk_index.ChunkEmbedder(svc, structured)
try:
    res = chunk_index.embed_missing(lib, emb, doc_ids=[issue_id])
    assert res['embedded'] == 2, res
finally:
    emb.close()
`
  const seeded = await new Promise<{ status: number | null; stderr: string }>((resolve, reject) => {
    const proc = spawn(
      process.env.SK_PYTHON || path.join(root, '.venv', 'Scripts', 'python.exe'),
      ['-c', seedScript, library, `http://127.0.0.1:${mockPort}/v1`],
      {
        cwd: root,
        windowsHide: true,
        env: { ...process.env, PYTHONUTF8: '1', SK_RUNTIME_DIR: runtimeDir, SK_VECTOR_TEST_KEY: 'synthetic-loopback-only', NO_PROXY: '127.0.0.1,localhost', no_proxy: '127.0.0.1,localhost' },
      },
    )
    let stderr = ''
    proc.stderr.on('data', chunk => { stderr += String(chunk) })
    proc.once('error', reject)
    proc.once('exit', status => resolve({ status, stderr }))
  })
  expect(seeded.status, seeded.stderr).toBe(0)
  recordedRequests.length = 0

  const probe = createServer()
  await new Promise<void>(resolve => probe.listen(0, '127.0.0.1', resolve))
  const cdpPort = (probe.address() as { port: number }).port
  await new Promise<void>(resolve => probe.close(() => resolve()))

  const env: NodeJS.ProcessEnv = {
    ...process.env,
    SK_ELECTRON_DEMO: '0',
    SK_ELECTRON_USER_DATA: path.join(boundary, 'user'),
    SK_RUNTIME_DIR: runtimeDir,
    SK_VECTOR_TEST_KEY: 'synthetic-loopback-only',
    SK_ELECTRON_TEST: '1',
    SK_ELECTRON_TEST_ROOT: boundary,
    SK_ELECTRON_TEST_PORT: String(cdpPort),
    NO_PROXY: '127.0.0.1,localhost',
    no_proxy: '127.0.0.1,localhost',
  }
  delete env.SK_PYTHON
  delete env.SK_STARTUP_LIBRARY
  delete env.ELECTRON_RUN_AS_NODE

  child = spawn(executable, [...desktopAppArgs(), '--library', library], { cwd: path.join(root, 'web'), env, windowsHide: true })
  for (let i = 0; i < 120; i++) {
    if (child.exitCode !== null) throw new Error(`App exited early: ${child.exitCode}`)
    try { browser = await chromium.connectOverCDP(`http://127.0.0.1:${cdpPort}`, { timeout: 1000 }); break } catch {}
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  if (!browser) throw new Error('Could not connect to Electron CDP')
  for (let i = 0; i < 120; i++) {
    const found = browser.contexts().flatMap(c => c.pages()).find(p => p.url().startsWith('app://renderer/index.html'))
    if (found) { page = found; break }
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  if (!page) throw new Error('Renderer page not found')
  await expect(page.getByText('Electron 已连接', { exact: true })).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('tr[data-row-id="1"]')).toBeVisible({ timeout: 30_000 })
})

test.afterAll(async () => {
  const running = child
  if (page && !page.isClosed()) await page.evaluate(() => window.shiliao!.host.quitForTest!()).catch(() => {})
  if (running && running.exitCode === null) {
    await Promise.race([
      new Promise<void>(resolve => running.once('exit', () => resolve())),
      new Promise<void>(resolve => setTimeout(resolve, 5000)),
    ])
  }
  await browser?.close().catch(() => {})
  if (running?.exitCode === null) running.kill()
  mockServer?.close()
})

test('end-to-end vector search: scope, single outbound encode, expand, cross-page locate, draft guard, stale textVersion, and return to normal', async () => {
  test.setTimeout(90_000)

  // Check doc 1 & 2 in normal mode and scope to selected
  await page.locator('tr[data-row-id="1"] [role="checkbox"]').click()
  await page.locator('tr[data-row-id="2"] [role="checkbox"]').click()
  await page.getByRole('button', { name: '在所选中检索' }).click()
  await expect(page.getByText('圈定范围：2 部')).toBeVisible()

  // Switch to vector mode -> zero outbound HTTP requests
  await page.getByRole('tab', { name: '向量检索' }).click()
  await expect(page.getByTestId('vector-search-workspace')).toBeVisible()
  await expect(page.getByText('Local E2E Embed')).toBeVisible({ timeout: 10_000 })
  await expect(page.getByText('仅向该服务发送本次查询文字')).toBeVisible()
  await expect(page.getByText('圈定范围：2 部')).toBeVisible()
  expect(recordedRequests.length).toBe(0)

  // Submit query -> exactly 1 POST containing only query text
  await page.getByLabel('向量检索问题').fill('铁路问题')
  const submitBtn = page.getByRole('button', { name: '向量检索', exact: true })
  await expect(submitBtn).toBeEnabled({ timeout: 10_000 })
  await submitBtn.click()
  await expect(page.locator('[data-vector-row="1"]')).toBeVisible({ timeout: 15_000 })
  await expect(page.locator('[data-vector-row="2"]')).toBeVisible()
  expect(recordedRequests.length).toBe(1)
  expect(recordedRequests[0].body.input).toEqual(['铁路问题'])

  // Switch display limit 20 -> 10 -> zero extra model requests
  await page.getByRole('button', { name: '10 部', exact: true }).click()
  await expect(page.getByText('上限 10 部')).toBeVisible()
  expect(recordedRequests.length).toBe(1)

  // Doc 2 has two windows. The first crosses both pages, the second only covers page 2.
  const doc = page.locator('[data-vector-row="2"]')
  const previous = doc.getByRole('button', { name: '上一片段' })
  const next = doc.getByRole('button', { name: '下一片段' })
  const preview = doc.locator('[data-vector-preview]')
  const pageTwo = doc.getByRole('button', { name: '页乙（扫描 2）', exact: true })
  const readerPane = () => page.locator('.reader-session:visible').last()
  await expect(previous).toBeDisabled()
  await doc.locator('[data-vector-preview-toggle]').click()
  await expect(preview.locator('mark')).toHaveCount(2, { timeout: 10_000 })
  await expect(preview).toContainText('页甲（扫描 1）')
  await expect(preview).toContainText('页乙（扫描 2）')
  await expect(preview).toContainText('已到本页末尾')
  await next.click()
  await expect(doc.getByRole('group', { name: '同篇片段' })).toContainText('2 / 2')
  await expect(next).toBeDisabled()
  await expect(preview.locator('mark')).toHaveCount(1)
  await expect(preview.locator('mark')).toContainText('沪宁筹款第二页跨页续文内容')
  await expect(preview).not.toContainText('沪宁筹款第一页')
  await doc.press('Enter')
  await expect(readerPane().locator('.cm-content')).toContainText('沪宁筹款第二页跨页续文内容', { timeout: 15_000 })

  // Going back restores the cross-page hit without redirecting the existing reader.
  await doc.press('ArrowLeft')
  await expect(previous).toBeDisabled()
  await expect(preview.locator('mark')).toHaveCount(2)
  await expect(readerPane().locator('.cm-content')).toContainText('沪宁筹款第二页跨页续文内容')
  expect(recordedRequests.length).toBe(1)
  await doc.getByText('沪宁铁路筹款档', { exact: true }).dblclick()
  await expect(readerPane().locator('.cm-content')).toContainText('沪宁筹款第一页正文内容记录', { timeout: 15_000 })

  // Click the second source of the currently visible passage to jump in the same tab.
  await pageTwo.click()
  await expect(readerPane().locator('.cm-content')).toContainText('沪宁筹款第二页跨页续文内容', { timeout: 15_000 })

  // Enter edit mode, create unsaved draft on page 2 -> clicking old span must guard dirty draft!
  await readerPane().getByRole('button', { name: '校对', exact: true }).click()
  const editor = readerPane().getByLabel('正文校对编辑器', { exact: true })
  await editor.fill('沪宁筹款第二页已修改未保存草稿。')
  await doc.press('ArrowRight')
  await expect(preview.locator('mark')).toHaveCount(1)
  await expect(editor).toContainText('沪宁筹款第二页已修改未保存草稿')
  await pageTwo.click()
  await expect(readerPane()).toContainText('正文未保存，保存后可精确定位片段')
  await expect(editor).toContainText('沪宁筹款第二页已修改未保存草稿')

  // Save formal text -> clicking old span detects stale textVersion and prompts re-search!
  await readerPane().getByRole('button', { name: '保存正文', exact: true }).click()
  await expect(readerPane().getByRole('button', { name: '保存正文', exact: true })).toBeDisabled({ timeout: 10_000 })
  await expect(page.getByText('资料库已更新，建议重新检索')).toBeVisible({ timeout: 10_000 })
  await expect(preview.locator('mark')).toHaveCount(0)
  await expect(preview).toContainText('重新检索')
  await pageTwo.click()
  await expect(readerPane()).toContainText('段落正文已更新，请重新检索后定位')
  expect(recordedRequests).toHaveLength(1)

  // Switch back to normal search -> scope and normal table preserved
  await page.getByRole('tab', { name: '普通检索' }).click()
  await expect(page.locator('tr[data-row-id="1"]')).toBeVisible()
  await expect(page.getByText('圈定范围：2 部')).toBeVisible()
})

test('passage ranking through the desktop bridge keeps two reports and expands an overlapping window locally', async () => {
  const requestsBefore = recordedRequests.length
  await page.getByRole('tab', { name: '向量检索' }).click()
  const workspace = page.getByTestId('vector-search-workspace')
  const scope = workspace.getByRole('button', { name: /^圈定范围/ })
  if (await scope.count()) await scope.click()
  await workspace.getByRole('button', { name: '按片段', exact: true }).click()
  const options = workspace.getByTestId('vector-options-toggle')
  await expect(options).toHaveAttribute('aria-expanded', 'false')
  await expect(options).toContainText('精确 · 仅向量 · 不重排')
  await workspace.getByLabel('向量检索问题').fill('赈灾')
  expect(recordedRequests).toHaveLength(requestsBefore)
  await workspace.getByRole('button', { name: '向量检索', exact: true }).click()
  const reports = workspace.locator('[data-vector-row][data-vector-doc="4"]')
  await expect(reports).toHaveCount(2, { timeout: 15_000 })
  await expect(reports.first()).toContainText('商会发起赈灾义演')
  await expect(reports.last()).toContainText('赈灾公债本月发行')
  await expect(reports.last()).toContainText('另有 1 个重叠片段')
  expect(recordedRequests[requestsBefore].body.input).toEqual(['赈灾'])
  await reports.first().press('ArrowDown')
  await expect(reports.last()).toBeFocused()
  await reports.last().press('Space')
  const folded = workspace.locator('[data-vector-expanded]')
  await expect(folded).toContainText('赈灾续讯公报。')
  await reports.first().locator('[data-vector-preview-toggle]').click()
  await folded.locator('[data-vector-preview-toggle]').click()
  await expect(reports.first().locator('[data-vector-preview] mark')).toContainText('商会发起赈灾义演')
  await expect(folded.locator('[data-vector-preview] mark')).toHaveText('赈灾续讯公报。')
  await workspace.getByRole('button', { name: '按文献', exact: true }).click()
  await expect(workspace.getByText(/仍按片段排名/)).toBeVisible()
  await workspace.getByRole('button', { name: '50 段', exact: true }).click()
  await expect(workspace.getByText(/上限 50 段/)).toBeVisible()
  await expect(folded).toContainText('赈灾续讯公报。')
  await reports.last().press('Enter')
  await expect(page.locator('.reader-session:visible').last().locator('.cm-content'))
    .toContainText('赈灾公债本月发行', { timeout: 15_000 })
  expect(recordedRequests).toHaveLength(requestsBefore + 1)
})

test('invalid ranking and cache identifiers cannot trigger a fresh encoding request', async () => {
  const before = recordedRequests.length
  const failures = await page.evaluate(async () => {
    const api = window.shiliao!
    if (!api.vector) throw new Error('Vector bridge unavailable')
    const { generation } = await api.libraries.snapshot()
    const request = {
      generation, requestId: 'invalid-ranking-qa', query: '合成输入', scope: null, limit: 20 as const,
      filters: { docType: '', tag: '', isbn: '', pubFrom: '', pubTo: '', unknownYearOnly: false, timeFrom: '', timeTo: '', confirmedOnly: false },
    }
    return [
      // @ts-expect-error Check the runtime boundary with an invalid renderer payload.
      await api.vector.search({ ...request, rankBy: 'invalid' }),
      await api.vector.search({ ...request, rankBy: 'passage', reuseQueryId: 'q'.repeat(129) }),
    ]
  })
  expect(failures).toMatchObject([
    { ok: false, error: { message: '排名方式无效。' } },
    { ok: false, error: { message: '向量检索会话标识无效，请重新检索。' } },
  ])
  expect(recordedRequests).toHaveLength(before)
})

test('choose structured space, build and verify local index, then rerank hybrid hits and rescan locally', async () => {
  const before = recordedRequests.length
  await page.getByRole('button', { name: '库管理', exact: true }).click()
  await page.getByRole('button', { name: '检索空间与索引', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '检索空间与索引' })
  const action = (name: string) => dialog.getByRole('button', { name, exact: true })
  await dialog.getByRole('combobox', { name: '检索空间' }).click()
  await page.getByRole('option', { name: /按结构细分/ }).click()
  await action('切换到此空间').click()
  await page.getByRole('alertdialog').getByRole('button', { name: '确认切换' }).click()
  await expect(dialog).toContainText('已切换检索空间')
  await action('试算磁盘空间').click()
  await expect(dialog).toContainText('构建需')
  await action('构建快速索引').click()
  await expect(dialog).toContainText('快速索引已校验通过')
  await action('校验快速索引').click()
  await expect(action('关闭')).toBeEnabled()
  await expect(dialog).toContainText('快速索引已校验通过')
  await action('关闭').click()
  await page.getByRole('button', { name: '全目', exact: true }).click()
  await page.getByRole('tab', { name: '向量检索' }).click()
  const workspace = page.getByTestId('vector-search-workspace')
  const btn = (name: string) => workspace.getByRole('button', { name, exact: true })
  const scope = workspace.getByRole('button', { name: /^圈定范围/ })
  if (await scope.count()) await scope.click()
  await btn('按片段').click()
  const options = workspace.getByTestId('vector-options-toggle')
  await expect(options).toHaveAttribute('aria-expanded', 'false')
  await options.click()
  await btn('快速').click()
  await btn('混合').click()
  await workspace.getByLabel('向量检索问题').fill('赈灾')
  await workspace.getByLabel('全文关键词').fill('公债')
  await workspace.getByRole('combobox', { name: '重排服务' }).click()
  await page.getByRole('option', { name: /Local E2E Rerank/ }).click()
  await expect(btn('向量检索')).toBeDisabled()
  expect(recordedRequests).toHaveLength(before)
  const consent = workspace.getByRole('checkbox', { name: '授权本次重排' })
  await consent.click()
  await options.click()
  await expect(options).toContainText('快速 · 混合 · 重排 20 条')
  await expect(workspace.getByRole('combobox', { name: '重排服务' })).toBeHidden()
  await expect(workspace.getByRole('group', { name: '重排条数' })).toContainText('Local E2E Rerank')
  await expect(consent).toBeVisible()
  await expect(consent).toBeChecked()
  await workspace.getByLabel('全文关键词').fill('义演')
  await expect(consent).not.toBeChecked()
  await expect(btn('向量检索')).toBeDisabled()
  await workspace.getByLabel('全文关键词').fill('公债')
  await consent.click()
  expect(recordedRequests).toHaveLength(before)
  await btn('向量检索').click()
  await expect(workspace.getByText('快速检索', { exact: true })).toBeVisible()
  await expect(workspace.getByText('混合召回', { exact: true })).toBeVisible()
  await expect(workspace.locator('[data-vector-row][data-vector-doc="5"]')).toHaveCount(2)
  await expect(workspace.locator('[data-vector-row]').first()).toContainText('重排分 0.9500')
  await expect(consent).not.toBeChecked()
  expect(recordedRequests.slice(before).map(r => r.url)).toEqual(['/v1/embeddings', '/v1/rerank'])
  expect(recordedRequests[before].body.input).toEqual(['赈灾'])
  const payload = recordedRequests[before + 1].body
  expect(payload.query).toBe('赈灾')
  expect(payload.documents.length).toBeLessThanOrEqual(20)
  expect(payload.documents.every((s: string) => Array.from(s).length <= 240)).toBe(true)
  await btn('本地改用精确检索').click()
  await expect(workspace.getByText('精确检索', { exact: true })).toBeVisible()
  await expect(workspace.locator('[data-vector-row]').first()).toContainText('融合分')
  await btn('本地改用快速检索').click()
  await expect(workspace.getByText('快速检索', { exact: true })).toBeVisible()
  expect(recordedRequests).toHaveLength(before + 2)
})

test('an already indexed document can receive a separately authorized, page-scoped AI segmentation', async () => {
  const before = recordedRequests.length
  await page.getByRole('button', { name: '库管理', exact: true }).click()
  await page.getByRole('button', { name: '检索空间与索引', exact: true }).click()
  const manager = page.getByRole('dialog', { name: '检索空间与索引' })
  await manager.getByRole('combobox', { name: '检索空间' }).click()
  await page.getByRole('option', { name: /自定义/ }).click()
  const switchSpace = manager.getByRole('button', { name: '切换到此空间' })
  if (await switchSpace.count()) {
    await switchSpace.click()
    await page.getByRole('alertdialog').getByRole('button', { name: '确认切换' }).click()
    await expect(manager).toContainText('已切换检索空间')
  }
  await manager.getByRole('button', { name: '关闭', exact: true }).click()
  await page.getByRole('button', { name: '全目', exact: true }).click()
  await page.getByRole('tab', { name: '普通检索' }).click()
  const row = page.locator('tr[data-row-id="1"]')
  await expect(row.locator('.vector-coverage')).toContainText('已完成')
  const clear = page.getByRole('button', { name: '清空选择', exact: true })
  if (await clear.count()) await clear.click()
  await row.getByRole('checkbox').click()
  await page.getByRole('button', { name: '批量向量化', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '补向量化', exact: true })
  await dialog.getByLabel('向量化原件页码范围').fill('1')
  await dialog.getByRole('combobox', { name: '文本切块', exact: true }).click()
  await page.getByRole('option', { name: '按结构细分' }).click()
  await dialog.getByRole('combobox', { name: '辅助切分服务' }).click()
  await page.getByRole('option', { name: /Local E2E Segment/ }).click()
  const create = dialog.getByRole('button', { name: '创建 1 个文献任务' })
  await expect(create).toBeDisabled()
  await dialog.getByRole('button', { name: '试算向量用量' }).click()
  await expect(dialog).toContainText('预计辅助切分 1 页')
  await expect(dialog).toContainText('新细分空间需手动切换')
  expect(recordedRequests).toHaveLength(before)
  await dialog.getByRole('checkbox', { name: '授权本次 AI 辅助切分' }).click()
  await create.click()
  await expect(dialog).toBeHidden()
  await expect.poll(() => page.evaluate(async () => (await window.shiliao!.tasks.list!()).rows.find(task => task.kind === 'embed')?.state)).toBe('done')
  const sent = recordedRequests.slice(before)
  expect(sent.map(row => row.url)).toEqual(['/v1/chat/completions', '/v1/embeddings'])
  const original = '铁路垄断史料第0条详述经费与建设。'.repeat(2)
  expect(sent[0].body.messages.at(-1).content).toBe(original)
  expect(sent[1].body.input).toEqual([original.slice(0, 8), original.slice(8)])
  const saved = await page.evaluate(async () => {
    const api = window.shiliao!
    return api.imports.defaults!((await api.libraries.snapshot()).generation)
  })
  expect(saved.index_config?.text_chunking.mode).toBe('custom')
})
