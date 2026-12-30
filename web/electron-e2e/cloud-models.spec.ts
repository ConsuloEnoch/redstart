import { desktopAppArgs, desktopExecutable } from './desktop-import-helpers'
import { chromium, expect, test, type Browser, type Page } from '@playwright/test'
import { spawn, spawnSync, type ChildProcess } from 'node:child_process'
import { createServer } from 'node:http'
import { mkdir, readFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const root = path.resolve(fileURLToPath(new URL('../../', import.meta.url)))
const web = path.join(root, 'web'), boundary = path.join(root, '.tmp', `cloud-desktop-${Date.now()}`)
const executable = desktopExecutable('out-cloud-models')
const python = path.join(root, '.venv', 'Scripts', 'python.exe')
let browser: Browser | undefined, child: ChildProcess | undefined, page: Page

async function launch() {
  await mkdir(boundary, { recursive: true })
  child = spawn(executable, desktopAppArgs(), { cwd: web, windowsHide: true, env: { ...process.env,
    SK_ELECTRON_DEMO: '0', SK_ELECTRON_USER_DATA: path.join(boundary, 'settings'),
    SK_RUNTIME_DIR: path.join(boundary, 'runtime'), SK_ELECTRON_TEST: '1',
    SK_ELECTRON_TEST_ROOT: boundary, SK_ELECTRON_TEST_PORT: '9341' } })
  for (let attempt = 0; attempt < 120; attempt++) {
    try { browser = await chromium.connectOverCDP('http://127.0.0.1:9341'); break }
    catch { await new Promise(resolve => setTimeout(resolve, 100)) }
  }
  if (!browser) throw new Error('Cloud desktop launch failed')
  for (let attempt = 0; attempt < 120; attempt++) {
    const renderer = browser.contexts()[0].pages().find(tab => tab.url().startsWith('app://renderer/index.html'))
    if (renderer) { page = renderer; break }
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  await expect(page.getByText('Electron 已连接')).toBeVisible()
}

test.afterEach(async () => {
  await page?.evaluate(() => window.shiliao!.host.quitForTest!()).catch(() => {})
  await browser?.close().catch(() => {})
  browser = undefined
  await new Promise(resolve => setTimeout(resolve, 500))
  child?.kill(); child = undefined
})

// Archived schema2 UI contract: the exact 8/5-field bundle was superseded by
// separate services and ingestion settings. Current coverage: model-services-v3.spec.ts.
test.skip('archived schema2 cloud-only desktop exposes 8 and 5 fields, protects keys and imports synthetic PDF with vectors', async () => {
  test.setTimeout(120_000)
  const calls: Array<{ path: string; body: any; authorization: string | undefined }> = []
  const server = createServer(async (request, response) => {
    let text = ''; for await (const chunk of request) text += chunk
    const body = JSON.parse(text)
    calls.push({ path: request.url!, body, authorization: request.headers.authorization })
    const data = request.url!.endsWith('/embeddings')
      ? { data: body.input.map((_: unknown, index: number) => ({ index, embedding: [1, 2, 3] })) }
      : { choices: [{ finish_reason: 'stop', message: { content: '完整的云端合成正文' } }] }
    response.setHeader('Content-Type', 'application/json'); response.end(JSON.stringify(data))
  })
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  const port = (server.address() as { port: number }).port
  try {
    await launch()
    const empty = await page.evaluate(() => window.shiliao!.models!.list())
    expect(empty.profiles).toEqual([]); expect(empty.default_id).toBeFalsy()
    await page.evaluate(async directory => window.shiliao!.host.registerPathsForTest!([directory], 'parent'), boundary)
    await page.getByRole('button', { name: '新建资料库', exact: true }).click()
    await page.getByLabel('资料库名称').fill('云端合成验收')
    await page.getByRole('button', { name: '创建并打开', exact: true }).click()
    await page.getByRole('button', { name: '文献管理', exact: true }).click()
    await page.getByRole('button', { name: '导入设置', exact: true }).click()
    await expect(page.getByTestId('vision-basic').locator('input')).toHaveCount(8)
    await expect(page.getByTestId('embedding-basic').locator('input')).toHaveCount(5)
    expect(await page.getByTestId('vision-advanced').getAttribute('open')).toBeNull()
    expect(await page.getByTestId('embedding-advanced').getAttribute('open')).toBeNull()
    expect(await page.getByLabel('当前处理方式', { exact: true }).locator('option').allTextContents()).not.toContain('CPU OCR')
    expect(await page.locator('.model-settings-dialog input[aria-label*="Python"]').count()).toBe(0)
    await page.screenshot({ path: path.join(root, 'docs', 'gui', 'assets', 'cloud-model-fields.png') })
    await page.getByLabel('vision配置名称', { exact: true }).fill('云端合成配置')
    for (const role of ['vision', 'embedding']) {
      await page.getByLabel(role + '服务商', { exact: true }).fill('自由填写的服务商')
      await page.getByLabel(role + 'Base URL', { exact: true }).fill(`http://127.0.0.1:${port}/v1`)
      await page.getByLabel(role + '模型', { exact: true }).fill(role + '-synthetic')
      await page.getByLabel(role + '密钥', { exact: true }).fill('synthetic-' + role + '-key')
    }
    await page.getByLabel('vision请求并发', { exact: true }).fill('2')
    await page.getByLabel('向量维度', { exact: true }).fill('3')
    await page.getByTestId('vision-advanced').locator('summary').click()
    await page.getByLabel('visionPDF渲染DPI', { exact: true }).fill('160')
    await page.getByTestId('embedding-advanced').locator('summary').click()
    await page.getByLabel('embedding模型输入上限（tokens）', { exact: true }).fill('64')
    await page.getByLabel('正文成功入库后向量化（默认关闭）', { exact: true }).check()
    await page.getByRole('button', { name: '保存并使用', exact: true }).click()
    await expect(page.getByRole('dialog', { name: '导入设置' })).toHaveCount(0)
    let saved = (await page.evaluate(() => window.shiliao!.models!.list())).profiles[0]!
    expect(saved.key_set).toMatchObject({ vision: true, embedding: true })
    expect(saved.vision!.timeout).toBe(120); expect(saved.embedding!.timeout).toBe(120)
    const originalKey = saved.vision!.key_ref
    expect(await readFile(saved.source_path!, 'utf8')).not.toContain('synthetic-vision-key')
    await page.getByRole('button', { name: '导入设置', exact: true }).click()
    await page.getByLabel('vision配置名称', { exact: true }).fill('更名后云端合成配置')
    await page.getByRole('button', { name: '保存并使用', exact: true }).click()
    saved = (await page.evaluate(() => window.shiliao!.models!.list())).profiles[0]!
    expect(saved.vision!.key_ref).toBe(originalKey)
    expect(saved.vision!.render_dpi).toBe(160); expect(saved.embedding!.max_tokens).toBe(64)
    await page.getByRole('button', { name: '导入设置', exact: true }).click()
    await page.getByTestId('vision-advanced').locator('summary').click()
    await page.getByLabel('vision清除密钥', { exact: true }).check()
    await page.getByRole('button', { name: '保存并使用', exact: true }).click()
    saved = (await page.evaluate(() => window.shiliao!.models!.list())).profiles[0]!
    expect(saved.key_set!.vision).toBe(false); expect(saved.embedding!.key_ref).toBeTruthy()
    const source = path.join(boundary, '云端合成.pdf')
    const made = spawnSync(python, ['-X', 'utf8', '-c', "import pymupdf,sys;d=pymupdf.open();[d.new_page().insert_text((30,40),'Synthetic page '+str(n)) for n in range(2)];d.save(sys.argv[1]);d.close()", source], { cwd: root, windowsHide: true, encoding: 'utf8' })
    expect(made.status, made.stderr).toBe(0)
    const original = await readFile(source)
    await page.evaluate(async file => window.shiliao!.host.registerPathsForTest!([file], 'file'), source)
    await page.getByRole('button', { name: '选择文件…', exact: true }).click()
    await page.getByRole('button', { name: /^(开始|刷新)预检$/ }).click()
    await expect(page.locator('.import-plan table')).toBeVisible()
    await page.locator('.import-summary .remote-consent input').check()
    await expect(page.getByRole('button', { name: '确认导入 1 部', exact: true })).toBeEnabled()
    await page.getByRole('button', { name: '确认导入 1 部', exact: true }).click()
    await expect.poll(async () => (await page.evaluate(() => window.shiliao!.tasks.snapshot())).state, { timeout: 30_000 }).toBe('done')
    const database = path.join(boundary, '云端合成验收', 'library.sqlite3')
    const checked = spawnSync(python, ['-X', 'utf8', '-c', "import sqlite3,json,sys;c=sqlite3.connect(sys.argv[1]);print(json.dumps({'pages':c.execute('SELECT ocr_status,ocr_text FROM pages').fetchall(),'vectors':c.execute('SELECT dim,length(vec) FROM page_vectors').fetchall()}));c.close()", database], { windowsHide: true, encoding: 'utf8' })
    expect(checked.status, checked.stderr).toBe(0)
    expect(JSON.parse(checked.stdout)).toEqual({ pages: [['done', '完整的云端合成正文'], ['done', '完整的云端合成正文']], vectors: [[3, 12], [3, 12]] })
    expect(await readFile(source)).toEqual(original)
    expect(calls.filter(call => call.path.endsWith('/chat/completions'))).toHaveLength(2)
    expect(calls.filter(call => call.path.endsWith('/chat/completions')).every(call => !call.authorization)).toBe(true)
    expect(calls.filter(call => call.path.endsWith('/embeddings')).every(call => call.authorization === 'Bearer synthetic-embedding-key')).toBe(true)
    await page.getByRole('button', { name: '全目', exact: true }).click()
    await expect(page.locator('.web1-table')).toContainText('云端合成')
    await page.screenshot({ path: path.join(root, 'docs', 'gui', 'assets', 'cloud-model-import.png') })
  } finally { await new Promise<void>(resolve => server.close(() => resolve())) }
})
