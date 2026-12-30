import { chromium, expect, test, type Browser, type Locator, type Page } from '@playwright/test'
import { spawn, spawnSync, type ChildProcess } from 'node:child_process'
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { desktopExecutable, desktopAppArgs, selectModelChoice,documentTask,expectImportValue,importSource,selectImportValue,setImportToggle } from './desktop-import-helpers'

const root = path.resolve(fileURLToPath(new URL('../../', import.meta.url)))
const web = path.join(root, 'web')
const boundary = path.join(root, '.tmp', `model-services-v3-${Date.now()}-${process.pid}`)
const runtime = path.join(boundary, 'runtime')
const executable = desktopExecutable('out-document-import-compact')
const python = path.join(root, '.venv', 'Scripts', 'python.exe')
const ocrKey = 'synthetic-paddle-v3-token'
const embeddingKey = 'synthetic-qwen-v3-key'
const pageText: Record<number, string> = {
  2: 'PAGE_TWO_MARKER 第二物理页的合成正文，用于验证连续原页可以共同组成一个向量文本块。',
  3: 'PAGE_THREE_MARKER 第三物理页继续同一段合成史料，并保留精确的原文件页码来源映射。',
}
let browser: Browser | undefined, child: ChildProcess | undefined, page: Page | undefined

function runPython(script: string, ...args: string[]) {
  const result = spawnSync(python, ['-X', 'utf8', '-c', script, ...args], {
    cwd: root, windowsHide: true, encoding: 'utf8', env: { ...process.env, SK_RUNTIME_DIR: runtime, PYTHONUTF8: '1' },
  })
  if (result.status !== 0) throw new Error(`Fixture Python failed: ${result.stderr || result.error || result.stdout}`)
  return result.stdout.trim()
}

async function launch(fixture = '') {
  const directory = path.join(boundary, fixture)
  await mkdir(directory, { recursive: true })
  const reservation = createServer()
  await new Promise<void>(resolve => reservation.listen(0, '127.0.0.1', resolve))
  const cdpPort = (reservation.address() as { port: number }).port
  await new Promise<void>((resolve, reject) => reservation.close(error => error ? reject(error) : resolve()))
  let diagnostics = ''
  const env: NodeJS.ProcessEnv = { ...process.env,
    SK_ELECTRON_DEMO: '0', SK_ELECTRON_USER_DATA: path.join(directory, 'settings'), SK_RUNTIME_DIR: path.join(directory, 'runtime'),
    SK_ELECTRON_TEST: '1', SK_ELECTRON_TEST_ROOT: directory, SK_ELECTRON_TEST_PORT: String(cdpPort),
    SK_ZOTERO_BRIDGE_DIR: path.join(directory, 'synthetic-bridge'),
    NO_PROXY: '127.0.0.1,localhost', no_proxy: '127.0.0.1,localhost',
  }
  delete env.ELECTRON_RUN_AS_NODE
  delete env.SK_STARTUP_LIBRARY
  child = spawn(executable, desktopAppArgs(), { cwd: web, windowsHide: true, env })
  child.on('error', error => { diagnostics += String(error) })
  child.stderr?.on('data', data => { diagnostics += String(data) })
  for (let attempt = 0; attempt < 240; attempt++) {
    try { browser = await chromium.connectOverCDP(`http://127.0.0.1:${cdpPort}`); break }
    catch { await new Promise(resolve => setTimeout(resolve, 100)) }
  }
  if (!browser) throw new Error(`Model service desktop launch failed: ${diagnostics.slice(-3000)}`)
  for (let attempt = 0; attempt < 120; attempt++) {
    page = browser.contexts()[0]?.pages().find(tab => tab.url().startsWith('app://renderer/index.html'))
    if (page) break
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  if (!page) throw new Error('Electron renderer did not open')
  await expect(page.getByText('Electron 已连接')).toBeVisible()
  // Only archive and an explicit library switch retain confirmations.
  page.on('dialog', dialog => dialog.accept())
  return page
}

async function stop() {
  await page?.evaluate(() => window.shiliao!.host.quitForTest!()).catch(() => {})
  await browser?.close().catch(() => {})
  browser = undefined; page = undefined
  await new Promise(resolve => setTimeout(resolve, 500))
  child?.kill(); child = undefined
}

async function createLibrary(renderer: Page, name: string) {
  await renderer.evaluate(directory => window.shiliao!.host.registerPathsForTest!([directory], 'parent'), boundary)
  const switching = await renderer.evaluate(async () => (await window.shiliao!.libraries.snapshot()).mode === 'ready')
  await renderer.getByRole('button', { name: '选择资料库', exact: true }).click()
  await renderer.getByRole('menuitem', { name: '新建资料库', exact: true }).click()
  if (switching) {
    await renderer.getByRole('alertdialog', { name: '切换资料库？' }).getByRole('button', { name: '继续新建' }).click()
  }
  await renderer.getByLabel('资料库名称', { exact: true }).fill(name)
  await renderer.getByRole('button', { name: '创建并打开', exact: true }).click()
  await expect.poll(async () => (await renderer.evaluate(() => window.shiliao!.libraries.snapshot())).name).toBe(name)
  await renderer.getByRole('button', { name: '文献管理', exact: true }).click()
  await expect(renderer.getByLabel('入库业务设置', { exact: true })).toBeVisible()
  await expectImportValue(renderer,'解析模型','')
  await expect(renderer.getByLabel('是否向量化', { exact: true })).not.toBeChecked()
  const defaults = await renderer.evaluate(async () => {
    const library = await window.shiliao!.libraries.snapshot()
    return window.shiliao!.imports.defaults!(library.generation)
  })
  expect(defaults.config.parser.model_id).toBeNull()
  expect(defaults.config.embedding.model_id).toBeNull()
  return path.join(boundary, name)
}

async function doneImport(renderer: Page) {
  await expect.poll(async () => {
    const task = await renderer.evaluate(async () => {
      const generation=(await window.shiliao!.libraries.snapshot()).generation
      return (await window.shiliao!.tasks.list!()).rows.filter(row=>row.library_generation===generation&&row.kind==='ingest').sort((a,b)=>(b.job_id||0)-(a.job_id||0))[0]
    })
    return task && ['done', 'partial', 'failed', 'cancelled'].includes(task.state) ? task.state : 'active'
  }, { timeout: 45_000 }).toBe('done')
}

async function expectModelFieldOrder(dialog: Locator) {
  expect(await dialog.getByRole('combobox').evaluateAll(fields =>
    fields.slice(0, 3).map(field => field.getAttribute('aria-label')))).toEqual(['模型类型', '模型平台', '模型名称'])
}

async function modelCandidates(dialog: Locator) {
  const button = dialog.getByRole('button', { name: '选择模型候选', exact: true })
  if (!await button.count() || !await button.isVisible() || !await button.isEnabled()) return []
  const field = dialog.getByRole('combobox', { name: '模型名称', exact: true })
  const listbox = dialog.getByRole('listbox', { name: '模型候选', exact: true })
  await button.click()
  await expect(listbox).toBeVisible()
  await expect(field).toHaveAttribute('aria-expanded', 'true')
  const values = (await listbox.getByRole('option').allTextContents()).map(value => value.trim())
  await field.press('Escape')
  await expect(listbox).toBeHidden()
  await expect(dialog).toBeVisible()
  return values
}

async function chooseModelCandidate(dialog: Locator, value: string) {
  const field = dialog.getByRole('combobox', { name: '模型名称', exact: true })
  await dialog.getByRole('button', { name: '选择模型候选', exact: true }).click()
  const listbox = dialog.getByRole('listbox', { name: '模型候选', exact: true })
  await expect(listbox).toBeVisible()
  if(value==='pipeline')await dialog.page().screenshot({path:path.join(boundary,'model-platform-candidates.png'),fullPage:true})
  await listbox.getByRole('option', { name: value, exact: true }).click()
  await expect(field).toHaveValue(value)
  await expect(field).toHaveAttribute('aria-expanded', 'false')
  await expect(listbox).toBeHidden()
  await expect(field).toBeFocused()
}

function multipart(request: IncomingMessage, body: Buffer) {
  const boundaryMatch = /boundary=(?:"([^"]+)"|([^;\s]+))/.exec(request.headers['content-type'] || '')
  if (!boundaryMatch) throw new Error('Paddle request did not use multipart/form-data')
  const delimiter = Buffer.from('--' + (boundaryMatch[1] || boundaryMatch[2]))
  const fields: Record<string, Buffer> = {}
  let offset = body.indexOf(delimiter)
  while (offset >= 0) {
    const start = offset + delimiter.length
    const next = body.indexOf(delimiter, start)
    if (next < 0) break
    const headerEnd = body.indexOf('\r\n\r\n', start)
    if (headerEnd >= 0 && headerEnd < next) {
      const headers = body.subarray(start, headerEnd).toString('latin1')
      const name = /\bname="([^"]+)"/.exec(headers)?.[1]
      if (name) fields[name] = body.subarray(headerEnd + 4, next - 2)
    }
    offset = next
  }
  return fields
}

