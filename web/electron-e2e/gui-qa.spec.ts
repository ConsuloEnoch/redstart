import { chromium, expect, test, type Browser, type Locator, type Page } from '@playwright/test'
import { spawn, spawnSync, type ChildProcess } from 'node:child_process'
import { access, mkdir, readFile, writeFile } from 'node:fs/promises'
import { createServer } from 'node:net'
import { createServer as createHttpServer } from 'node:http'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { desktopAppArgs, setImportToggle } from './desktop-import-helpers'

const root = path.resolve(fileURLToPath(new URL('../../', import.meta.url)))
const boundary = path.join(root, '.tmp', `gui-qa-desktop-${Date.now()}-${process.pid}`)
const executable = process.env.SK_ELECTRON_EXECUTABLE
const longLine = '铁路交通与地方教育合成史料用于验证长行阅读。'.repeat(140) + 'UnbrokenArchiveIdentifier'.repeat(40)
const firstBody = `第一页铁路交通。${longLine}\f第二页教育资料。\f第三页地方经济资料。\f第四页铁路命中。${longLine}`
let browser: Browser | undefined, child: ChildProcess | undefined, page: Page | undefined

async function freePort() {
  const server = createServer()
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  const port = (server.address() as { port: number }).port
  await new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve()))
  return port
}

