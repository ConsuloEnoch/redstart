import { desktopExecutable, desktopAppArgs, selectModelChoice } from './desktop-import-helpers'
import { chromium, expect, test, type Browser, type Page } from '@playwright/test'
import { spawn, type ChildProcess } from 'node:child_process'
import { createServer } from 'node:http'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const root = path.resolve(fileURLToPath(new URL('../../', import.meta.url)))
const boundary = path.join(root, '.tmp', `llm-services-${Date.now()}-${process.pid}`)
const runtime = path.join(boundary, 'runtime'), userData = path.join(boundary, 'settings')
const executable = desktopExecutable()
let browser: Browser | undefined, child: ChildProcess | undefined, page: Page | undefined
async function launch() {
  await mkdir(boundary, { recursive: true })
  const probe = createServer()
  await new Promise<void>(resolve => probe.listen(0, '127.0.0.1', resolve))
  const port = (probe.address() as {port:number}).port
  await new Promise<void>((resolve, reject) => probe.close(err => err ? reject(err) : resolve()))
  child = spawn(executable, desktopAppArgs(), { cwd: path.join(root, 'web'), windowsHide: true, env: { ...process.env,
    SK_ELECTRON_DEMO: '0', SK_ELECTRON_USER_DATA: userData, SK_RUNTIME_DIR: runtime,
    SK_PYTHON: '', SK_STARTUP_LIBRARY: '', SK_ELECTRON_TEST: '1', SK_ELECTRON_TEST_ROOT: boundary,
    SK_ELECTRON_TEST_PORT: String(port), NO_PROXY: '127.0.0.1,localhost', no_proxy: '127.0.0.1,localhost' } })
  child.stdout?.resume()
  child.stderr?.resume()
  for (let n = 0; n < 240; n++) {
    if (child.exitCode !== null) throw new Error('LLM desktop exited before connecting: ' + child.exitCode)
    try { browser = await chromium.connectOverCDP('http://127.0.0.1:' + port); break }
    catch { await new Promise(resolve => setTimeout(resolve, 100)) }
  }
  if (!browser) throw new Error('LLM desktop did not start')
  for (let n = 0; n < 120; n++) { page = browser.contexts()[0]?.pages().find(candidate => candidate.url().startsWith('app://renderer/index.html')); if (page) break; await new Promise(resolve => setTimeout(resolve, 100)) }
  if (!page) throw new Error('LLM renderer missing')
  await expect(page.getByText('Electron 已连接')).toBeVisible()
  const source = await readFile(path.join(root, 'src', 'version.py'), 'utf8')
  const expectedVersion = /^__version__\s*=\s*["']([^"']+)["']/m.exec(source)?.[1]
  expect(expectedVersion).toBeTruthy()
  expect((await page.evaluate(() => window.shiliao!.host.bootstrap())).version).toBe(expectedVersion)
  await page.getByRole('button', { name: '设置', exact: true }).click()
  return page
}
async function stop() {
  const running = child
  await page?.evaluate(() => window.shiliao!.host.quitForTest!()).catch(() => {})
  try {
    if (running) {
      const code = running.exitCode ?? await Promise.race([
        new Promise<number|null>(resolve => running.once('exit', resolve)),
        new Promise<undefined>(resolve => setTimeout(() => resolve(undefined), 3000)),
      ])
      if (code === undefined) {
        running.kill()
        throw new Error('LLM desktop did not release its profile on normal quit')
      }
      expect(code).toBe(0)
    }
  } finally {
    await browser?.close().catch(() => {})
    browser = undefined; page = undefined; child = undefined
  }
}
test.afterEach(async ({}, info) => {
  if (page && info.status !== info.expectedStatus) await info.attach('LLM失败画面', { body: await page.screenshot({ fullPage: true }), contentType: 'image/png' }).catch(() => {})
  await stop()
})