interface WireCall { method: string; path: string; authorization?: string; body?: any }

function json(response: ServerResponse, value: unknown) {
  response.writeHead(200, { 'Content-Type': 'application/json' }); response.end(JSON.stringify(value))
}

test.afterEach(async ({}, testInfo) => {
  if (page && testInfo.status !== testInfo.expectedStatus) {
    await testInfo.attach('失败时桌面', { body: await page.screenshot({ fullPage: true }), contentType: 'image/png' }).catch(() => {})
    const task = await page.evaluate(() => window.shiliao!.tasks.snapshot()).catch(() => null)
    await testInfo.attach('失败时任务状态', { body: JSON.stringify(task, null, 2), contentType: 'application/json' })
  }
  await stop()
})

test('online presets keep provider, endpoint and model across a restart without sending user data', async ({}, info) => {
  const fixture = 'online-presets'
  const renderer = await launch(fixture)
  const settings = (p: Page) => p.getByRole('button', { name: '设置', exact: true }).click()
  await settings(renderer)
  const dialog = renderer.getByRole('dialog', { name: '新增模型', exact: true })
  const add = renderer.getByRole('button', { name: '新增模型', exact: true })
  const entries = [
    ['ocr', 'glm-ocr', 'glm-ocr', 'https://open.bigmodel.cn/api/paas/v4'],
    ['embedding', 'compatible:硅基流动', 'BAAI/bge-m3', 'https://api.siliconflow.cn/v1'],
    ['multimodal_embedding', 'cohere-multimodal', 'embed-v5.0-pro', 'https://api.cohere.com/v2'],
    ['rerank', 'siliconflow-rerank', 'Qwen/Qwen3-Reranker-4B', 'https://api.siliconflow.cn/v1'],
  ] as const
  for (const [type, platform, model, base] of entries) {
    await add.click()
    if (type !== 'ocr') await selectModelChoice(dialog, '模型类型', type)
    await selectModelChoice(dialog, '模型平台', platform)
    await chooseModelCandidate(dialog, model)
    await expect(dialog.getByLabel('服务Base URL')).toHaveValue(base)
    if (type === 'embedding') {
      await dialog.getByLabel('服务Base URL').fill('https://proxy.invalid/v1')
      await dialog.getByLabel('服务API Key', { exact: true }).fill('synthetic-preset-key')
    }
    await dialog.getByRole('button', { name: '保存修改' }).click()
    await expect(dialog).toHaveCount(0)
  }
  await stop()
  const reopened = await launch(fixture)
  await settings(reopened)
  const read = () => reopened.evaluate(async () => (await window.shiliao!.modelServices!.list()).services)
  const services = await read()
  expect(services).toHaveLength(entries.length)
  expect(JSON.stringify(services)).not.toContain('synthetic-preset-key')
  expect(services.find(s => s.type === 'embedding')).toMatchObject({
    model: 'BAAI/bge-m3', provider: '硅基流动', protocol: 'openai-compatible', key_set: true,
    base_url: 'https://proxy.invalid/v1', capabilities: { max_input_tokens:8192 },
  })
  await reopened.getByRole('button', { name: '编辑 BAAI/bge-m3' }).click()
  const edit = reopened.getByRole('dialog', { name: '编辑模型' })
  await expect(edit.getByLabel('模型平台')).toHaveText('硅基流动')
  await expect(edit.getByLabel('服务Base URL')).toHaveValue('https://proxy.invalid/v1')
  await selectModelChoice(edit, '模型平台', 'compatible:OpenAI')
  await edit.getByRole('button', { name: '保存修改' }).click()
  await expect(edit.getByRole('alert')).toContainText('新密钥')
  await reopened.screenshot({ path:info.outputPath('preset-credential-guard.png') })
  await edit.getByRole('button', { name: '取消', exact: true }).click()
  expect(await read()).toEqual(services)
  expect((await reopened.evaluate(() => window.shiliao!.tasks.list!())).rows).toHaveLength(0)
})

test('OCR direct settings persist independently for MinerU and Bailian without remote requests', async ({}, info) => {
  const fixture = 'ocr-direct'
  const renderer = await launch(fixture)
  // Exercise the actual bridge with a forbidden target. No valid host is probed.
  await expect(renderer.evaluate(() => window.shiliao!.modelServices!.checkMineruDirect!('https://example.invalid/api/v4')))
    .rejects.toThrow(/MinerU/)
  await renderer.getByRole('button', { name: '设置', exact: true }).click()
  const add = renderer.getByRole('button', { name: '新增模型', exact: true })
  const dialog = renderer.getByRole('dialog', { name: '新增模型' })
  const save = async (editor: Locator) => {
    await editor.getByRole('button', { name: '保存修改', exact: true }).click()
    await expect(editor).toHaveCount(0)
  }
  await add.click()
  await selectModelChoice(dialog, '模型平台', 'mineru-api')
  const mineru = dialog.getByRole('checkbox', { name: 'MinerU 直连（Windows）' })
  await expect(mineru).not.toBeChecked()
  await mineru.check()
  await expect(dialog.getByRole('button', { name: '验证直连' })).toBeEnabled()
  await save(dialog)
  await add.click()
  await selectModelChoice(dialog, '模型平台', 'dashscope-ocr')
  await expect(dialog.getByLabel('模型名称', { exact: true })).toHaveValue('qwen3.5-ocr')
  expect(await modelCandidates(dialog)).toEqual(['qwen3.5-ocr', 'qwen-vl-ocr'])
  await dialog.getByLabel('服务Workspace ID').fill('synthetic-ocr')
  const bailian = dialog.getByRole('checkbox', { name: '百炼直连（Windows）' })
  await expect(bailian).not.toBeChecked()
  await bailian.check()
  await save(dialog)
  await stop()

  const reopened = await launch(fixture)
  const read = () => reopened.evaluate(async () => (await window.shiliao!.modelServices!.list()).services)
  const saved = await read()
  expect(saved).toHaveLength(2)
  const m = saved.find(item => item.protocol === 'mineru-api')
  const q = saved.find(item => item.protocol === 'dashscope-ocr')
  expect(m).toMatchObject({ type: 'ocr', model: 'vlm', mineru_direct: true, key_set: false })
  expect(m!.bailian_direct).toBeFalsy()
  expect(q).toMatchObject({
    type: 'ocr', provider: '阿里云百炼', model: 'qwen3.5-ocr', bailian_direct: true, key_set: false,
    base_url: 'https://synthetic-ocr.cn-beijing.maas.aliyuncs.com/api/v1', capabilities: { max_pages_per_request: 1 },
  })
  expect(q!.mineru_direct).toBeFalsy()
  await reopened.getByRole('button', { name: '设置', exact: true }).click()
  await reopened.getByRole('button', { name: '编辑 vlm', exact: true }).click()
  const editor = reopened.getByRole('dialog', { name: '编辑模型' })
  const toggle = editor.getByRole('checkbox', { name: 'MinerU 直连（Windows）' })
  await expect(toggle).toBeChecked()
  await reopened.screenshot({ path: info.outputPath('mineru-direct-saved.png') })
  await toggle.uncheck()
  await save(editor)
  const after = await read()
  const changed = after.find(item => item.id === m!.id)
  expect(changed).toBeDefined()
  expect(changed!.mineru_direct).toBeFalsy()
  expect(changed!.revision).not.toBe(m!.revision)
  expect(after.find(item => item.id === q!.id)).toMatchObject({ bailian_direct: true, revision: q!.revision })
  await reopened.getByRole('button', { name: '编辑 qwen3.5-ocr', exact: true }).click()
  await expect(editor.getByRole('checkbox', { name: '百炼直连（Windows）' })).toBeChecked()
  await reopened.screenshot({ path: info.outputPath('bailian-ocr-direct-saved.png') })
  await editor.getByRole('button', { name: '取消', exact: true }).click()
  expect((await reopened.evaluate(() => window.shiliao!.tasks.list!())).rows).toHaveLength(0)
})