async function launch(name: string) {
  if (!executable) throw new Error('Set SK_ELECTRON_EXECUTABLE to the newly built GUI; this suite never falls back to an older package.')
  await access(executable)
  const directory = path.join(boundary, name)
  await mkdir(directory, { recursive: true })
  const port = await freePort()
  const env: NodeJS.ProcessEnv = {
    ...process.env,
    SK_ELECTRON_DEMO: '0', SK_ELECTRON_USER_DATA: path.join(directory, 'settings'),
    SK_ZOTERO_BRIDGE_DIR: path.join(directory, 'synthetic-bridge'),
    SK_RUNTIME_DIR: path.join(directory, 'runtime'), SK_ELECTRON_TEST: '1',
    SK_ELECTRON_TEST_ROOT: directory, SK_ELECTRON_TEST_PORT: String(port),
    NO_PROXY: '127.0.0.1,localhost', no_proxy: '127.0.0.1,localhost',
  }
  delete env.ELECTRON_RUN_AS_NODE
  delete env.SK_STARTUP_LIBRARY
  delete env.SK_PYTHON // Verify the packaged sidecar, independently of the build shell's Python override.
  let startupError: Error | undefined
  child = spawn(executable, desktopAppArgs(), { cwd: path.join(root, 'web'), windowsHide: true, env })
  child.once('error', error => { startupError = error })
  for (let attempt = 0; attempt < 240; attempt++) {
    if (startupError) throw startupError
    if (child.exitCode !== null) throw new Error(`GUI exited before CDP became available: ${child.exitCode}`)
    try { browser = await chromium.connectOverCDP(`http://127.0.0.1:${port}`, { timeout: 1500 }); break } catch {}
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  if (!browser) throw new Error('New GUI did not expose its isolated test connection')
  for (let attempt = 0; attempt < 120; attempt++) {
    page = browser.contexts()[0]?.pages().find(candidate => candidate.url().startsWith('app://renderer/index.html'))
    if (page) break
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  if (!page) throw new Error('GUI renderer missing')
  await expect(page.getByText('Electron 已连接', { exact: true })).toBeVisible()
  await page.setViewportSize({ width: 1600, height: 1000 })
  return { renderer: page, directory }
}

async function stop() {
  const running = child
  if (page && !page.isClosed()) await page.evaluate(() => window.shiliao!.host.quitForTest!()).catch(() => {})
  await browser?.close().catch(() => {})
  browser = undefined; page = undefined
  if (running && running.exitCode === null) {
    await Promise.race([
      new Promise<void>(resolve => running.once('exit', () => resolve())),
      new Promise<void>(resolve => setTimeout(resolve, 3000)),
    ])
    if (running.exitCode === null) running.kill()
  }
  child = undefined
}

async function seed(name: string) {
  const { renderer, directory } = await launch(name)
  const libraryName = `QA合成库-${name}`
  await renderer.evaluate(value => window.shiliao!.host.registerPathsForTest!([value], 'parent'), directory)
  await renderer.getByRole('button', { name: '新建资料库', exact: true }).click()
  await renderer.getByLabel('资料库名称', { exact: true }).fill(libraryName)
  await renderer.getByRole('button', { name: '创建并打开', exact: true }).click()
  await expect(renderer.getByRole('heading', { name: '全目', exact: true })).toBeVisible()
  await renderer.getByRole('button', { name: '文献管理', exact: true }).click()
  await setImportToggle(renderer, '是否进行OCR', true) // TXT/Markdown use local text parsing, without an OCR service.
  await setImportToggle(renderer, '是否向量化', false)
  const sources = [path.join(directory, 'QA-正文.txt'), path.join(directory, 'QA-补充.md')]
  await writeFile(sources[0], firstBody, 'utf8')
  await writeFile(sources[1], '# 补充史料\n这是一篇独立的合成 Markdown 文献。', 'utf8')
  await renderer.evaluate(values => window.shiliao!.host.registerPathsForTest!(values, 'file'), sources)
  await renderer.getByRole('button', { name: '导入文件', exact: true }).click()
  await expect(renderer.getByText('已加入 2 篇', { exact: false })).toBeVisible({ timeout: 20_000 })
  await expect(renderer.getByRole('dialog')).toHaveCount(0)
  await expect(renderer.locator('.document-import-table')).toHaveCount(0)
  await expect.poll(async () => {
    const tasks = await renderer.evaluate(() => window.shiliao!.tasks.list!())
    return tasks.rows.filter(task => task.kind === 'ingest').map(task => task.state)
  }, { timeout: 30_000 }).toEqual(['done', 'done'])
  expect((await renderer.evaluate(() => window.shiliao!.host.diagnostics())).ocr_loaded).toBe(false)
  await renderer.getByRole('button', { name: '全目', exact: true }).click()
  const row = renderer.locator('tr[data-row-id]').filter({ hasText: 'QA-正文' })
  await expect(row).toBeVisible()
  const id = await row.getAttribute('data-row-id')
  if (!id) throw new Error('Imported catalogue row has no document ID')
  return { renderer, directory, libraryPath: path.join(directory, libraryName), sources, id }
}

async function openReader(renderer: Page, id: string) {
  await renderer.locator(`tr[data-row-id="${id}"] .title-cell > strong`).dblclick()
  const reader = renderer.locator('.reader-session:visible')
  await expect(reader.locator('.reader-text-context .cm-content')).toContainText('第一页铁路交通')
  return reader
}

async function dockWidth(renderer: Page, width: number) {
  const dock = renderer.locator('.panel-dock'), splitter = renderer.locator('.app-panel-splitter')
  const current = await dock.boundingBox(), grip = await splitter.boundingBox()
  if (!current || !grip) throw new Error('Reader splitter is unavailable')
  const x = grip.x + grip.width / 2, y = grip.y + Math.min(100, grip.height / 2)
  await renderer.mouse.move(x, y); await renderer.mouse.down()
  await renderer.mouse.move(x + current.width - width, y, { steps: 8 }); await renderer.mouse.up()
  await expect.poll(async () => Math.round((await dock.boundingBox())!.width)).toBe(width)
}

async function metadata(renderer: Page, id: string) {
  await renderer.locator(`tr[data-row-id="${id}"] .title-cell > strong`).click({ button: 'right' })
  await renderer.getByRole('menuitem', { name: '修改元数据', exact: true }).click()
  const dialog = renderer.getByRole('dialog', { name: '修改元数据', exact: true })
  await expect(dialog.getByLabel('元数据题名', { exact: true })).toBeEnabled()
  return dialog
}

async function closeMetadata(renderer: Page, dialog: Locator, route: 'button' | 'outside' | 'escape') {
  if (route === 'button') await dialog.getByRole('button', { name: '关闭弹窗', exact: true }).click()
  else if (route === 'outside') await renderer.locator('[data-slot="dialog-overlay"]').click({ position: { x: 8, y: 8 } })
  else await dialog.getByLabel('元数据题名', { exact: true }).press('Escape')
}

test.beforeEach(() => test.setTimeout(120_000))
test.afterEach(async ({}, info) => {
  if (page && info.status !== info.expectedStatus) await info.attach('GUI QA failure', { body: await page.screenshot({ fullPage: true }), contentType: 'image/png' }).catch(() => {})
  await stop()
})

for (const legacy of [13, 15, 17, 18]) test('library compatibility: open current, refuse a future file, explicitly back up and upgrade schema ' + legacy, async ({}, info) => {
  const { renderer, directory } = await launch('library-compatibility-' + legacy)
  const python = process.env.SK_TEST_PYTHON || path.join(root, '.venv', 'Scripts', 'python.exe')
  function fixture(code: string) {
    const run = spawnSync(python, ['-B', '-c', code, directory], {
      cwd: root, windowsHide: true, encoding: 'utf8',
      env: { ...process.env, PYTHONUTF8: '1', SK_RUNTIME_DIR: path.join(directory, 'fixture-runtime') },
    })
    expect(run.status, run.stderr).toBe(0)
  }
  fixture(`
import sys, shutil
from contextlib import closing
from pathlib import Path
from src.db import LIB_DB_NAME, MIGRATIONS_DIR, connect, run_migrations
from src import repo
for version in [${legacy}, 19, 20]:
    folder = Path(sys.argv[1]) / str(version)
    scripts = folder / 'scripts'
    scripts.mkdir(parents=True)
    for script in MIGRATIONS_DIR.glob('*.sql'):
        if int(script.name[:3]) <= version: shutil.copyfile(script, scripts / script.name)
    with closing(connect(folder / LIB_DB_NAME)) as db, db:
        run_migrations(db, scripts)
        repo.create_document(db, '合成书目' + str(version))
        if version == 20: db.execute("INSERT INTO schema_migrations(version) VALUES(20)")
`)
  const select = async (version: number) => {
    await renderer.evaluate(target => window.shiliao!.host.registerPathsForTest!([target], 'library'), path.join(directory, String(version)))
    await renderer.getByRole('button', { name: '打开已有库', exact: true }).click()
    if (version !== 19) await renderer.getByRole('button', { name: '确认切换', exact: true }).click()
  }
  const snapshot = () => renderer.evaluate(() => window.shiliao!.libraries.snapshot())
  await select(19)
  await expect.poll(snapshot).toMatchObject({ mode: 'ready', schema_version: 19 })
  const original = await snapshot()
  await renderer.getByRole('button', { name: '库管理', exact: true }).click()
  await renderer.setViewportSize({ width: 1024, height: 768 })
  await select(20)
  const prompt = renderer.getByRole('alertdialog')
  await expect(prompt).toContainText('结构版本为 20，当前程序最高支持 19')
  await expect(prompt).not.toContainText('invoking remote method')
  await expect(prompt).not.toContainText('libraries:open')
  expect(await snapshot()).toEqual(original)
  await renderer.screenshot({ path: info.outputPath('future-library.png') })
  await prompt.getByRole('button', { name: '取消', exact: true }).click()
  await select(legacy)
  await expect.poll(snapshot).toMatchObject({ mode: 'needs_upgrade', schema_version: legacy, pending_migrations: Array.from({ length: 19 - legacy }, (_, i) => legacy + i + 1) })
  await expect(renderer.getByText('需要升级到库结构版本 19')).toBeVisible()
  const prior = await snapshot()
  await renderer.getByRole('button', { name: '确认备份并升级', exact: true }).click()
  await expect.poll(snapshot, { timeout: 20_000 }).toMatchObject({ mode: 'ready', schema_version: 19, libraryUuid: prior.libraryUuid })
  await renderer.getByRole('button', { name: '全目', exact: true }).click()
  await expect(renderer.getByRole('row').filter({ hasText: '合成书目' + legacy })).toBeVisible()
  await renderer.getByRole('tab', { name: '向量检索' }).click()
  await expect(renderer.getByTestId('vector-search-workspace')).toBeVisible()
  fixture(`
import sys
from pathlib import Path
from src.backup import verify_backup
backup, = (Path(sys.argv[1])/'${legacy}'/'backups'/'release').glob('*.zip')
assert verify_backup(backup)['schema_version'] == ${legacy}
`)
})

test('GUI QA: long text wraps at 420px and 620px, with reversible original-line viewing', async ({}, info) => {
  const { renderer, id, sources } = await seed('reading')
  const reader = await openReader(renderer, id), body = reader.locator('.reader-text-context .cm-scroller')
  const toggle = reader.getByRole('button', { name: '保留原行', exact: true })
  for (const width of [420, 620]) {
    await dockWidth(renderer, width)
    await expect(toggle).toHaveAttribute('aria-pressed', 'false')
    await expect.poll(() => body.evaluate(element => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1)
    await expect(reader.locator('.reader-text-context .cm-content')).toContainText('UnbrokenArchiveIdentifier')
    await info.attach(`reader-${width}-wrapped`, { body: await reader.screenshot(), contentType: 'image/png' })
    await toggle.click()
    await expect(toggle).toHaveAttribute('aria-pressed', 'true')
    await expect.poll(() => body.evaluate(element => element.scrollWidth - element.clientWidth)).toBeGreaterThan(100)
    await toggle.click()
    await expect.poll(() => body.evaluate(element => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1)
    await expect.poll(() => body.evaluate(element => element.scrollLeft)).toBe(0)
  }
  expect(await readFile(sources[0], 'utf8')).toBe(firstBody)
})

test('GUI QA: metadata close choices preserve drafts and saved titles stay consistent after restart', async ({}, info) => {
  const { renderer, id, libraryPath } = await seed('metadata')
  const reader = await openReader(renderer, id)
  await dockWidth(renderer, 620)
  const scan = reader.getByLabel('扫描页序号', { exact: true })
  await scan.fill('4')
  await scan.press('Enter')
  await scan.blur()
  await expect(reader.locator('.reader-text-context .cm-content')).toContainText('第四页铁路命中')
  let dialog = await metadata(renderer, id)
  for (const route of ['button', 'outside', 'escape'] as const) {
    await dialog.getByLabel('元数据题名', { exact: true }).fill(`未保存题名-${route}`)
    await closeMetadata(renderer, dialog, route)
    const prompt = renderer.getByRole('alertdialog', { name: '保存元数据修改？', exact: true })
    await expect(prompt).toBeVisible()
    await expect(prompt.getByRole('button', { name: '保存并关闭', exact: true })).toBeEnabled()
    await expect(prompt.getByRole('button', { name: '放弃修改', exact: true })).toBeVisible()
    await prompt.getByRole('button', { name: '继续编辑', exact: true }).click()
    await expect(dialog.getByLabel('元数据题名', { exact: true })).toHaveValue(`未保存题名-${route}`)
  }
  await closeMetadata(renderer, dialog, 'button')
  await renderer.getByRole('alertdialog').getByRole('button', { name: '放弃修改', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  dialog = await metadata(renderer, id)
  await expect(dialog.getByLabel('元数据题名', { exact: true })).toHaveValue('QA-正文')
  const savedTitle = 'QA已保存铁路交通与地方教育长题名用于核对全目标签和阅读标题一致性'
  await dialog.getByLabel('元数据题名', { exact: true }).fill(savedTitle)
  await dialog.getByLabel('元数据责任者', { exact: true }).fill('合成作者')
  await closeMetadata(renderer, dialog, 'button')
  await renderer.getByRole('alertdialog').getByRole('button', { name: '保存并关闭', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  await expect(renderer.locator(`tr[data-row-id="${id}"] .title-cell > strong`)).toHaveText(savedTitle)
  await expect(renderer.locator('.reader-dock-title')).toHaveText(savedTitle)
  await expect(reader).toHaveAccessibleName(savedTitle + ' · 阅览')
  await expect(renderer.locator(`tr[data-row-id="${id}"]`)).toContainText('合成作者')
  await expect(scan).toHaveValue('4')
  await expect(reader.locator('.reader-text-context .cm-content')).toContainText('第四页铁路命中')
  await info.attach('metadata-saved-reader', { body: await renderer.screenshot({ fullPage: true }), contentType: 'image/png' })
  await stop()
  const restarted = (await launch('metadata')).renderer
  await expect(restarted.locator('.library-welcome')).toBeVisible()
  await restarted.evaluate(value => window.shiliao!.host.registerPathsForTest!([value], 'library'), libraryPath)
  await restarted.getByRole('button', { name: '打开已有库', exact: true }).click()
  await expect(restarted.locator(`tr[data-row-id="${id}"] .title-cell > strong`)).toHaveText(savedTitle)
  await expect(restarted.locator('.reader-dock-title')).toHaveText(savedTitle)
  await expect(restarted.locator('.reader-session:visible')).toHaveAccessibleName(savedTitle + ' · 阅览')
  dialog = await metadata(restarted, id)
  await expect(dialog.getByLabel('元数据题名', { exact: true })).toHaveValue(savedTitle)
  await expect(dialog.getByLabel('元数据责任者', { exact: true })).toHaveValue('合成作者')
  await closeMetadata(restarted, dialog, 'button')
  await expect(dialog).toHaveCount(0)
})

test('GUI QA: export placeholders explain CLI alternatives and native maintenance waits for a choice', async () => {
  const { renderer, id, sources } = await seed('placeholders')
  await renderer.locator(`tr[data-row-id="${id}"] [role="checkbox"]`).check()
  const before = (await renderer.evaluate(() => window.shiliao!.tasks.list!())).rows.map(task => task.task_id)
  for (const [entry, heading, command] of [
    ['导出正文（暂未接入）', '正文导出目标', 'sk export <库> --doc <文献ID>'],
    ['编辑标签（暂未接入）', '标签编辑目标', 'sk tag <库> add <文献ID> <标签>'],
  ] as const) {
    await renderer.getByRole('button', { name: entry, exact: true }).click()
    const preview = renderer.getByRole('dialog', { name: heading, exact: true })
    await expect(preview).toContainText('暂未接入')
    await expect(preview).toContainText(command)
    await expect(preview).toContainText('不会由此窗口执行')
    await expect(preview.getByRole('button', { name: /^执行/ })).toHaveCount(0)
    await preview.getByRole('button', { name: '关闭对话框', exact: true }).click()
  }
  await renderer.getByRole('button', { name: '引用', exact: true }).click()
  const cite = renderer.getByRole('dialog', { name: 'Zotero 书目关联与 Word 引文' })
  await cite.getByRole('button', { name: '查看 CLI 引用用法' }).click()
  await expect(cite).toContainText('sk cite <库> <文献ID> --style gb')
  await expect(cite).toContainText('暂未接入')
  await expect(cite).toContainText('不会由此窗口执行')
  await expect(cite.getByRole('button', { name: /^执行/ })).toHaveCount(0)
  await cite.getByRole('button', { name: '关闭', exact: true }).click()
  await renderer.getByRole('button', { name: '库管理', exact: true }).click()
  await expect(renderer.locator('.main-area')).not.toContainText(/Web\s*[45]/)
  await expect(renderer.getByRole('tab', { name: '体检与备份' })).toHaveAttribute('aria-selected', 'true')
  await expect(renderer.getByRole('button', { name: /查看 CLI (检查|备份与恢复)用法/ })).toHaveCount(0)
  for (const name of ['快速体检', '深度体检', '检查索引', '校验全文索引', '创建完整快照', '估算备份空间']) {
    await expect(renderer.getByRole('button', { name, exact: true })).toBeEnabled()
  }
  for (const name of ['补建大库索引', '重建全文索引']) {
    await expect(renderer.getByRole('button', { name, exact: true })).toBeDisabled()
  }
  expect((await renderer.evaluate(() => window.shiliao!.tasks.list!())).rows.map(task => task.task_id)).toEqual(before)
  expect(await readFile(sources[0], 'utf8')).toBe(firstBody)
  expect(await readFile(sources[1], 'utf8')).toBe('# 补充史料\n这是一篇独立的合成 Markdown 文献。')
})

test('import controls: direct admission across windows and a closable exception dialog for the rejected file', async ({}, info) => {
  const { renderer, directory } = await seed('import-controls')
  const titles = ['QA保留甲', 'QA格式错误乙' + '超长中文题名'.repeat(10), 'QA保留丙']
  const sourcePaths = titles.map((title, index) => path.join(directory, title + (index === 1 ? '.xyz' : '.txt')))
  const contents = titles.map(title => title + '，隔离导入测试。')
  for (const [index, source] of sourcePaths.entries()) await writeFile(source, contents[index], 'utf8')
  const previousTasks = (await renderer.evaluate(() => window.shiliao!.tasks.list!())).rows.filter(task => task.kind === 'ingest').map(task => ({ id: task.task_id, state: task.state }))
  await renderer.getByRole('button', { name: '文献管理', exact: true }).click()
  const importFiles = renderer.getByRole('button', { name: '导入文件', exact: true })
  const importDirectory = renderer.getByRole('button', { name: '导入目录', exact: true })
  for (const width of [800, 1093, 1366, 1920]) {
    await renderer.setViewportSize({ width, height: 1000 })
    for (const control of [importFiles, importDirectory]) {
      await expect(control).toBeEnabled()
      await expect(control).toBeInViewport()
      expect((await control.boundingBox())!.height).toBeLessThanOrEqual(80)
    }
    await expect(renderer.getByRole('textbox', { name: /^入库题名 / })).toHaveCount(0)
    await expect(renderer.getByRole('button', { name: '批填元数据', exact: true })).toHaveCount(0)
    await expect(renderer.getByLabel('导入摘要', { exact: true })).toHaveCount(0)
    expect(await renderer.locator('.main-area').evaluate(element => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1)
    await info.attach(`import-controls-${width}`, { body: await renderer.locator('.document-import-list').screenshot(), contentType: 'image/png' })
  }
  await renderer.evaluate(values => window.shiliao!.host.registerPathsForTest!(values, 'file'), sourcePaths)
  await importFiles.click()
  const issues = renderer.getByRole('dialog', { name: '部分文献未导入', exact: true })
  await expect(issues).toContainText(titles[1]!)
  await expect(issues).toContainText(/不支持.*格式/)
  await expect(issues).not.toContainText(titles[0]!)
  await expect(issues).not.toContainText(titles[2]!)
  for (const width of [800, 1093, 1366, 1920]) {
    await renderer.setViewportSize({ width, height: 1000 })
    await expect(issues.getByRole('button', { name: '返回导入', exact: true })).toBeInViewport()
    expect(await issues.evaluate(element => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1)
    await info.attach(`import-issues-${width}`, { body: await renderer.screenshot(), contentType: 'image/png' })
  }
  await renderer.keyboard.press('Escape')
  await expect(issues).toHaveCount(0)
  await expect(importFiles).toBeEnabled()
  await expect(importDirectory).toBeEnabled()
  await expect(renderer.locator('.document-import-row')).toHaveCount(0)
  const current = (await renderer.evaluate(() => window.shiliao!.tasks.list!())).rows.filter(task => task.kind === 'ingest')
  expect(current.slice(0, previousTasks.length).map(task => ({id:task.task_id,state:task.state}))).toEqual(previousTasks)
  expect(current.slice(previousTasks.length).map(task => task.title).sort()).toEqual([titles[0],titles[2]].sort())
  await expect.poll(async () => (await renderer.evaluate(() => window.shiliao!.tasks.list!())).rows.filter(task => task.kind === 'ingest').map(task => task.state), { timeout: 30_000 }).toEqual(['done', 'done', 'done', 'done'])
  await renderer.getByRole('button', { name: '全目', exact: true }).click()
  await expect(renderer.locator('tr[data-row-id]')).toHaveCount(4)
  await expect(renderer.locator('tr[data-row-id]').filter({ hasText: titles[1] })).toHaveCount(0)
  for (const [index, source] of sourcePaths.entries()) expect(await readFile(source, 'utf8')).toBe(contents[index])
})

test('Zotero batch: stop after the in-flight book, resume only the other one and reuse both links', async ({}, info) => {
  const { renderer, directory } = await seed('zotero-batch')
  const bridge = path.join(directory, 'synthetic-bridge')
  await mkdir(bridge, { recursive: true })
  const token = 'synthetic-batch-bridge'
  const instanceId = 'synthetic-batch-instance'
  const root = { type: 'user', name: '合成文库', editable: true }
  const folders = [
    { key: 'EAST2222', path: ['近代史', '上海', '报刊'] },
    { key: 'WEST2222', path: ['地方志', '报刊'] },
  ]
  const memberships = new Map<string, Set<string>>()
  const sent: { key: string; fields: { title: string } }[] = []
  let finishFirst!: () => void
  const first = new Promise<void>(resolve => { finishFirst = resolve })
  const server = createHttpServer(async (request, response) => {
    const send = (body: object) => {
      response.writeHead(200, { 'Content-Type': 'application/json' })
      response.end(JSON.stringify({ ok: true, ...body }))
    }
    if (request.headers['x-shiliao-token'] !== token) return response.writeHead(401).end()
    if (request.url === '/shiliao/v1/status') return send({
      instanceId, verified: true, writeEnabled: true, collectionsEnabled: true, libraries: [root],
    })
    if (request.url === '/shiliao/v1/collections/list') return send({ instanceId, library: root, collections: folders })
    let requestBody = ''
    request.setEncoding('utf8')
    for await (const chunk of request) requestBody += chunk
    const record = JSON.parse(requestBody)
    const key = record.collection?.key
    if (request.url === '/shiliao/v1/collections/check') {
      const members = Object.fromEntries(record.itemKeys.map((id: string) =>
        [id, memberships.get(id)?.has(key) ? 'included' : 'available']))
      return send({ collectionKey: key, members })
    }
    if (request.url === '/shiliao/v1/collections/add') {
      memberships.get(record.key)?.add(key)
      return send({ collectionKey: key, key: record.key, added: true })
    }
    if (request.url !== '/shiliao/v1/collections/create-item' || key !== 'EAST2222')
      return response.writeHead(404).end()
    sent.push(record)
    if (sent.length === 1) await first
    memberships.set(record.key, new Set([key]))
    send({ item: { key: record.key, library: record.library, itemType: record.itemType,
      data: { ...record.fields, collections: [key] } } })
  })
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  try {
    const address = server.address()
    if (!address || typeof address === 'string') throw Error('No synthetic Zotero port')
    await writeFile(path.join(bridge, 'token.json'), JSON.stringify({ instanceId, token, port: address.port }))
    for (const row of await renderer.locator('tr[data-row-id]').all()) await row.getByRole('checkbox').check()
    const open = renderer.getByRole('button', { name: '批量导入 Zotero', exact: true })
    const dialog = renderer.getByRole('dialog', { name: '批量导入 Zotero' })
    const click = (name: string) => dialog.getByRole('button', { name, exact: true }).click()
    await open.click()
    await expect(dialog).toContainText('合成文库')
    const folder = dialog.getByRole('combobox', { name: 'Zotero 目标分类' })
    await folder.click()
    await renderer.getByLabel('搜索分类').fill('上海')
    await renderer.getByRole('option', { name: '近代史 › 上海 › 报刊' }).click()
    await expect(folder).toContainText('上海')
    await renderer.screenshot({ path: info.outputPath('zotero-folder-selected.png') })
    expect(sent).toHaveLength(0)
    await click('确认导入 2 部')
    await expect.poll(() => sent.length).toBe(1)
    await click('停止余下操作')
    await renderer.evaluate(() => window.shiliao!.zotero!.status())
    finishFirst()
    await expect(dialog).toContainText('已导入 1 部 · 跳过 0 部 · 待处理 1 部')
    expect(sent).toHaveLength(1)
    await renderer.screenshot({ path: info.outputPath('zotero-batch-stopped.png') })
    await click('重新预览未完成项')
    await expect(folder).toContainText('上海')
    await click('确认导入 1 部')
    await expect(dialog).toContainText('已导入 1 部 · 跳过 0 部 · 待处理 0 部')
    await click('关闭')
    await open.click()
    await expect(dialog).toContainText('已关联 2 部，自动跳过')
    await expect(dialog.getByRole('button', { name: '确认导入 0 部' })).toBeDisabled()
    await folder.click()
    await renderer.getByRole('option', { name: '地方志 › 报刊' }).click()
    await expect(dialog).toContainText('仅加入分类 2 部')
    await click('确认导入 2 部')
    await expect(dialog).toContainText('仅归类 2 部')
    expect(Array.from(memberships.values(), keys => [...keys])).toEqual([
      ['EAST2222', 'WEST2222'], ['EAST2222', 'WEST2222'],
    ])
    expect(new Set(sent.map(row => row.key)).size).toBe(2)
    expect(sent.map(row => row.fields.title).sort()).toEqual(['QA-正文', 'QA-补充'].sort())
    expect(JSON.stringify(sent)).not.toContain('第四页铁路命中')
  } finally {
    finishFirst()
    server.closeAllConnections()
    server.close()
  }
})

test('catalogue context: closing Zotero, range selection, changing rows and switching libraries retain input', async ({}, info) => {
  // seed() uses a new runtime, a private bridge directory without a token and two local texts.
  const { renderer, directory, libraryPath } = await seed('zotero-row-menu')
  const errors: string[] = []
  renderer.on('pageerror', error => errors.push(error.message))
  const first = renderer.locator('tr[data-row-id]').filter({ hasText: 'QA-正文' })
  const second = renderer.locator('tr[data-row-id]').filter({ hasText: 'QA-补充' })
  const menu = renderer.getByRole('menu', { name: '文献操作' })
  const dialog = renderer.getByRole('dialog', { name: 'Zotero 书目关联与 Word 引文' })
  const click = (name: string) => renderer.getByRole('button', { name, exact: true }).click()
  async function cite(row: Locator, title: string, escape: boolean) {
    await row.locator('.title-cell strong').click({ button: 'right' })
    await menu.getByRole('menuitem', { name: '引用 / Zotero' }).click()
    const targets = dialog.getByRole('list', { name: '引用目标' }).getByRole('listitem')
    await expect(targets).toHaveCount(1)
    await expect(targets).toContainText(title)
    await expect(dialog).toContainText('未连接 Zotero 加载项')
    if (escape) await renderer.keyboard.press('Escape')
    else await dialog.getByRole('button', { name: '关闭弹窗', exact: true }).click()
    await expect(dialog).toHaveCount(0)
    await expect(menu).toHaveCount(0)
    await expect(row).toBeFocused()
    await expect(renderer.locator('#app')).not.toHaveAttribute('aria-hidden', 'true')
    await expect(renderer.locator('body')).toHaveCSS('pointer-events', 'auto')
    expect(errors).toEqual([])
  }
  await cite(first, 'QA-正文', false)
  await first.getByRole('checkbox').click()
  await second.getByRole('checkbox').click({ modifiers: ['Shift'] })
  await expect(renderer.getByLabel('批量操作')).toContainText('已选 2 部')
  await first.dragTo(second)
  await cite(second, 'QA-补充', true)
  await expect(renderer.getByLabel('批量操作')).toContainText('已选 2 部')
  await renderer.screenshot({ path: info.outputPath('zotero-row-menu-closed.png') })
  const query = renderer.getByLabel('全文检索式')
  await query.fill('铁路')
  await query.press('Enter')
  await expect(second).toHaveCount(0)
  await expect(first).toBeVisible()
  await click('库管理')
  await renderer.evaluate(parent => window.shiliao!.host.registerPathsForTest!([parent], 'parent'), directory)
  await click('新建资料库')
  await click('继续新建')
  await renderer.getByLabel('资料库名称', { exact: true }).fill('空白对照库')
  await click('创建并打开')
  await expect.poll(() => renderer.evaluate(() => window.shiliao!.libraries.snapshot())).toMatchObject({ name: '空白对照库' })
  await click('库管理')
  await renderer.evaluate(target => window.shiliao!.host.registerPathsForTest!([target], 'library'), libraryPath)
  await click('打开已有库')
  await click('确认切换')
  await expect.poll(() => renderer.evaluate(() => window.shiliao!.libraries.snapshot())).toMatchObject({ name: 'QA合成库-zotero-row-menu' })
  await click('全目')
  await cite(second, 'QA-补充', false)
  await cite(first, 'QA-正文', true)
  expect(errors).toEqual([])
})

test('Bailian direct is opt-in, persists across restart and can be disabled without a model call', async ({}, info) => {
  // Only save settings. Never request a handshake or a model test with the synthetic hostname.
  const fixture = 'bailian-route'
  const endpoint = 'https://synthetic-workspace.cn-beijing.maas.aliyuncs.com/api/v1'
  const savedService = (windowPage: Page) => windowPage.evaluate(async () => {
    const catalogue = await window.shiliao!.modelServices!.list()
    return catalogue.services[0]
  })
  const direct = (windowPage: Page) => windowPage.getByRole('checkbox', { name: '百炼直连（Windows）' })
  const save = async (windowPage: Page) => {
    await windowPage.getByRole('button', { name: '保存修改', exact: true }).click()
    await expect(windowPage.getByRole('dialog')).toHaveCount(0)
  }
  const { renderer } = await launch(fixture)
  await renderer.getByRole('button', { name: '设置', exact: true }).click()
  await renderer.getByRole('button', { name: '新增模型', exact: true }).click()
  await renderer.getByRole('combobox', { name: '模型类型' }).click()
  await renderer.getByRole('option', { name: '向量模型', exact: true }).click()
  await renderer.getByRole('combobox', { name: '模型平台' }).click()
  await renderer.getByRole('option', { name: '百炼原生', exact: true }).click()
  await expect(direct(renderer)).toHaveCount(0)
  await renderer.getByLabel('服务Workspace ID', { exact: true }).fill('synthetic-workspace')
  await expect(renderer.getByLabel('服务Base URL')).toHaveValue(endpoint)
  await expect(direct(renderer)).not.toBeChecked()
  await direct(renderer).check()
  await expect(renderer.getByRole('button', { name: '验证直连' })).toBeEnabled()
  await save(renderer)
  const active = await savedService(renderer)
  expect(active).toMatchObject({ type: 'embedding', protocol: 'dashscope', base_url: endpoint, bailian_direct: true, key_set: false })
  await stop()

  const reopened = (await launch(fixture)).renderer
  await reopened.getByRole('button', { name: '设置', exact: true }).click()
  const edit = reopened.getByRole('button', { name: '编辑 ' + active!.model, exact: true })
  await edit.click()
  await expect(direct(reopened)).toBeChecked()
  await expect(reopened.getByLabel('服务Base URL')).toHaveValue(endpoint)
  await expect(reopened.locator('.api-key-status')).toHaveAttribute('data-state', 'untested')
  await reopened.screenshot({ path: info.outputPath('bailian-direct-saved.png') })
  await direct(reopened).uncheck()
  await expect(reopened.getByRole('button', { name: '验证直连' })).toHaveCount(0)
  await expect(reopened.locator('.api-key-status')).toHaveAttribute('data-state', 'dirty')
  await save(reopened)
  const disabled = await savedService(reopened)
  expect(disabled).toMatchObject({ id: active!.id, base_url: endpoint, model: active!.model })
  expect(disabled!.bailian_direct).toBeFalsy()
  expect(disabled!.revision).not.toEqual(active!.revision)
  await edit.click()
  await expect(direct(reopened)).not.toBeChecked()
  await expect(reopened.locator('.api-key-status')).toHaveAttribute('data-state', 'untested')
  expect((await reopened.evaluate(() => window.shiliao!.tasks.list!())).rows).toHaveLength(0)
})