test('LLM catalogue and one-shot synthetic tests work without a library and preserve typed ingestion choices', async ({}, info) => {
  test.setTimeout(150_000)
  await mkdir(boundary, { recursive: true })
  type Mode = 'ok' | 'auth' | 'drop' | 'truncated' | 'bad-json' | 'hold'
  let mode: Mode = 'ok', expectedKey = 'synthetic-llm-key', held = false, release = () => {}
  const calls: Array<{ model: string; auth?: string; fields: string[] }> = [], failures: string[] = []
  const privateReply = 'SYNTHETIC-REPLY-DO-NOT-PERSIST'
  const server = createServer(async (request, response) => {
    try {
      const buffers: Buffer[] = []; for await (const part of request) buffers.push(Buffer.from(part))
      expect(request.method).toBe('POST'); expect(request.url).toBe('/v1/chat/completions')
      const payload = JSON.parse(Buffer.concat(buffers).toString())
      expect(Object.keys(payload).sort()).toEqual(['messages', 'model', 'stream'])
      expect(payload.stream).toBe(false)
      expect(payload.messages).toEqual([{ role: 'user', content: '完全合成的模型连接测试，不含个人资料。请仅回复 OK。' }])
      calls.push({ model: payload.model, auth: request.headers.authorization, fields: Object.keys(payload) })
      if (mode === 'hold') { held = true; await new Promise<void>(resolve => { release = resolve }); held = false }
      if (mode === 'drop') { request.socket.destroy(); return }
      if (mode === 'auth' || request.headers.authorization !== 'Bearer ' + expectedKey) {
        response.writeHead(401, { 'Content-Type': 'application/json' }); response.end(JSON.stringify({ error: { message: expectedKey + ' ' + privateReply } })); return
      }
      response.writeHead(200, { 'Content-Type': 'application/json' })
      if (mode === 'bad-json') { response.end(privateReply); return }
      response.end(JSON.stringify({ choices: [{ finish_reason: mode === 'truncated' ? 'length' : 'stop', message: { role: 'assistant', content: privateReply } }] }))
    } catch (error) { failures.push(String(error)); response.writeHead(500); response.end('synthetic fixture failure') }
  })
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  const base = `http://127.0.0.1:${(server.address() as { port: number }).port}/v1`
  try {
    let renderer = await launch()
    expect((await renderer.evaluate(() => window.shiliao!.libraries.snapshot())).mode).toBe('none')
    await renderer.getByRole('button', { name: '新增模型', exact: true }).click()
    const dialog = () => renderer.getByRole('dialog')
    const light = () => dialog().locator('.api-key-status')
    await selectModelChoice(dialog(), '模型类型', 'llm')
    expect(await dialog().getByRole('combobox').evaluateAll(fields => fields.slice(0, 3).map(field => field.getAttribute('aria-label')))).toEqual(['模型类型', '模型平台', '模型名称'])
    await dialog().getByRole('combobox', { name: '模型平台' }).click()
    await expect(renderer.getByRole('option')).toHaveText(['OpenAI 兼容'])
    await renderer.keyboard.press('Escape')
    await expect(dialog().getByLabel('服务提供商', { exact: true })).toHaveValue('')
    await expect(dialog().getByLabel('服务Base URL', { exact: true })).toHaveValue('')
    await expect(dialog().getByRole('button', { name: '选择模型候选', exact: true })).toBeDisabled()
    await expect(dialog()).toContainText('仅提供连接配置与测试')
    await dialog().getByLabel('模型名称', { exact: true }).fill('synthetic-chat-a')
    await dialog().getByLabel('服务Base URL', { exact: true }).fill(base)
    await dialog().getByLabel('服务API Key', { exact: true }).fill(expectedKey)
    await dialog().getByRole('button', { name: '保存并测试', exact: true }).click()
    await expect(light()).toHaveAttribute('data-state', 'valid', { timeout: 15_000 })
    expect(calls).toHaveLength(1)
    await expect(renderer.locator('.service-catalogue tbody')).toContainText('大语言模型（LLM）')
    const first = (await renderer.evaluate(() => window.shiliao!.modelServices!.list())).services.find(service => service.model === 'synthetic-chat-a')!
    expect(first.type).toBe('llm'); expect(first.capabilities.max_input_tokens).toBeNull()
    expect(await readFile(first.source_path!, 'utf8')).not.toContain(expectedKey)
    expect(await readFile(first.source_path!, 'utf8')).not.toContain(privateReply)
    await renderer.screenshot({ path: path.join(boundary, 'llm-settings-green.png'), fullPage: true })

    await dialog().getByRole('button', { name: '保存并测试', exact: true }).click() // Empty key retains the protected credential.
    await expect.poll(() => calls.length).toBe(2); await expect(light()).toHaveAttribute('data-state', 'valid')
    expectedKey = 'synthetic-llm-replacement'
    await dialog().getByLabel('服务API Key', { exact: true }).fill(expectedKey)
    await expect(light()).toHaveAttribute('data-state', 'dirty')
    await dialog().getByRole('button', { name: '保存并测试', exact: true }).click()
    await expect.poll(() => calls.length).toBe(3); await expect(light()).toHaveAttribute('data-state', 'valid')
    await dialog().getByRole('button', { name: '高级连接信息', exact: true }).click()
    await dialog().getByLabel('移除已保存的 API Key', { exact: true }).check()
    await dialog().getByRole('button', { name: '保存并测试', exact: true }).click()
    await expect.poll(() => calls.length).toBe(4); await expect(light()).toHaveAttribute('data-state', 'invalid')
    expect(calls.at(-1)!.auth).toBeUndefined()
    await expect(dialog()).not.toContainText(privateReply)
    await expect(dialog()).not.toContainText(expectedKey)
    await renderer.screenshot({ path: path.join(boundary, 'llm-settings-red.png'), fullPage: true })
    await dialog().getByLabel('服务API Key', { exact: true }).fill(expectedKey)
    await dialog().getByRole('button', { name: '保存并测试', exact: true }).click()
    await expect.poll(() => calls.length).toBe(5); await expect(light()).toHaveAttribute('data-state', 'valid')

    mode = 'drop'
    await dialog().getByRole('button', { name: '保存并测试', exact: true }).click()
    await expect(light()).toHaveAttribute('data-state', 'inconclusive', { timeout: 15_000 })
    await renderer.waitForTimeout(400)
    expect(calls).toHaveLength(6)
    await expect(dialog()).not.toContainText('待恢复')
    await expect(dialog().getByRole('button', { name: '保存并恢复测试', exact: true })).toHaveCount(0)
    await expect(light()).toHaveAttribute('title', /新的合成请求/)
    await renderer.screenshot({ path: path.join(boundary, 'llm-settings-yellow.png'), fullPage: true })
    mode = 'ok'
    await dialog().getByRole('button', { name: '保存并测试', exact: true }).click()
    await expect.poll(() => calls.length).toBe(7); await expect(light()).toHaveAttribute('data-state', 'valid')
    mode = 'truncated'
    await dialog().getByRole('button', { name: '保存并测试', exact: true }).click()
    await expect.poll(() => calls.length).toBe(8); await expect(light()).toHaveAttribute('data-state', 'invalid')
    await expect(dialog().locator('.service-test-error')).toContainText('截断')
    mode = 'bad-json'
    await dialog().getByRole('button', { name: '保存并测试', exact: true }).click()
    await expect.poll(() => calls.length).toBe(9); await expect(light()).toHaveAttribute('data-state', 'invalid')
    await expect(dialog()).not.toContainText(privateReply)
    mode = 'hold'
    await dialog().getByRole('button', { name: '保存并测试', exact: true }).click()
    await expect.poll(() => held).toBe(true)
    const running = await renderer.evaluate(() => window.shiliao!.tasks.snapshot())
    await renderer.evaluate(id => window.shiliao!.tasks.cancel(id!), running.task_id)
    release()
    await expect(light()).toHaveAttribute('data-state', 'cancelled')
    expect(calls).toHaveLength(10)
    mode = 'hold'
    await dialog().getByRole('button', { name: '保存并测试', exact: true }).click()
    await expect.poll(() => held).toBe(true)
    await dialog().getByLabel('模型名称', { exact: true }).fill('unsaved-model-edit')
    release()
    await expect.poll(async () => (await renderer.evaluate(() => window.shiliao!.tasks.snapshot())).state).toBe('done')
    await expect(light()).toHaveAttribute('data-state', 'dirty')
    await expect(dialog().getByLabel('模型名称', { exact: true })).toHaveValue('unsaved-model-edit')
    await dialog().getByRole('button', { name: '取消', exact: true }).click()
    const discard = renderer.getByRole('alertdialog', { name: '放弃未保存的修改？' })
    await discard.getByRole('button', { name: '放弃修改', exact: true }).click()
    await expect(discard).toHaveCount(0)
    await renderer.getByRole('button', { name: '编辑 synthetic-chat-a', exact: true }).click()
    await expect(light()).toHaveAttribute('data-state', 'valid')
    await dialog().getByRole('button', { name: '关闭模型配置', exact: true }).click()

    await renderer.getByRole('button', { name: '新增模型', exact: true }).click()
    await selectModelChoice(dialog(), '模型类型', 'llm')
    await dialog().getByLabel('模型名称', { exact: true }).fill('synthetic-chat-b')
    await dialog().getByLabel('服务Base URL', { exact: true }).fill(base)
    await dialog().getByLabel('服务API Key', { exact: true }).fill('synthetic-second-key')
    await dialog().getByRole('button', { name: '保存修改', exact: true }).click()
    const both = (await renderer.evaluate(() => window.shiliao!.modelServices!.list())).services
    expect(both.filter(service => service.type === 'llm')).toHaveLength(2)
    const encrypted = await readFile(path.join(runtime, 'credentials/protected.v1.json'), 'utf8')
    for (const key of ['synthetic-llm-key', expectedKey, 'synthetic-second-key']) expect(encrypted).not.toContain(key)
    expect((await renderer.evaluate(() => window.shiliao!.libraries.snapshot())).mode).toBe('none')
    const { existsSync } = await import('node:fs')
    expect(existsSync(path.join(runtime, 'tmp/service-tests'))).toBe(false)
    await stop(); renderer = await launch()
    await renderer.getByRole('button', { name: '编辑 synthetic-chat-a', exact: true }).click()
    await expect(light()).toHaveAttribute('data-state', 'valid')
    await dialog().getByRole('button', { name: '关闭模型配置', exact: true }).click()
    for (const name of ['跨库合成甲', '跨库合成乙']) {
      await renderer.evaluate(async ({ parent, name }) => { const [grant] = await window.shiliao!.host.registerPathsForTest!([parent], 'parent'); return window.shiliao!.libraries.create(grant!.id, name) }, { parent: boundary, name })
      const list = (await renderer.evaluate(() => window.shiliao!.modelServices!.list())).services
      expect(list.filter(service => service.type === 'llm').map(service => service.id).sort()).toEqual(both.filter(service => service.type === 'llm').map(service => service.id).sort())
    }
    // Only explicit service archival asks for confirmation; connection tests are direct.
    await renderer.getByRole('button', { name: '删除 synthetic-chat-b', exact: true }).click()
    await renderer.getByRole('alertdialog').getByRole('button', { name: '确认删除', exact: true }).click()
    await expect.poll(async () => (await renderer.evaluate(() => window.shiliao!.modelServices!.list())).services.filter(service => service.type === 'llm').length).toBe(1)
    expect(calls).toHaveLength(11); expect(failures).toEqual([])
    const version = (await renderer.evaluate(() => window.shiliao!.host.bootstrap())).version
    await writeFile(path.join(boundary, 'llm-summary.json'), JSON.stringify({ version, textRequests: calls.length, automaticReplays: 0, crossLibraryCatalogue: true, encryptedCredentials: true, noOcrFixture: true, restartRestoresStatus: true }))
    await info.attach('LLM合成验收摘要', { path: path.join(boundary, 'llm-summary.json'), contentType: 'application/json' })
  } finally { release(); server.closeAllConnections(); await new Promise<void>(resolve => server.close(() => resolve())) }
})