test('independent native services, selected PDF pages, cross-page dense index and unconfigured TXT library', async ({}, testInfo) => {
  test.setTimeout(120_000)
  await testInfo.attach('隔离验收目录', { body: boundary, contentType: 'text/plain' })
  const calls: WireCall[] = [], failures: string[] = []
  const uploads: Array<{ pages: number[]; model: string; options: any; batch: string; polls: number }> = []
  let releaseParser = () => {}, releaseVectors = () => {}
  const parserGate = new Promise<void>(resolve => { releaseParser = resolve })
  const vectorGate = new Promise<void>(resolve => { releaseVectors = resolve })
  let base = ''
  const server = createServer(async (request, response) => {
    try {
      const chunks: Buffer[] = []
      for await (const chunk of request) chunks.push(Buffer.from(chunk))
      const body = Buffer.concat(chunks)
      const call: WireCall = { method: request.method!, path: request.url!, authorization: request.headers.authorization }
      calls.push(call)
      if (request.method === 'POST' && request.url === '/api/v2/ocr/jobs') {
        const fields = multipart(request, body)
        if (!fields.file) throw new Error('Paddle multipart omitted file')
        const uploaded = path.join(boundary, `paddle-upload-${uploads.length + 1}.pdf`)
        await writeFile(uploaded, fields.file)
        const physical = JSON.parse(runPython("import pymupdf,json,sys;d=pymupdf.open(sys.argv[1]);print(json.dumps([p.get_text().strip() for p in d]));d.close()", uploaded)) as string[]
        const pages = physical.map(text => Number(/Synthetic physical (\d+)/.exec(text)?.[1]))
        if (pages.join(',') !== '2,3') throw new Error('Paddle upload included unselected source pages: ' + pages.join(','))
        uploads.push({ pages, model: fields.model!.toString(), options: JSON.parse(fields.optionalPayload!.toString()), batch: fields.batchId!.toString(), polls: 0 })
        json(response, { code: 0, data: { jobId: `fixture-${uploads.length}` } })
      } else if (request.method === 'GET' && /^\/api\/v2\/ocr\/jobs\/fixture-\d+$/.test(request.url!)) {
        const job = uploads[Number(request.url!.split('-').at(-1)) - 1]!
        job.polls++
        if (job.polls > 1) await parserGate
        json(response, { code: 0, data: { state: job.polls === 1 ? 'pending' : 'done',
          resultUrl: { jsonUrl: `${base}/result/fixture-${uploads.indexOf(job) + 1}.jsonl` } } })
      } else if (request.method === 'GET' && /^\/result\/fixture-\d+\.jsonl$/.test(request.url!)) {
        const index = Number(/fixture-(\d+)/.exec(request.url!)![1]) - 1
        const results = uploads[index]!.pages.map(number => ({ markdown: { text: pageText[number] },
          prunedResult: { page_size: [300, 180], parsing_res_list: [{ block_label: 'text', block_content: pageText[number], block_bbox: [15, 20, 285, 150] }] } }))
        response.writeHead(200, { 'Content-Type': 'application/x-ndjson' })
        response.end(JSON.stringify({ result: { layoutParsingResults: results } }) + '\n')
      } else if (request.method === 'POST' && request.url === '/api/v1/services/embeddings/text-embedding/text-embedding') {
        call.body = JSON.parse(body.toString())
        const texts = call.body.input?.texts
        if (call.body.model !== 'text-embedding-v4' || !Array.isArray(texts) ||
            call.body.parameters?.dimension !== 1024 || call.body.parameters?.text_type !== 'document' || call.body.parameters?.output_type !== 'dense')
          throw new Error('Qwen did not receive its native texts/dimension/text_type/dense contract')
        if (texts.some((value: string) => value.includes('PAGE_TWO_MARKER'))) await vectorGate
        json(response, { output: { embeddings: texts.map((_: unknown, index: number) => ({ text_index: index,
          embedding: Array.from({ length: 1024 }, (__, column) => column === index % 1024 ? 2 : 0) })).reverse() } })
      } else {
        throw new Error(`Unexpected synthetic endpoint: ${request.method} ${request.url}`)
      }
    } catch (error) {
      failures.push(String(error)); response.writeHead(500, { 'Content-Type': 'application/json' }); response.end('{"error":"synthetic fixture failure"}')
    }
  })
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`
  try {
    const renderer = await launch()
    await expect(renderer.locator('.library-welcome')).toBeVisible()
    expect((await renderer.evaluate(() => window.shiliao!.libraries.snapshot())).mode).toBe('none')
    expect((await renderer.evaluate(() => window.shiliao!.modelServices!.list())).services).toEqual([])
    await renderer.getByRole('button', { name: '设置', exact: true }).click()
    await expect(renderer.getByRole('heading', { name: '设置', exact: true })).toBeVisible()
    await expect(renderer.locator('.service-editor-column,.service-note')).toHaveCount(0)
    await expect(renderer.getByRole('button', { name: '导入配置', exact: true })).toHaveCount(0)
    await expect(renderer.getByRole('dialog')).toHaveCount(0)
    await expect(renderer.getByLabel('模型名称', { exact: true })).toHaveCount(0)
    await expect(renderer.getByLabel('模型服务管理', { exact: true })).toContainText('所有资料库共用')
    const addService = renderer.getByRole('button', { name: '新增模型', exact: true })
    const refreshServices = renderer.getByRole('button', { name: '刷新', exact: true })
    await expect(addService).toHaveText('新增模型'); await expect(addService.locator('svg')).toHaveCount(1)
    await expect(refreshServices).toHaveText(''); await expect(refreshServices.locator('svg')).toHaveCount(1)
    await addService.click()
    const ocrDialog = renderer.getByRole('dialog', { name: '新增模型', exact: true })
    await expect(ocrDialog).toBeVisible()
    await expectModelFieldOrder(ocrDialog)
    for (const label of ['服务模型', '服务模型名称', '服务实际模型', '模型预设', '接口协议'])
      await expect(ocrDialog.getByLabel(label, { exact: true })).toHaveCount(0)
    await expect(ocrDialog.getByLabel('模型名称', { exact: true })).toHaveCount(1)
    await expect(ocrDialog.getByLabel('移除已保存的 API Key', { exact: true })).toHaveCount(0)
    await expect(ocrDialog.getByLabel('服务提供商', { exact: true })).toHaveJSProperty('tagName','INPUT')
    await expect(ocrDialog.getByLabel('服务提供商', { exact: true })).toHaveJSProperty('readOnly',true)
    await expect(ocrDialog.getByLabel('服务状态', { exact: true })).toHaveCount(0)
    await expect(ocrDialog.getByLabel('服务最大输入tokens', { exact: true })).toHaveCount(0)
    await expect(ocrDialog.getByRole('combobox', { name: '模型平台', exact: true })).toHaveText('OpenAI 兼容')
    await expect(ocrDialog.getByLabel('模型名称', { exact: true })).toHaveValue('')
    await expect(ocrDialog.getByLabel('服务提供商', { exact: true })).toHaveValue('')
    await expect(ocrDialog.getByLabel('服务Base URL', { exact: true })).toHaveValue('')
    await expect(ocrDialog.getByRole('button', { name: '选择模型候选', exact: true })).toBeVisible()
    await expect(ocrDialog.getByRole('button', { name: '选择模型候选', exact: true })).toBeDisabled()
    expect(await modelCandidates(ocrDialog)).toEqual([])
    await selectModelChoice(ocrDialog, '模型平台', 'paddleocr-api')
    await expect(ocrDialog.getByLabel('模型名称', { exact: true })).toHaveValue('PaddleOCR-VL-1.6')
    await expect(ocrDialog.getByLabel('服务提供商', { exact: true })).toHaveValue('百度 AI Studio')
    await expect(ocrDialog.getByLabel('服务Base URL', { exact: true })).toHaveValue('https://paddleocr.aistudio-app.com')
    expect(await modelCandidates(ocrDialog)).toEqual(['PaddleOCR-VL-1.6', 'PP-StructureV3', 'PaddleOCR-VL-1.8', 'PP-StructureV4'])
    await selectModelChoice(ocrDialog, '模型平台', 'compatible:硅基流动')
    await expect(ocrDialog.getByLabel('服务Base URL')).toHaveValue('https://api.siliconflow.cn/v1')
    expect(await modelCandidates(ocrDialog)).toEqual(['PaddlePaddle/PaddleOCR-VL-1.5', 'deepseek-ai/DeepSeek-OCR'])
    await selectModelChoice(ocrDialog, '模型平台', 'mineru-api')
    await expect(ocrDialog.getByLabel('模型名称', { exact: true })).toHaveValue('vlm')
    await expect(ocrDialog.getByLabel('服务提供商', { exact: true })).toHaveValue('MinerU')
    await expect(ocrDialog.getByLabel('服务Base URL', { exact: true })).toHaveValue('https://mineru.net/api/v4')
    await chooseModelCandidate(ocrDialog, 'pipeline')
    await selectModelChoice(ocrDialog, '模型平台', 'openai-compatible')
    await expect(ocrDialog.getByLabel('模型名称', { exact: true })).toHaveValue('')
    await expect(ocrDialog.getByLabel('服务提供商', { exact: true })).toHaveValue('')
    await expect(ocrDialog.getByLabel('服务Base URL', { exact: true })).toHaveValue('')
    // A new compatible service has an empty read-only display provider, while
    // its private compatibility identifier is still recorded as custom.
    await ocrDialog.getByLabel('模型名称', { exact: true }).fill('manual-compatible-model-id')
    await ocrDialog.getByLabel('服务Base URL', { exact: true }).fill(base + '/v1')
    await ocrDialog.getByRole('button', { name: '保存修改', exact: true }).click()
    await expect(renderer.getByRole('dialog')).toHaveCount(0)
    const compatible = (await renderer.evaluate(() => window.shiliao!.modelServices!.list())).services[0]!
    expect(compatible).toMatchObject({ model: 'manual-compatible-model-id', provider: 'custom', protocol: 'openai-compatible' })
    await renderer.getByRole('button', { name: '编辑 manual-compatible-model-id', exact: true }).click()
    const compatibleDialog = renderer.getByRole('dialog', { name: '编辑模型', exact: true })
    await expect(compatibleDialog.getByLabel('模型名称', { exact: true })).toHaveValue('manual-compatible-model-id')
    await expect(compatibleDialog.getByLabel('服务Base URL', { exact: true })).toHaveValue(base + '/v1')
    await compatibleDialog.getByRole('button', { name: '保存修改', exact: true }).click()
    expect((await renderer.evaluate(() => window.shiliao!.modelServices!.list())).services[0]!.provider).toBe('custom')
    await renderer.getByRole('button', { name: '删除 manual-compatible-model-id', exact: true }).click()
    await renderer.getByRole('alertdialog').getByRole('button', { name: '确认删除', exact: true }).click()
    await expect(renderer.locator('.service-catalogue tbody tr')).toHaveCount(0)
    await addService.click()
    await expectModelFieldOrder(ocrDialog)
    await selectModelChoice(ocrDialog, '模型平台', 'paddleocr-api')
    await ocrDialog.getByLabel('服务Base URL', { exact: true }).fill(base)
    await ocrDialog.getByLabel('模型名称', { exact: true }).fill('hand-written-paddle-model-id')
    await expect(ocrDialog.getByLabel('模型名称', { exact: true })).toHaveValue('hand-written-paddle-model-id')
    await expect(ocrDialog.getByLabel('服务Base URL', { exact: true })).toHaveValue(base)
    await chooseModelCandidate(ocrDialog, 'PP-StructureV3')
    await expect(ocrDialog.getByLabel('服务Base URL', { exact: true })).toHaveValue(base)
    await ocrDialog.getByLabel('服务API Key', { exact: true }).fill(ocrKey)
    await ocrDialog.getByRole('button', { name: '保存修改', exact: true }).click()
    await expect(renderer.getByRole('dialog')).toHaveCount(0)
    await expect(renderer.getByRole('status')).toContainText('模型服务已保存')
    await expect(renderer.locator('.service-catalogue tbody tr')).toHaveCount(1)
    await expect(renderer.locator('.service-catalogue tbody')).toContainText('PP-StructureV3')
    await expect(addService).toBeFocused()
    const originalOcr = (await renderer.evaluate(() => window.shiliao!.modelServices!.list())).services[0]!
    expect(originalOcr.name).toBe('PP-StructureV3'); expect(originalOcr.model).toBe('PP-StructureV3')
    const editSavedOcr = renderer.getByRole('button', { name: '编辑 PP-StructureV3', exact: true })
    await editSavedOcr.click()
    const preservedKeyDialog = renderer.getByRole('dialog', { name: '编辑模型', exact: true })
    await expectModelFieldOrder(preservedKeyDialog)
    await expect(preservedKeyDialog.getByLabel('服务Base URL', { exact: true })).toHaveValue(base)
    await expect(preservedKeyDialog.getByLabel('服务提供商', { exact: true })).toHaveValue('百度 AI Studio')
    await expect(preservedKeyDialog.getByLabel('服务API Key', { exact: true })).toHaveValue('')
    await preservedKeyDialog.getByRole('button', { name: '高级连接信息', exact: true }).click()
    await expect(preservedKeyDialog.getByLabel('移除已保存的 API Key', { exact: true })).toBeVisible()
    await expect(preservedKeyDialog.getByLabel('移除已保存的 API Key', { exact: true })).not.toBeChecked()
    await expect(preservedKeyDialog).toContainText('留空保留原密钥')
    // An unchanged model saved with an empty key input keeps the existing DPAPI credential.
    await preservedKeyDialog.getByRole('button', { name: '保存修改', exact: true }).click()
    await expect(renderer.getByRole('dialog')).toHaveCount(0)
    await expect(editSavedOcr).toBeFocused()
    const retainedOcr = (await renderer.evaluate(() => window.shiliao!.modelServices!.list())).services.find(service => service.id === originalOcr.id)!
    expect(retainedOcr.credential_present).toBe(true); expect(retainedOcr.revision).toBe(originalOcr.revision)
    await addService.click()
    const newEmbeddingDialog = renderer.getByRole('dialog', { name: '新增模型', exact: true })
    await expect(newEmbeddingDialog).toBeVisible()
    await expect(newEmbeddingDialog.getByLabel('服务API Key', { exact: true })).toHaveValue('')
    await expect(newEmbeddingDialog.getByLabel('移除已保存的 API Key', { exact: true })).toHaveCount(0)
    await expectModelFieldOrder(newEmbeddingDialog)
    await selectModelChoice(newEmbeddingDialog, '模型类型', 'embedding')
    await expect(newEmbeddingDialog.getByRole('combobox', { name: '模型平台', exact: true })).toHaveText('OpenAI 兼容')
    await expect(newEmbeddingDialog.getByLabel('模型名称', { exact: true })).toHaveValue('')
    await expect(newEmbeddingDialog.getByLabel('服务提供商', { exact: true })).toHaveValue('')
    await expect(newEmbeddingDialog.getByLabel('服务Base URL', { exact: true })).toHaveValue('')
    await selectModelChoice(newEmbeddingDialog, '模型平台', 'dashscope')
    await expect(newEmbeddingDialog.getByLabel('模型名称', { exact: true })).toHaveValue('qwen3.7-text-embedding')
    await expect(newEmbeddingDialog.getByLabel('服务提供商', { exact: true })).toHaveValue('阿里云百炼')
    await expect(newEmbeddingDialog.getByLabel('服务提供商', { exact: true })).toHaveJSProperty('readOnly', true)
    await expect(newEmbeddingDialog.getByLabel('服务Base URL', { exact: true })).toHaveValue('https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/api/v1')
    expect(await modelCandidates(newEmbeddingDialog)).toEqual(['qwen3.7-text-embedding', 'qwen3.7-text-embedding-flash', 'text-embedding-v4'])
    await newEmbeddingDialog.getByRole('button', { name: '保存修改', exact: true }).click()
    await expect(newEmbeddingDialog.getByRole('alert')).toContainText(/Workspace|工作空间/)
    expect((await renderer.evaluate(() => window.shiliao!.modelServices!.list())).services).toHaveLength(1)
    await newEmbeddingDialog.getByLabel('服务Workspace ID', { exact: true }).fill('workspace-synthetic')
    await expect(newEmbeddingDialog.getByLabel('服务Base URL', { exact: true })).toHaveValue('https://workspace-synthetic.cn-beijing.maas.aliyuncs.com/api/v1')
    await newEmbeddingDialog.getByLabel('服务Region', { exact: true }).fill('ap-southeast-1')
    await expect(newEmbeddingDialog.getByLabel('服务Base URL', { exact: true })).toHaveValue('https://workspace-synthetic.ap-southeast-1.maas.aliyuncs.com/api/v1')
    expect(await modelCandidates(newEmbeddingDialog)).toEqual(['qwen3.7-text-embedding', 'text-embedding-v4'])
    await newEmbeddingDialog.getByLabel('服务Base URL', { exact: true }).fill(base + '/api/v1')
    await newEmbeddingDialog.getByLabel('服务Workspace ID', { exact: true }).fill('workspace-overridden')
    await newEmbeddingDialog.getByLabel('服务Region', { exact: true }).fill('cn-beijing')
    await expect(newEmbeddingDialog.getByLabel('服务Base URL', { exact: true })).toHaveValue(base + '/api/v1')
    await chooseModelCandidate(newEmbeddingDialog, 'text-embedding-v4')
    await expect(newEmbeddingDialog.getByLabel('服务Base URL', { exact: true })).toHaveValue(base + '/api/v1')
    await newEmbeddingDialog.getByLabel('服务API Key', { exact: true }).fill(embeddingKey)
    await newEmbeddingDialog.getByRole('button', { name: '保存并测试', exact: true }).click()
    await expect.poll(async () => {
      const task = await renderer.evaluate(() => window.shiliao!.tasks.snapshot())
      return task.kind === 'model-test' && ['done', 'failed', 'cancelled'].includes(task.state) ? task.state : 'active'
    }, { timeout: 20_000 }).toBe('done')
    const testedDialog = renderer.getByRole('dialog', { name: '编辑模型', exact: true })
    await expect(testedDialog).toBeVisible()
    await expect(testedDialog.getByLabel('服务Base URL', { exact: true })).toHaveValue(base + '/api/v1')
    await expect(testedDialog.getByLabel('服务API Key', { exact: true })).toHaveValue('')
    await testedDialog.getByRole('button', { name: '高级连接信息', exact: true }).click()
    await expect(testedDialog.getByLabel('移除已保存的 API Key', { exact: true })).toBeVisible()
    await expect(testedDialog.locator('.service-test-state')).toContainText('实际维度：1024')
    const dialogScreenshot = path.join(boundary, 'model-services-dialog.png')
    await renderer.screenshot({ path: dialogScreenshot, fullPage: true })
    await testInfo.attach('模型编辑弹窗与合成连接测试结果', { path: dialogScreenshot, contentType: 'image/png' })
    await testedDialog.getByRole('button', { name: '关闭模型配置', exact: true }).click()
    await expect(renderer.getByRole('dialog')).toHaveCount(0)
    await expect(addService).toBeFocused()
    await renderer.getByRole('button', { name: '编辑 text-embedding-v4', exact: true }).click()
    const reopenedEmbedding = renderer.getByRole('dialog', { name: '编辑模型', exact: true })
    await expect(reopenedEmbedding.getByLabel('模型名称', { exact: true })).toHaveValue('text-embedding-v4')
    await expect(reopenedEmbedding.getByLabel('服务Workspace ID', { exact: true })).toHaveValue('workspace-overridden')
    await expect(reopenedEmbedding.getByLabel('服务Base URL', { exact: true })).toHaveValue(base + '/api/v1')
    await reopenedEmbedding.getByRole('button', { name: '关闭模型配置', exact: true }).click()
    const catalogue = await renderer.evaluate(() => window.shiliao!.modelServices!.list())
    expect(catalogue.errors).toEqual([]); expect(catalogue.services).toHaveLength(2)
    const ocr = catalogue.services.find(service => service.type === 'ocr')!
    const embedding = catalogue.services.find(service => service.type === 'embedding')!
    expect(ocr).toMatchObject({provider:'百度 AI Studio',protocol:'paddleocr-api'})
    expect(embedding).toMatchObject({provider:'阿里云百炼',protocol:'dashscope'})
    expect(embedding.name).toBe('text-embedding-v4'); expect(embedding.model).toBe('text-embedding-v4')
    expect(ocr.credential_present).toBe(true); expect(embedding.credential_present).toBe(true)
    expect(ocr).not.toHaveProperty('key_ref'); expect(embedding).not.toHaveProperty('key_env')
    expect(embedding.test).toMatchObject({ success: true, actual_dim: 1024 })
    expect((await renderer.evaluate(() => window.shiliao!.libraries.snapshot())).mode).toBe('none')
    const protectedVault = await readFile(path.join(runtime, 'credentials', 'protected.v1.json'), 'utf8')
    expect(Object.keys(JSON.parse(protectedVault))).toHaveLength(2)
    expect(protectedVault).not.toContain(ocrKey); expect(protectedVault).not.toContain(embeddingKey)
    for (const service of catalogue.services) {
      const file = await readFile(service.source_path!, 'utf8')
      expect(file).toContain('schema_version = 3')
      expect(file).not.toContain(ocrKey); expect(file).not.toContain(embeddingKey)
    }
    const settingsScreenshot = path.join(boundary, 'model-services-settings.png')
    await expect(renderer.locator('.service-catalogue tbody tr')).toHaveCount(2)
    await expect(renderer.locator('.service-catalogue thead th')).toHaveText(['模型', '模型类型', '服务商', '状态', '操作'])
    await expect(renderer.locator('.service-catalogue tbody tr').first().locator('td')).toHaveCount(5)
    await renderer.locator('.main-area').evaluate(element => { element.scrollTop = 0 })
    await renderer.screenshot({ path: settingsScreenshot, fullPage: true })
    await testInfo.attach('精简模型列表与真实凭据保存', { path: settingsScreenshot, contentType: 'image/png' })

    const library = await createLibrary(renderer, '独立模型业务合成库')
    await selectImportValue(renderer,'解析模型',ocr.id)
    await selectImportValue(renderer,'处理范围','custom')
    await renderer.getByLabel('原文件页码', { exact: true }).fill('2-3')
    await setImportToggle(renderer,'是否向量化',true)
    await selectImportValue(renderer,'向量模型',embedding.id)
    await expectImportValue(renderer,'文本切块','auto')
    await expect(renderer.getByLabel('业务向量维度', { exact: true })).toBeVisible()
    await expectImportValue(renderer,'业务向量维度','1024')
    await expect(renderer.getByLabel('本次输入预算（tokens）', { exact: true })).toHaveCount(0)
    await expect(renderer.getByRole('button', { name: '本地 PDF 切块', exact: true })).toHaveCount(0)
    expect(await renderer.evaluate(() => 'split' in window.shiliao!.imports)).toBe(false)
    await expect(renderer.getByLabel('文本切块预览', { exact: true })).toContainText('800')
    await expect(renderer.getByLabel('文本切块预览', { exact: true })).toContainText('100')
    await expect(renderer.getByLabel('文本切块大小', { exact: true })).toHaveCount(0)
    await expect(renderer.getByLabel('文本重叠大小', { exact: true })).toHaveCount(0)
    const source = path.join(boundary, '三页合成原件.pdf')
    runPython("import pymupdf,sys;d=pymupdf.open();[d.new_page(width=300,height=180).insert_text((20,40),'Synthetic physical '+str(n)) for n in range(1,4)];d.save(sys.argv[1]);d.close()", source)
    const original = await readFile(source)
    await expect(renderer.locator('.document-import-table')).toHaveCount(0)
    await expect(renderer.getByRole('textbox', { name: /^入库题名 / })).toHaveCount(0)
    await expect(renderer.getByRole('button', { name: '导入文件', exact: true })).toBeEnabled()
    await renderer.getByRole('button', { name: '去设置管理模型服务', exact: true }).click()
    await expect(renderer.getByRole('heading', { name: '设置', exact: true })).toBeVisible()
    await expect(renderer.getByRole('dialog')).toHaveCount(0)
    const editParser = renderer.getByRole('button', { name: '编辑 ' + ocr.model, exact: true })
    await editParser.click()
    const editDialog = renderer.getByRole('dialog', { name: '编辑模型', exact: true })
    await expect(editDialog.getByLabel('模型名称', { exact: true })).toHaveValue(ocr.model)
    await expect(editDialog.getByLabel('服务Base URL', { exact: true })).toHaveValue(base)
    await expect(editDialog.getByLabel('服务API Key', { exact: true })).toHaveValue('')
    await editDialog.getByLabel('模型名称', { exact: true }).fill('cancelled-model-id')
    await editDialog.getByRole('button', { name: '高级连接信息', exact: true }).click()
    await editDialog.getByLabel('移除已保存的 API Key', { exact: true }).check()
    await expect(editDialog.getByLabel('服务API Key', { exact: true })).toBeDisabled()
    await editDialog.getByRole('button', { name: '保存修改', exact: true }).focus()
    await renderer.keyboard.press('Tab')
    await expect(editDialog.getByRole('button', { name: '关闭模型配置', exact: true })).toBeFocused()
    await renderer.keyboard.press('Shift+Tab')
    await expect(editDialog.getByRole('button', { name: '保存修改', exact: true })).toBeFocused()
    await editDialog.getByRole('button', { name: '取消', exact: true }).click()
    const discardChanges = renderer.getByRole('alertdialog', { name: '放弃未保存的修改？' })
    await expect(discardChanges).toContainText('密钥')
    await discardChanges.getByRole('button', { name: '放弃修改', exact: true }).click()
    await expect(discardChanges).toHaveCount(0)
    await expect(renderer.getByRole('dialog')).toHaveCount(0)
    await expect(editParser).toBeFocused()
    const unchanged = (await renderer.evaluate(() => window.shiliao!.modelServices!.list())).services.find(service => service.id === ocr.id)!
    expect(unchanged.model).toBe(ocr.model); expect(unchanged.revision).toBe(ocr.revision)
    expect(unchanged.credential_present).toBe(true)
    await editParser.click()
    await expect(editDialog.getByLabel('模型名称', { exact: true })).toHaveValue(ocr.model)
    await expect(editDialog.getByLabel('服务API Key', { exact: true })).toHaveValue('')
    await editDialog.getByRole('button', { name: '高级连接信息', exact: true }).click()
    await expect(editDialog.getByLabel('移除已保存的 API Key', { exact: true })).not.toBeChecked()
    await editDialog.getByLabel('服务API Key', { exact: true }).fill('discarded-synthetic-key')
    await renderer.keyboard.press('Escape')
    await expect(discardChanges).toContainText('密钥')
    await discardChanges.getByRole('button', { name: '放弃修改', exact: true }).click()
    await expect(discardChanges).toHaveCount(0)
    await expect(renderer.getByRole('dialog')).toHaveCount(0)
    await expect(editParser).toBeFocused()
    await editParser.click()
    await expect(editDialog.getByLabel('服务API Key', { exact: true })).toHaveValue('')
    await editDialog.getByRole('button', { name: '关闭模型配置', exact: true }).click()
    await expect(renderer.getByRole('dialog')).toHaveCount(0)
    await expect(editParser).toBeFocused()
    await renderer.getByRole('button', { name: '文献管理', exact: true }).click()
    await expect(renderer.getByRole('button', { name: '导入文件', exact: true })).toBeEnabled()
    await expect(renderer.getByRole('button', { name: '导入目录', exact: true })).toBeEnabled()
    await expect(renderer.locator('.document-import-table')).toHaveCount(0)
    await expectImportValue(renderer,'解析模型',ocr.id)
    await expect(renderer.getByLabel('原文件页码', { exact: true })).toHaveValue('2-3')
    await expect(renderer.getByLabel('是否向量化', { exact: true })).toBeChecked()
    await expectImportValue(renderer,'向量模型',embedding.id)
    await expectImportValue(renderer,'文本切块','auto')
    await expect(renderer.getByLabel('文本切块预览', { exact: true })).toContainText('800')
    await expect(renderer.getByLabel('文本切块预览', { exact: true })).toContainText('100')
    // Changing import settings and navigating to model services does not send any source.
    expect(uploads).toHaveLength(0)
    const beforeAcceptance = await renderer.evaluate(async () => window.shiliao!.imports.defaults!((await window.shiliao!.libraries.snapshot()).generation))
    expect(beforeAcceptance.config.parser.model_id).toBeNull()
    await expect(renderer.getByLabel('授权本次云端处理', { exact: true })).toHaveCount(0)
    await expect(renderer.getByLabel('导入摘要', { exact: true })).toHaveCount(0)
    const panelBounds = await renderer.getByLabel('入库业务设置', { exact:true }).evaluate(element => {
      const sidebar = element.closest('.document-import-settings')!.getBoundingClientRect()
      const panel = element.getBoundingClientRect()
      return { width:panel.width, sidebarWidth:sidebar.width, left:panel.left-sidebar.left }
    })
    expect(panelBounds.width).toBeGreaterThanOrEqual(300)
    expect(Math.abs(panelBounds.width-panelBounds.sidebarWidth)).toBeLessThanOrEqual(2)
    expect(Math.abs(panelBounds.left)).toBeLessThanOrEqual(2)
    const vectorScreenshot=path.join(boundary,'model-vector-business.png')
    await renderer.locator('.ingestion-embedding').screenshot({path:vectorScreenshot})
    await testInfo.attach('主表单维度、自动切块与模型自动上限',{path:vectorScreenshot,contentType:'image/png'})
    const importScreenshot = path.join(boundary, 'model-services-import.png')
    await renderer.locator('.main-area').evaluate(element=>{element.scrollTop=0})
    await renderer.screenshot({ path: importScreenshot, fullPage: true })
    await testInfo.attach('返回导入页时保留业务设置', { path: importScreenshot, contentType: 'image/png' })
    await importSource(renderer, source)
    const activeDocument=documentTask(renderer,'三页合成原件')
    await expect(activeDocument.getByLabel('文献任务阶段', { exact: true })).toHaveText('等待 OCR 解析', { timeout: 20_000 })
    await expect(activeDocument).not.toContainText('解析分片已完成')
    await expect(activeDocument.getByRole('progressbar')).toBeVisible()
    await expect(activeDocument.getByRole('progressbar')).not.toHaveAttribute('aria-valuenow')
    await expect(activeDocument.getByRole('progressbar')).toHaveAttribute('aria-valuetext','等待 OCR 解析，进度未确定')
    const ocrStageScreenshot = path.join(boundary, 'ingestion-stage-ocr.png')
    await renderer.locator('.document-task-list').screenshot({ path: ocrStageScreenshot })
    await testInfo.attach('真实异步解析等待阶段', { path: ocrStageScreenshot, contentType: 'image/png' })
    releaseParser()
    await expect(activeDocument.getByLabel('文献任务阶段', { exact: true })).toHaveText('向量化', { timeout: 20_000 })
    await expect(activeDocument.getByRole('button',{name:'查看原件与阶段明细',exact:true})).toHaveCount(0)
    await expect(activeDocument.getByRole('progressbar')).toBeVisible()
    const activeTask=(await renderer.evaluate(()=>window.shiliao!.tasks.list!())).rows.find(row=>row.title==='三页合成原件')!
    const activeDetail=await renderer.evaluate(id=>window.shiliao!.tasks.snapshot(id!),activeTask.task_id)
    expect(activeDetail.files!.some(file=>file.unit==='chunk'&&file.completed===0&&file.total===1)).toBe(true)
    const vectorStageScreenshot = path.join(boundary, 'ingestion-stage-vector.png')
    await renderer.locator('.document-task-list').screenshot({ path: vectorStageScreenshot })
    await testInfo.attach('实际向量请求阶段', { path: vectorStageScreenshot, contentType: 'image/png' })
    releaseVectors()
    await doneImport(renderer)

    const checked = JSON.parse(runPython(`
import json, sqlite3, sys, struct, math
from pathlib import Path
c=sqlite3.connect(Path(sys.argv[1]).as_uri()+'?mode=ro',uri=True);c.row_factory=sqlite3.Row
pages=[dict(p) for p in c.execute('SELECT id,page_no,ocr_status,ocr_text FROM pages ORDER BY page_no')]
chunks=[]
for row in c.execute('SELECT c.id,c.text,c.state,v.dim,v.vec,v.space_id FROM text_chunks c JOIN chunk_vectors v ON v.chunk_id=c.id ORDER BY c.ordinal'):
    vector=struct.unpack('<'+'f'*row['dim'],row['vec'])
    spans=[dict(s) for s in c.execute('SELECT p.page_no,s.page_start,s.page_end,s.chunk_start,s.chunk_end FROM chunk_spans s JOIN pages p ON p.id=s.page_id WHERE s.chunk_id=? ORDER BY s.ordinal',(row['id'],))]
    chunks.append({'text':row['text'],'state':row['state'],'dim':row['dim'],'bytes':len(row['vec']),'norm':math.sqrt(sum(v*v for v in vector)),'finite':all(math.isfinite(v) for v in vector),'space_id':row['space_id'],'spans':spans})
row=c.execute('SELECT * FROM library_ingestion_defaults WHERE singleton=1').fetchone()
defaults={'config':json.loads(row['config_json']),'space':row['index_space_id'],'index_config':json.loads(row['index_config_json']),'job_id':row['accepted_job_id']}
requests=[{'state':r['state'],'remote_id':r['remote_id'],'pages':json.loads(r['source_pages_json'])} for r in c.execute('SELECT * FROM parse_requests')]
structures=[{'page_no':r['page_no'],'result':json.loads(r['result_json'])} for r in c.execute('SELECT p.page_no,r.result_json FROM page_parse_results r JOIN pages p ON p.id=r.page_id ORDER BY p.page_no')]
print(json.dumps({'pages':pages,'chunks':chunks,'defaults':defaults,'requests':requests,'structures':structures,'old_vectors':c.execute('SELECT COUNT(*) FROM page_vectors').fetchone()[0]},ensure_ascii=False));c.close()
`, path.join(library, 'library.sqlite3')))
    expect(checked.pages).toHaveLength(3)
    expect(checked.pages[0]).toMatchObject({ page_no: 1, ocr_status: 'pending' })
    expect(checked.pages[0].ocr_text || '').toBe('')
    expect(checked.pages[1]).toMatchObject({ page_no: 2, ocr_status: 'done', ocr_text: pageText[2] })
    expect(checked.pages[2]).toMatchObject({ page_no: 3, ocr_status: 'done', ocr_text: pageText[3] })
    expect(checked.chunks).toHaveLength(1)
    const chunk = checked.chunks[0]
    expect(chunk).toMatchObject({ state: 'active', dim: 1024, bytes: 4096, finite: true })
    expect(chunk.norm).toBeCloseTo(1, 6)
    expect(chunk.text).toBe(pageText[2] + '\n\n' + pageText[3])
    expect(chunk.spans.map((span: any) => span.page_no)).toEqual([2, 3])
    expect(chunk.spans).toEqual([
      { page_no: 2, page_start: 0, page_end: pageText[2]!.length, chunk_start: 0, chunk_end: pageText[2]!.length },
      { page_no: 3, page_start: 0, page_end: pageText[3]!.length, chunk_start: pageText[2]!.length + 2, chunk_end: chunk.text.length },
    ])
    expect(checked.old_vectors).toBe(0)
    expect(checked.requests).toHaveLength(1)
    expect(checked.requests[0]).toMatchObject({ state: 'done', remote_id: 'fixture-1', pages: [2, 3] })
    expect(checked.structures.map((result: any) => result.page_no)).toEqual([2, 3])
    for (const result of checked.structures) {
      expect(result.result.source.page_no).toBe(result.page_no)
      expect(result.result.blocks[0].bbox).toEqual([.05, 20 / 180, .95, 150 / 180])
    }
    expect(checked.defaults.config.parser).toMatchObject({ enabled: true, model_id: ocr.id, page_range: '2-3', request_chunking: { mode: 'auto', pages_per_chunk: null } })
    expect(checked.defaults.config.embedding).toMatchObject({ enabled: true, model_id: embedding.id, dimension: 1024, max_input_tokens:null, text_chunking: { mode: 'auto', size: 800, overlap: 100 } })
    expect(checked.defaults.space).toBe(chunk.space_id)
    expect(checked.defaults.index_config).toMatchObject({ model_id: embedding.id, dimension: 1024 })
    expect(checked.defaults.job_id).toBeGreaterThan(0)
    await testInfo.attach('数据库页来源、跨页块与最近配置', { body: JSON.stringify(checked, null, 2), contentType: 'application/json' })
    expect(await readFile(source)).toEqual(original)
    expect(uploads).toHaveLength(1)
    expect(uploads[0]).toMatchObject({ pages: [2, 3], model: 'PP-StructureV3', options: { useTableRecognition: true, useFormulaRecognition: true } })
    expect(uploads[0]!.polls).toBeGreaterThanOrEqual(2)
    expect(calls.filter(call => call.path.startsWith('/api/v2/ocr/jobs')).every(call => call.authorization === 'Bearer ' + ocrKey)).toBe(true)
    expect(calls.filter(call => call.path.startsWith('/result/')).every(call => !call.authorization)).toBe(true)
    const embeddings = calls.filter(call => call.path.endsWith('/text-embedding/text-embedding'))
    expect(embeddings).toHaveLength(2) // One connection probe and one genuine cross-page chunk.
    expect(embeddings.every(call => call.authorization === 'Bearer ' + embeddingKey)).toBe(true)
    expect(embeddings[1]!.body.input.texts).toEqual([chunk.text])
    expect(failures).toEqual([])

    // A second fresh library cannot inherit service selections from the first.
    // Plain TXT remains importable without configuring either model role.
    const callsBeforeText = calls.length
    const textLibrary = await createLibrary(renderer, '未选模型纯文本合成库')
    const sharedServices=(await renderer.evaluate(()=>window.shiliao!.modelServices!.list())).services
    expect(sharedServices.map(service=>service.id).sort()).toEqual([ocr.id,embedding.id].sort())
    expect(sharedServices.every(service=>service.credential_present)).toBe(true)
    const textSource = path.join(boundary, '直接文本.txt'), text = '全新的资料库可以直接加入本机文本，无需选择云端模型。'
    await writeFile(textSource, text, 'utf8')
    await expectImportValue(renderer,'解析模型','')
    await expect(renderer.getByLabel('是否向量化', { exact: true })).not.toBeChecked()
    await expect(renderer.getByLabel('授权本次云端处理', { exact: true })).toHaveCount(0)
    await importSource(renderer, textSource)
    await doneImport(renderer)
    const plain = JSON.parse(runPython("import sqlite3,json,sys;c=sqlite3.connect(sys.argv[1]);print(json.dumps({'pages':c.execute('SELECT ocr_status,ocr_text FROM pages').fetchall(),'chunks':c.execute('SELECT COUNT(*) FROM chunk_vectors').fetchone()[0],'requests':c.execute('SELECT COUNT(*) FROM parse_requests').fetchone()[0]}));c.close()", path.join(textLibrary, 'library.sqlite3')))
    expect(plain).toEqual({ pages: [['done', text]], chunks: 0, requests: 0 })
    expect(calls).toHaveLength(callsBeforeText)
    expect(await readFile(textSource, 'utf8')).toBe(text)

    // Completed blank pages do not masquerade as missing vectors.
    await setImportToggle(renderer,'是否向量化',true)
    await selectImportValue(renderer,'向量模型',embedding.id)
    const blankSource = path.join(boundary, '正文与空白覆盖.txt')
    await writeFile(blankSource, '第一段合成正文\f   \f第二段合成正文', 'utf8')
    await importSource(renderer, blankSource)
    await doneImport(renderer)
    await renderer.getByRole('button', { name: '全目', exact: true }).click()
    const blankRow = renderer.locator('tbody tr').filter({ hasText: '正文与空白覆盖' })
    await expect(blankRow.locator('.vector-coverage')).toContainText('已完成')
    await expect(blankRow.locator('.vector-coverage')).toContainText('2 / 2 正文页')
    await expect(blankRow.locator('.vector-coverage')).toHaveAttribute('title', /1.*空白/)
    await renderer.screenshot({ path: path.join(boundary, 'ingestion-blank-coverage.png'), fullPage: true })

    // Supplement the original local-only TXT using the selected index. The
    // preview and replay must not consume extra calls, including after OCR.
    const beforeSupplement = calls.length
    await renderer.getByRole('tab', { name: '向量检索', exact: true }).click()
    await renderer.getByRole('button', { name: '补向量化（1 部）' }).click()
    const supplement = renderer.getByRole('dialog', { name: '补向量化', exact: true })
    await expect(supplement.getByLabel('向量模型', { exact: true })).toContainText('text-embedding-v4')
    await supplement.getByLabel('向量化原件页码范围').fill('1')
    await supplement.getByRole('button', { name: '试算向量用量' }).click()
    await expect(supplement.getByText(/待生成 1 块/)).toBeInViewport({ ratio: 1 })
    expect(calls).toHaveLength(beforeSupplement)
    await renderer.screenshot({ path: testInfo.outputPath('supplement-estimate.png') })
    await supplement.getByRole('button', { name: '创建 1 个文献任务' }).click()
    await expect(supplement).toBeHidden()
    await expect.poll(() => renderer.evaluate(async () => {
      const batch = (await window.shiliao!.tasks.list!()).rows.filter(task => task.kind === 'embed')
      return batch.at(-1)?.state
    })).toBe('done')
    expect(calls).toHaveLength(beforeSupplement + 1)
    expect(calls.at(-1)!.body.input.texts).toEqual([text])
    const repeated = await renderer.evaluate(async () => {
      const api = window.shiliao!
      const generation = (await api.libraries.snapshot()).generation
      const saved = await api.imports.defaults!(generation)
      return api.catalogue.previewEmbedding!(generation, [1, 2], { ingestion: saved.config })
    })
    expect(repeated).toMatchObject({ pending_chunks: 0, reused_chunks: 3, skipped_empty: 1 })
    expect(calls).toHaveLength(beforeSupplement + 1)
    await renderer.getByRole('button', { name: '全目', exact: true }).click()
    await expect(renderer.getByRole('tab', { name: '向量检索' })).toHaveAttribute('aria-selected', 'true')
    await renderer.getByRole('tab', { name: '普通检索', exact: true }).click()
    await expect(renderer.locator('tbody tr').filter({ hasText: '直接文本' }).locator('.vector-coverage')).toContainText('已完成')
    await stop()
    const restarted=await launch()
    const persisted=(await restarted.evaluate(()=>window.shiliao!.modelServices!.list())).services
    expect(persisted.map(service=>service.id).sort()).toEqual([ocr.id,embedding.id].sort())
    expect(persisted.every(service=>service.credential_present)).toBe(true)
  } finally {
    releaseParser(); releaseVectors()
    server.closeAllConnections()
    await new Promise<void>(resolve => server.close(() => resolve()))
  }
})
