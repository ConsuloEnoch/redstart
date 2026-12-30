import { desktopExecutable, desktopAppArgs, selectModelChoice } from './desktop-import-helpers'
import { chromium, expect, test, type Browser, type Page } from '@playwright/test'
import { spawn, spawnSync, type ChildProcess } from 'node:child_process'
import { createServer, type ServerResponse } from 'node:http'
import { mkdir, readFile, readdir } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const root = path.resolve(fileURLToPath(new URL('../../', import.meta.url)))
const boundary = path.join(root, '.tmp', `model-test-status-${Date.now()}-${process.pid}`)
const runtime = path.join(boundary, 'runtime')
const executable = desktopExecutable('out-model-services-global')
let browser: Browser | undefined, child: ChildProcess | undefined, page: Page | undefined
const testPrompts: string[] = []

async function launch() {
  await mkdir(boundary, { recursive: true })
  child = spawn(executable, desktopAppArgs(), { cwd: path.join(root, 'web'), windowsHide: true, env: { ...process.env,
    SK_ELECTRON_DEMO: '0', SK_ELECTRON_USER_DATA: path.join(boundary, 'settings'), SK_RUNTIME_DIR: runtime,
    SK_ELECTRON_TEST: '1', SK_ELECTRON_TEST_ROOT: boundary, SK_ELECTRON_TEST_PORT: '9349',
    NO_PROXY: '127.0.0.1,localhost', no_proxy: '127.0.0.1,localhost',
  } })
  for (let attempt = 0; attempt < 240; attempt++) {
    try { browser = await chromium.connectOverCDP('http://127.0.0.1:9349'); break }
    catch { await new Promise(resolve => setTimeout(resolve, 100)) }
  }
  if (!browser) throw new Error('Model test desktop failed to start')
  for (let attempt = 0; attempt < 120; attempt++) {
    page = browser.contexts()[0]?.pages().find(tab => tab.url().startsWith('app://renderer/index.html'))
    if (page) break
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  if (!page) throw new Error('Electron renderer did not open')
  await expect(page.getByText('Electron 已连接')).toBeVisible()
  page.on('dialog', dialog => { testPrompts.push(dialog.message()); return dialog.accept() })
  await page.getByRole('button', { name: '设置', exact: true }).click()
  return page
}

async function stop() {
  await page?.evaluate(() => window.shiliao!.host.quitForTest!()).catch(() => {})
  await browser?.close().catch(() => {})
  browser = undefined; page = undefined
  await new Promise(resolve => setTimeout(resolve, 500))
  child?.kill(); child = undefined
}

function json(response: ServerResponse, value: unknown) {
  response.writeHead(200, { 'Content-Type': 'application/json' }); response.end(JSON.stringify(value))
}

test.afterEach(async ({}, info) => {
  if (page && info.status !== info.expectedStatus)
    await info.attach('失败时模型测试', { body: await page.screenshot({ fullPage: true }), contentType: 'image/png' }).catch(() => {})
  await stop()
})

test('direct model tests, key traffic light, native endpoint repair and MinerU temporary library cleanup', async ({}, info) => {
  test.setTimeout(120_000)
  await mkdir(boundary, { recursive: true })
  await info.attach('隔离合成测试目录', { body: boundary, contentType: 'text/plain' })
  const archive = path.join(boundary, 'synthetic-result.zip')
  const fixture = spawnSync(path.join(root, '.venv', 'Scripts', 'python.exe'), ['-X', 'utf8', '-c',
    "import json,zipfile,sys;v={'pdf_info':[{'page_idx':0,'page_size':[500,220],'para_blocks':[{'type':'text','bbox':[0,0,500,220],'lines':[{'spans':[{'content':'Synthetic MinerU OCR test'}]}]}]}]};z=zipfile.ZipFile(sys.argv[1],'w');z.writestr('document_middle.json',json.dumps(v));z.close()", archive],
    { cwd: root, windowsHide: true, encoding: 'utf8' })
  if (fixture.status !== 0) throw new Error(fixture.stderr || String(fixture.error))
  const zip = await readFile(archive)
  let releaseProbe: () => void = () => {}, waitingProbe = false, gateNext = true, base = ''
  const probeGate = new Promise<void>(resolve => { releaseProbe = resolve })
  const calls: Array<{ path: string; method: string; auth?: string }> = []
  const failures: string[] = []
  let uploaded = false
  let resumeCreates = 0, resumeBatch = '', resumeReady = false
  const server = createServer(async (request, response) => {
    try {
      const buffers: Buffer[] = []
      for await (const part of request) buffers.push(Buffer.from(part))
      const body = Buffer.concat(buffers)
      calls.push({ path: request.url!, method: request.method!, auth: request.headers.authorization })
      if (request.method === 'POST' && request.url === '/api/v1/services/embeddings/text-embedding/text-embedding') {
        if (gateNext) { gateNext = false; waitingProbe = true; await probeGate }
        const payload = JSON.parse(body.toString())
        expect(payload.model).toBe('text-embedding-v4')
        expect(payload.parameters).toMatchObject({ dimension: 1024, text_type: 'document', output_type: 'dense' })
        json(response, { output: { embeddings: payload.input.texts.map((_: unknown, index: number) => ({ text_index: index,
          embedding: Array.from({ length: 1024 }, (__, column) => column === index ? 1 : 0) })) } })
      } else if (request.url === '/invalid/api/v1/services/embeddings/text-embedding/text-embedding') {
        response.writeHead(401, { 'Content-Type': 'application/json' }); response.end('{"error":"synthetic authentication failure"}')
      } else if (request.method === 'POST' && request.url === '/api/v4/file-urls/batch') {
        const payload = JSON.parse(body.toString())
        expect(payload.model_version).toBe('vlm')
        json(response, { code: 0, data: { batch_id: 'synthetic-batch', file_urls: [base + '/signed-upload'] } })
      } else if (request.method === 'PUT' && request.url === '/signed-upload') {
        expect(request.headers.authorization).toBeUndefined()
        expect(body.subarray(0, 5).toString()).toBe('%PDF-'); uploaded = true
        response.writeHead(200); response.end()
      } else if (request.method === 'GET' && request.url === '/api/v4/extract-results/batch/synthetic-batch') {
        json(response, { code: 0, data: { extract_result: [{ state: uploaded ? 'done' : 'waiting-file',
          full_zip_url: base + '/synthetic-result.zip' }] } })
      } else if (request.url === '/synthetic-result.zip') {
        expect(request.headers.authorization).toBeUndefined()
        response.writeHead(200, { 'Content-Type': 'application/zip' }); response.end(zip)
      } else if (request.method === 'POST' && request.url === '/api/v2/ocr/jobs') {
        json(response, { code: 0, data: { jobId: 'synthetic-paddle-failed' } })
      } else if (request.method === 'GET' && request.url === '/api/v2/ocr/jobs/synthetic-paddle-failed') {
        json(response, { code: 11003, msg: 'job解析失败', traceId: 'synthetic-paddle-trace',
          data: { state: 'failed', errorMsg: 'Unsupported file format' } })
      } else if (request.method === 'POST' && request.url === '/resume/api/v2/ocr/jobs') {
        resumeCreates++
        resumeBatch=/name="batchId"\r\n\r\n([^\r\n]+)/.exec(body.toString('latin1'))?.[1]||''
        expect(resumeBatch).not.toBe('')
        request.socket.destroy()
      } else if (request.method === 'GET' && request.url === '/resume/api/v2/ocr/jobs/batch/'+resumeBatch) {
        json(response,{code:0,data:{extractResult:resumeReady?[{jobId:'recovered-synthetic',state:'done'}]:[]}})
      } else if (request.method === 'GET' && request.url === '/resume/api/v2/ocr/jobs/recovered-synthetic') {
        json(response,{code:0,data:{state:'done',resultUrl:{jsonUrl:base+'/resume-result'}}})
      } else if (request.url === '/resume-result') {
        expect(request.headers.authorization).toBeUndefined()
        response.writeHead(200,{'Content-Type':'application/x-ndjson'})
        response.end(JSON.stringify({result:{layoutParsingResults:[{markdown:{text:'Recovered synthetic OCR'}}]}})+'\n')
      } else throw new Error('Unexpected local endpoint: ' + request.url)
    } catch (error) {
      failures.push(String(error)); response.writeHead(500); response.end('synthetic server failure')
    }
  })
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  base = `http://127.0.0.1:${(server.address() as { port: number }).port}`
  try {
    const renderer = await launch()
    const add = renderer.getByRole('button', { name: '新增模型', exact: true })
    await add.click()
    const dialog = renderer.getByRole('dialog')
    const light = dialog.locator('.api-key-status')
    await expect(light).toHaveAttribute('data-state', 'untested')
    await expect(light).toHaveClass(/status-yellow/)
    const keyBounds = await dialog.getByLabel('服务API Key', { exact: true }).boundingBox()
    const lightBounds = await light.boundingBox()
    expect(lightBounds!.x).toBeGreaterThan(keyBounds!.x + keyBounds!.width - 1)
    await selectModelChoice(dialog, '模型类型', 'embedding')
    await selectModelChoice(dialog, '模型平台', 'dashscope')
    await dialog.getByLabel('模型名称', { exact: true }).fill('text-embedding-v4')
    const wrongEndpoint = 'https://synthetic-workspace.cn-beijing.maas.aliyuncs.com/compatible-mode/v1'
    await dialog.getByLabel('服务Base URL', { exact: true }).fill(wrongEndpoint)
    await expect(dialog.getByRole('button', { name: '改为百炼原生地址', exact: true })).toBeVisible()
    expect(calls).toHaveLength(0)
    await dialog.getByRole('button', { name: '改为百炼原生地址', exact: true }).click()
    await expect(dialog.getByLabel('服务Base URL', { exact: true })).toHaveValue('https://synthetic-workspace.cn-beijing.maas.aliyuncs.com/api/v1')
    await dialog.getByLabel('服务Base URL', { exact: true }).fill(base + '/api/v1')
    await dialog.getByLabel('服务API Key', { exact: true }).fill('synthetic-status-key')
    await dialog.getByRole('button', { name: '保存并测试', exact: true }).click()
    await expect.poll(() => waitingProbe).toBe(true)
    await expect(light).toHaveAttribute('data-state', 'testing')
    await expect(light).toHaveClass(/status-yellow/)
    await renderer.screenshot({ path: path.join(boundary, 'model-test-status-yellow.png'), fullPage: true })
    releaseProbe()
    await expect(light).toHaveAttribute('data-state', 'valid', { timeout: 20_000 })
    await expect(light).toHaveClass(/status-green/)
    await renderer.screenshot({ path: path.join(boundary, 'model-test-status-green.png'), fullPage: true })
    expect(testPrompts).toEqual([])
    await dialog.getByLabel('服务API Key', { exact: true }).fill('discarded-synthetic-key')
    await expect(light).toHaveAttribute('data-state', 'dirty')
    await expect(light).toHaveClass(/status-yellow/)
    await dialog.getByRole('button', { name: '取消', exact: true }).click()
    const discard = renderer.getByRole('alertdialog', { name: '放弃未保存的修改？' })
    await discard.getByRole('button', { name: '放弃修改', exact: true }).click()
    await expect(discard).toHaveCount(0)
    await renderer.getByRole('button', { name: '编辑 text-embedding-v4', exact: true }).click()
    await expect(light).toHaveAttribute('data-state', 'valid')
    await dialog.getByLabel('服务Base URL', { exact: true }).fill(base + '/invalid/api/v1')
    await expect(light).toHaveAttribute('data-state', 'dirty')
    await dialog.getByRole('button', { name: '保存并测试', exact: true }).click()
    await expect(light).toHaveAttribute('data-state', 'invalid', { timeout: 20_000 })
    await expect(light).toHaveClass(/status-red/)
    await expect(dialog.locator('.service-test-state')).toContainText('401')
    expect((await dialog.locator('.service-test-state').innerText()).match(/401/g)).toHaveLength(1)
    await renderer.screenshot({ path: path.join(boundary, 'model-test-status-red.png'), fullPage: true })
    await dialog.getByLabel('服务Base URL', { exact: true }).fill(base + '/api/v1')
    await dialog.getByRole('button', { name: '保存并测试', exact: true }).click()
    await expect(light).toHaveAttribute('data-state', 'valid', { timeout: 20_000 })
    await dialog.getByRole('button', { name: '关闭模型配置', exact: true }).click()
    // A row test uses the same direct test and status contract.
    await renderer.getByRole('button', { name: '测试 text-embedding-v4', exact: true }).click()
    await expect(light).toHaveAttribute('data-state', 'valid', { timeout: 20_000 })
    await dialog.getByRole('button', { name: '关闭模型配置', exact: true }).click()
    await add.click()
    await selectModelChoice(dialog, '模型平台', 'mineru-api')
    await dialog.getByLabel('服务Base URL', { exact: true }).fill(base + '/api/v4')
    await dialog.getByLabel('服务API Key', { exact: true }).fill('synthetic-mineru-token')
    await dialog.getByRole('button', { name: '保存并测试', exact: true }).click()
    await expect(light).toHaveAttribute('data-state', 'valid', { timeout: 20_000 })
    const mineruResult = (await renderer.evaluate(() => window.shiliao!.tasks.snapshot())).result
    expect(mineruResult).toMatchObject({ success: true, parser: { pages: 1, chars: 'Synthetic MinerU OCR test'.length } })
    expect(uploaded).toBe(true)
    expect((await readdir(path.join(runtime, 'tmp'))).filter(name => name.startsWith('service-test-'))).toEqual([])
    await dialog.getByRole('button', { name: '关闭模型配置', exact: true }).click()
    expect(failures).toEqual([])
    expect(testPrompts).toEqual([])
    expect(calls.filter(call => call.path.startsWith('/api/v4/')).every(call => call.auth === 'Bearer synthetic-mineru-token')).toBe(true)
    await add.click()
    await selectModelChoice(dialog, '模型平台', 'paddleocr-api')
    await dialog.getByLabel('服务Base URL', { exact: true }).fill(base)
    await dialog.getByLabel('服务API Key', { exact: true }).fill('synthetic-paddle-token')
    await dialog.getByRole('button', { name: '保存并测试', exact: true }).click()
    await expect(light).toHaveAttribute('data-state', 'invalid', { timeout: 20_000 })
    await expect(dialog.locator('.service-test-error')).toContainText('11003')
    await expect(dialog.locator('.service-test-error')).toContainText('synthetic-paddle-trace')
    await renderer.screenshot({ path: path.join(boundary, 'paddle-terminal-diagnostic.png'), fullPage: true })
    await dialog.getByRole('button', { name: '关闭模型配置', exact: true }).click()
    expect(testPrompts).toEqual([])
    await add.click()
    await selectModelChoice(dialog, '模型平台', 'paddleocr-api')
    await dialog.getByLabel('服务Base URL', { exact: true }).fill(base+'/resume')
    await dialog.getByLabel('服务API Key', { exact: true }).fill('synthetic-paddle-resume-token')
    await dialog.getByRole('button', { name: '保存并测试', exact: true }).click()
    await expect(light).toHaveAttribute('data-state','inconclusive',{timeout:20_000})
    await expect(light).toHaveClass(/status-yellow/)
    await expect(dialog.locator('.service-test-state')).toContainText('测试未完成，待恢复')
    await renderer.screenshot({path:path.join(boundary,'model-test-recovery-yellow.png'),fullPage:true})
    resumeReady=true
    await dialog.getByRole('button',{name:'保存并恢复测试',exact:true}).click()
    await expect(light).toHaveAttribute('data-state','valid',{timeout:20_000})
    expect(resumeCreates).toBe(1)
    await renderer.screenshot({path:path.join(boundary,'model-test-recovery-green.png'),fullPage:true})
    await dialog.getByRole('button',{name:'关闭模型配置',exact:true}).click()
    expect(failures).toEqual([]);expect(testPrompts).toEqual([])
    await stop()
    const restarted = await launch()
    for (const model of ['vlm', 'text-embedding-v4']) {
      await restarted.getByRole('button', { name: '编辑 ' + model, exact: true }).click()
      await expect(restarted.locator('.api-key-status')).toHaveAttribute('data-state', 'valid')
      await restarted.getByRole('button', { name: '关闭模型配置', exact: true }).click()
    }
  } finally {
    releaseProbe(); server.closeAllConnections()
    await new Promise<void>(resolve => server.close(() => resolve()))
  }
})
