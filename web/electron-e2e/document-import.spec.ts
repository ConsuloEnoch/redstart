import { chromium, expect, test, type Browser, type Page } from '@playwright/test'
import { execFile, spawn, spawnSync, type ChildProcess } from 'node:child_process'
import { promisify } from 'node:util'
import { createServer, type IncomingMessage } from 'node:http'
import { createServer as reservePort } from 'node:net'
import { once } from 'node:events'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { desktopExecutable, desktopAppArgs, documentTask, expandImportSettings, expectImportValue, selectImportValue, setImportToggle } from './desktop-import-helpers'

const root = path.resolve(fileURLToPath(new URL('../../', import.meta.url)))
const boundary = path.join(root, '.tmp', `document-import-${Date.now()}-${process.pid}`)
const runtime = path.join(boundary, 'runtime'), userData = path.join(boundary, 'settings')
const executable = desktopExecutable('out-document-import-compact')
const python = path.join(root, '.venv/Scripts/python.exe')
let browser: Browser | undefined, child: ChildProcess | undefined, page: Page | undefined
function py(source: string, ...args: string[]) {
  const result = spawnSync(python, ['-X', 'utf8', '-c', source, ...args], { cwd: root, windowsHide: true, encoding: 'utf8', env: { ...process.env, SK_RUNTIME_DIR: runtime } })
  if (result.status !== 0) throw new Error(result.stderr || String(result.error))
  return result.stdout.trim()
}
async function launch(name: string) {
  await mkdir(boundary, { recursive: true })
  const socket=reservePort()
  socket.listen(0,'127.0.0.1')
  await once(socket,'listening')
  const port=(socket.address() as {port:number}).port
  await new Promise<void>((resolve,reject)=>socket.close(error=>error ? reject(error) : resolve()))
  child = spawn(executable, desktopAppArgs(), { cwd: path.join(root, 'web'), windowsHide: true, env: { ...process.env, SK_ELECTRON_DEMO: '0', SK_ELECTRON_USER_DATA: userData + '-' + name, SK_RUNTIME_DIR: runtime, SK_ELECTRON_TEST: '1', SK_ELECTRON_TEST_ROOT: boundary, SK_ELECTRON_TEST_PORT: String(port), NO_PROXY: '127.0.0.1,localhost', no_proxy: '127.0.0.1,localhost' } })
  const endpoint=`http://127.0.0.1:${port}`
  for (let n = 0; n < 240; n++) { try { browser = await chromium.connectOverCDP(endpoint,{timeout:1500}); break } catch { if(child.exitCode!==null)break;await new Promise(resolve => setTimeout(resolve, 100)) } }
  if (!browser) throw new Error('Document desktop did not start')
  for (let n = 0; n < 120; n++) { page = browser.contexts()[0]?.pages().find(candidate => candidate.url().startsWith('app://renderer/index.html')); if (page) break; await new Promise(resolve => setTimeout(resolve, 100)) }
  if (!page) throw new Error('Document renderer missing')
  await expect(page.getByText('Electron 已连接')).toBeVisible()
  await page.evaluate(value => window.shiliao!.host.registerPathsForTest!([value], 'parent'), boundary)
  await page.getByRole('button', { name: '新建资料库', exact: true }).click()
  await page.getByLabel('资料库名称', { exact: true }).fill(name)
  await page.getByRole('button', { name: '创建并打开', exact: true }).click()
  await page.getByRole('button', { name: '文献管理', exact: true }).click()
  return page
}
async function choose(renderer: Page, paths: string[]) {
  await renderer.evaluate(values => window.shiliao!.host.registerPathsForTest!(values, 'file'), paths)
  await renderer.getByRole('button', { name: '导入文件', exact: true }).click()
}

async function expectImportReady(renderer: Page) {
  await expect(renderer.getByRole('button', { name: '导入文件', exact: true })).toBeEnabled()
  await expect(renderer.getByRole('button', { name: '导入目录', exact: true })).toBeEnabled()
  await expect(renderer.getByRole('combobox', { name: '目录拆篇方式', exact: true })).toBeEnabled()
  await expect(renderer.getByRole('button', { name: 'OCR / 文档解析设置', exact: true })).toBeVisible()
  await expect(renderer.getByRole('button', { name: '停止检查', exact: true })).toHaveCount(0)
  await expect(renderer.getByRole('dialog')).toHaveCount(0)
  await expect(renderer.locator('.document-import-table,.document-import-row,.document-import-actions')).toHaveCount(0)
  await expect(renderer.getByLabel('导入摘要', {exact:true})).toHaveCount(0)
  await expect(renderer.getByRole('button', { name: /^(重新检查|清空待导入|批填元数据|移除已勾选|更多操作|提交就绪 \d+ 篇|导入 \d+ 篇)$/ })).toHaveCount(0)
  await expect(renderer.getByRole('textbox', { name: /^入库题名 / })).toHaveCount(0)
}

async function ingestTasks(renderer: Page) {
  return renderer.evaluate(async () => (await window.shiliao!.tasks.list!()).rows.filter(row => row.kind === 'ingest'))
}

test('directory policies take effect before selection and automatically name each stored document', async () => {
  const name = '目录入库合成库'
  const renderer = await launch(name)
  const database = path.join(boundary, name, 'library.sqlite3')
  const query = "import sqlite3,sys,json; c=sqlite3.connect(sys.argv[1]); print(json.dumps(c.execute('SELECT title,page_count FROM documents ORDER BY title').fetchall(),ensure_ascii=False))"
  const expected: Array<[string, number]> = []
  const cases = [
    { mode: 'by_subfolder', rows: [['book-1', 2], ['loose-1', 1]] },
    { mode: 'by_file', rows: [['one-2', 1], ['two-2', 1], ['loose-2', 1]] },
    { mode: 'single_doc', rows: [['collection-3', 3]] },
  ] as const
  await expectImportReady(renderer)
  await expectImportValue(renderer, '目录拆篇方式', 'by_file')
  for (const [index, scenario] of cases.entries()) {
    const suffix = index + 1
    const folder = path.join(boundary, 'collection-' + suffix)
    const book = 'book-' + suffix
    await mkdir(path.join(folder, book, 'nested'), { recursive: true })
    const sources = [book + '/one-' + suffix + '.txt', book + '/nested/two-' + suffix + '.md', 'loose-' + suffix + '.txt']
    for (const file of sources) await writeFile(path.join(folder, file), file)
    await selectImportValue(renderer, '目录拆篇方式', scenario.mode)
    await renderer.evaluate(value => window.shiliao!.host.registerPathsForTest!([value], 'source-directory'), folder)
    await renderer.getByRole('button', { name: '导入目录', exact: true }).click()
    await expect(renderer.getByText('已加入 ' + scenario.rows.length + ' 篇', { exact: false })).toBeVisible()
    await expectImportReady(renderer)
    for (const [title, pages] of scenario.rows) expected.push([title, pages])
    expected.sort(([a], [b]) => a.localeCompare(b, 'en'))
    await expect.poll(() => JSON.parse(py(query, database)), { timeout: 20_000 }).toEqual(expected)
    await expect.poll(async () => (await ingestTasks(renderer)).map(task => task.state), { timeout: 20_000 })
      .toEqual(expected.map(() => 'done'))
    for (const file of sources) expect(await readFile(path.join(folder, file), 'utf8')).toBe(file)
  }
  await expect(renderer.getByText(/暂无待处理文献/)).toBeVisible()
  await expect(renderer.getByRole('group', { name: '文献任务状态筛选' })).toHaveCount(0)
  await renderer.getByRole('button', { name: '全目', exact: true }).click()
  await renderer.getByText('book-1', { exact: true }).click({ button: 'right' })
  await renderer.getByRole('menuitem', { name: '修改元数据', exact: true }).click()
  const metadata = renderer.getByRole('dialog', { name: '修改元数据', exact: true })
  await expect(metadata.getByLabel('元数据题名', { exact: true })).toHaveValue('book-1')
  await metadata.getByLabel('元数据题名', { exact: true }).fill('合成书')
  await metadata.getByLabel('元数据责任者', { exact: true }).fill('合成责任者')
  await metadata.getByRole('button', { name: '保存元数据', exact: true }).click()
  await expect(metadata).toBeHidden()
  await expect(renderer.locator('tr[data-row-id]').filter({ hasText: '合成书' })).toContainText('合成责任者')
})

test('offline mixed directories extract PDF text without uploading scans or auxiliary files', async () => {
  const name = '混合目录本地正文库'
  const renderer = await launch(name)
  const folder = path.join(boundary, 'collection-offline')
  for (const group of ['river', 'rail']) {
    const directory = path.join(folder, group)
    await mkdir(directory, { recursive: true })
    await writeFile(path.join(directory, '.lock'), '')
    await writeFile(path.join(directory, 'meta.json'), '{}')
    py("import pymupdf,sys;d=pymupdf.open();d.new_page().insert_text((72,84),sys.argv[2]+' transport in the archives');d.new_page();d.save(sys.argv[1]);d.close()", path.join(directory, 'archive.pdf'), group)
  }
  await setImportToggle(renderer, '是否进行OCR', false)
  await expect(renderer.getByText(/仍在本机读取 PDF 文字层/)).toBeVisible()
  await renderer.evaluate(value => window.shiliao!.host.registerPathsForTest!([value], 'source-directory'), folder)
  await renderer.getByRole('button', { name: '导入目录', exact: true }).click()
  const report = renderer.getByRole('dialog', { name: '目录导入结果' })
  await expect(report).toContainText('已跳过 4 项')
  await expect(report).toContainText('2 篇已加入任务')
  for (const group of ['river', 'rail']) await expect(report).toContainText(group + '/archive.pdf')
  await report.screenshot({ path: path.join(boundary, 'mixed-accepted.png') })
  await report.getByRole('button', { name: '返回导入' }).click()
  await expect.poll(async () => (await ingestTasks(renderer)).map(task => task.state)).toEqual(['done', 'done'])
  const counts = JSON.parse(py(`import sqlite3,json,sys
from src.search import search
from pathlib import Path
root=Path(sys.argv[1])
with sqlite3.connect(root/'library.sqlite3') as c:
 print(json.dumps([len(search(root,'transport')),c.execute('select count(*) from files').fetchone()[0],
    c.execute("select count(*) from pages where ocr_status='pending'").fetchone()[0],
    c.execute('select count(*) from parse_requests').fetchone()[0]]))`, path.join(boundary, name)))
  expect(counts).toEqual([2, 2, 2, 0])
})

test('paged OCR admission, offline trial and durable receipt survive all 129 sources', async ({}, info) => {
  test.setTimeout(180_000)
  const name = '分批补识别合成库'
  const renderer = await launch(name)
  const source = path.join(boundary, 'scans-129')
  const database = path.join(boundary, name, 'library.sqlite3')
  await mkdir(source, { recursive: true })
  py(`import sys,pymupdf
from pathlib import Path
for i in range(129):
 with pymupdf.open() as pdf:
  pdf.new_page(width=160,height=120).insert_text((22,55),f'Q{i:04d}')
  pdf.save(Path(sys.argv[1])/f'原件-{i:04d}.pdf')`, source)
  let posts = 0
  const server = createServer(async (req, res) => {
    if (req.method !== 'POST' || req.url !== '/v1/chat/completions') { res.writeHead(404).end(); return }
    for await (const chunk of req) void chunk
    ++posts
    res.setHeader('Content-Type', 'application/json')
    res.end(JSON.stringify({ choices: [{ message: { content: '合成正文 ' + posts }, finish_reason: 'stop' }] }))
  })
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  try {
    const base = `http://127.0.0.1:${(server.address() as { port: number }).port}/v1`
    await renderer.evaluate(base_url => window.shiliao!.modelServices!.save({
      id: 'batch-vision', name: '合成扫描件', type: 'ocr', provider: 'custom', protocol: 'openai-compatible',
      model: 'synthetic-vision', base_url, enabled: true,
    }), base)
    await setImportToggle(renderer, '是否进行OCR', false)
    await renderer.evaluate(value => window.shiliao!.host.registerPathsForTest!([value], 'source-directory'), source)
    await renderer.getByRole('button', { name: '导入目录', exact: true }).click()
    const state = () => JSON.parse(py(`import sqlite3,json,sys
c=sqlite3.connect(sys.argv[1])
print(json.dumps([c.execute("select count(*) from jobs where kind=? and status='done'",(kind,)).fetchone()[0]
 for kind in ('ingest','reocr')]))`, database))
    await expect.poll(state, { timeout: 65_000 }).toEqual([129, 0])
    await renderer.getByRole('button', { name: '全目', exact: true }).click()
    await renderer.getByRole('button', { name: '待 OCR', exact: true }).click()
    const pending = renderer.getByRole('dialog', { name: '筛选待 OCR 文献' })
    await expect(pending).toContainText('待补 129 部')
    await pending.getByRole('button', { name: '设置补 OCR' }).click()
    await selectImportValue(renderer, '解析模型', 'batch-vision')
    const dialog = renderer.getByRole('dialog', { name: '补 OCR / 文档解析' })
    await dialog.getByRole('button', { name: '试算 OCR 用量' }).click()
    await expect(dialog).toContainText('预计新发送 129 页', { timeout: 15_000 })
    expect(posts).toBe(0)
    await info.attach('补识别试算', { body: await renderer.screenshot(), contentType: 'image/png' })
    await dialog.getByRole('button', { name: '创建 129 个文献任务' }).click()
    await expect(dialog).toBeHidden({ timeout: 15_000 })
    await expect.poll(state, { timeout: 70_000 }).toEqual([129, 129])
    expect(posts).toBe(129)
    const sid = py("import sqlite3,sys;print(sqlite3.connect(sys.argv[1]).execute(\"select distinct submission_id from job_history where kind='reocr'\").fetchone()[0])", database)
    const receipt = await renderer.evaluate(async id => {
      const { generation } = await window.shiliao!.libraries.snapshot()
      return window.shiliao!.imports.submission!(generation, id)
    }, sid)
    expect(receipt?.window_count).toBe(2)
    expect(new Set(receipt?.accepted_ids).size).toBe(129)
  } finally {
    server.closeAllConnections()
    await new Promise<void>(resolve => server.close(() => resolve()))
  }
})

test('OCR rerun skips a saved correction and explicit overwrite preserves its previous version',async()=>{
  const name='重识别合成库'
  const renderer=await launch(name)
  const library=path.join(boundary,name), db=path.join(library,'library.sqlite3')
  py(`import sys,pymupdf
from pathlib import Path
from gui.desktop_service import StoreOnlyEngine
from src import repo
from src.db import connect
from src.ingest import ingest
from src.ocredit import edit_page_with_text
from src.textnorm import prepare_for_index
root=Path(sys.argv[1])
with pymupdf.open() as pdf:
 for page in range(2):pdf.new_page().insert_text((70,70),f"Synthetic scan {page+1}")
 pdf.save(root/'consume'/'Protected OCR.pdf')
ingest(root,StoreOnlyEngine(),register_only=True)
with connect(root/'library.sqlite3') as conn:
 for p in conn.execute('SELECT id,page_no FROM pages'):
  text=f"Original OCR {p['page_no']}"
  norm,seg=prepare_for_index(text)
  repo.fill_page(conn,p['id'],text=text,norm=norm,seg=seg,engine='synthetic-original',conf=1)
 repo.update_document_status(conn,1)
edit_page_with_text(root,1,1,'已保存的人工校对')`,library)

  let posts=0
  const server=createServer(async (req,res)=>{
    if(req.method!=='POST' || req.url!=='/v1/chat/completions'){res.writeHead(404).end();return}
    for await(const chunk of req)void chunk
    posts++
    res.setHeader('Content-Type','application/json')
    res.end(JSON.stringify({choices:[{message:{content:'Fresh OCR attempt '+posts},finish_reason:'stop'}]}))
  })
  await new Promise<void>(resolve=>server.listen(0,'127.0.0.1',resolve))
  try{
    const endpoint=`http://127.0.0.1:${(server.address() as {port:number}).port}/v1`
    await renderer.evaluate(base_url=>window.shiliao!.modelServices!.save({
      id:'rerun-vision',name:'Synthetic vision',type:'ocr',provider:'custom',protocol:'openai-compatible',model:'synthetic-vision',base_url,enabled:true,
    }),endpoint)
    async function openRerun() {
      await renderer.getByRole('button',{name:'全目',exact:true}).click()
      await renderer.getByText('Protected OCR',{exact:true}).click({button:'right'})
      await renderer.getByRole('menuitem',{name:'OCR 处理',exact:true}).click()
      await selectImportValue(renderer,'解析模型','rerun-vision')
      await selectImportValue(renderer,'OCR 处理方式','overwrite')
    }
    const pageRows=()=>JSON.parse(py("import sqlite3,sys,json; c=sqlite3.connect(sys.argv[1]); print(json.dumps(c.execute('SELECT ocr_text,review_status FROM pages ORDER BY page_no').fetchall(),ensure_ascii=False))",db))
    await openRerun()
    const corrected=renderer.getByRole('checkbox',{name:'含已人工校对页'})
    await expect(corrected).not.toBeChecked()
    await renderer.getByRole('button',{name:'创建 1 个文献任务'}).click()
    await expect.poll(pageRows,{timeout:15000}).toEqual([['已保存的人工校对','corrected'],['Fresh OCR attempt 1','pending']])
    expect(posts).toBe(1)
    await openRerun()
    await selectImportValue(renderer,'处理范围','custom')
    await renderer.getByRole('textbox',{name:'原文件页码',exact:true}).fill('1')
    await corrected.check()
    await renderer.getByRole('button',{name:'创建 1 个文献任务'}).click()
    await expect(renderer.getByRole('alertdialog')).toBeVisible()
    expect(posts).toBe(1)
    await renderer.getByRole('button',{name:'确认覆盖并开始'}).click()
    await expect.poll(pageRows,{timeout:15000}).toEqual([['Fresh OCR attempt 2','pending'],['Fresh OCR attempt 1','pending']])
    expect(py("import sqlite3,sys; c=sqlite3.connect(sys.argv[1]);print(c.execute('SELECT t.text FROM page_previous_text t JOIN pages p ON p.id=t.page_id WHERE p.page_no=1').fetchone()[0])",db)).toBe('已保存的人工校对')
  } finally {
    server.closeAllConnections()
    await new Promise<void>(resolve=>server.close(()=>resolve()))
  }
})
function multipart(request: IncomingMessage, body: Buffer) {
  const boundary = /boundary=(?:"([^"]+)"|([^;\s]+))/.exec(request.headers['content-type'] || '')
  if (!boundary) throw new Error('Missing multipart boundary')
  const delimiter = Buffer.from('--' + (boundary[1] || boundary[2])), fields: Record<string, Buffer> = {}
  let offset = body.indexOf(delimiter)
  while (offset >= 0) {
    const start = offset + delimiter.length, next = body.indexOf(delimiter, start)
    if (next < 0) break
    const end = body.indexOf('\r\n\r\n', start)
    const name = /\bname="([^"]+)"/.exec(body.subarray(start, end).toString('latin1'))?.[1]
    if (name && end >= 0 && end < next) fields[name] = body.subarray(end + 4, next - 2)
    offset = next
  }
  return fields
}
test.afterEach(async ({}, info) => {
  if (page && info.status !== info.expectedStatus) await info.attach('文献任务失败画面', { body: await page.screenshot({ fullPage: true }), contentType: 'image/png' }).catch(() => {})
  if (page) {
    const tasks = await page.evaluate(() => window.shiliao!.tasks.list!()).catch(() => null)
    for (const task of tasks?.rows || []) if (task.task_id && !['done', 'partial', 'failed', 'cancelled'].includes(task.state)) await page.evaluate(id => window.shiliao!.tasks.cancel(id!), task.task_id).catch(() => {})
    await page.evaluate(() => window.shiliao!.host.quitForTest!()).catch(() => {})
  }
  await browser?.close().catch(() => {}); browser = undefined; page = undefined
  if(child && child.exitCode===null && child.signalCode===null) {
    const exited=once(child,'exit')
    await Promise.race([exited,new Promise(resolve=>setTimeout(resolve,2000))])
    if(child.exitCode===null && child.signalCode===null)child.kill()
    await exited
  }
  child=undefined
})

test('mixed selection admits only ready documents and reports problems without replay on close', async ({}, info) => {
  test.setTimeout(90_000)
  await mkdir(boundary, { recursive: true })
  const sources = ['ReadyA.txt', 'ReadyB.md', 'NeedsOCR.pdf'].map(name => path.join(boundary, name))
  await writeFile(sources[0]!, 'Synthetic archive A, unique body.', 'utf8')
  await writeFile(sources[1]!, '# Synthetic archive B\nUnique markdown body.', 'utf8')
  py("import pymupdf,sys;d=pymupdf.open();d.new_page(width=200,height=100);d.save(sys.argv[1]);d.close()", sources[2]!)
  const originals = await Promise.all(sources.map(file => readFile(file)))
  const renderer = await launch('逐文献就绪受理合成库')
  await renderer.setViewportSize({ width: 1600, height: 1000 })
  const parserSettings = renderer.getByRole('button', { name: 'OCR / 文档解析设置', exact: true })
  const embeddingSettings = renderer.getByRole('button', { name: '向量化设置', exact: true })
  await expect(parserSettings).toHaveAttribute('aria-expanded', 'false')
  await expect(embeddingSettings).toHaveAttribute('aria-expanded', 'false')
  await expect(renderer.getByLabel('解析模型', { exact: true })).toBeHidden()
  await expect(renderer.getByLabel('向量模型', { exact: true })).toBeHidden()
  await expect(renderer.getByLabel('是否进行OCR', { exact: true })).toBeVisible()
  await expect(renderer.getByLabel('是否向量化', { exact: true })).toBeVisible()
  await expect(renderer.getByRole('button', { name: '管理来源', exact: true })).toHaveCount(0)
  await expect(renderer.getByLabel('搜索文献任务', { exact: true })).toHaveCount(0)
  await expect(renderer.getByLabel('任务状态', { exact: true })).toHaveCount(0)
  await expect(renderer.getByRole('button', { name: '调整归组 / 正文来源', exact: true })).toHaveCount(0)
  await expectImportReady(renderer)
  await renderer.screenshot({ path: path.join(boundary, 'document-import-ready-collapsed.png'), fullPage: true })
  await expandImportSettings(renderer, 'ocr')
  await renderer.getByRole('button', { name: '高级 OCR 设置', exact: true }).click()
  await expect.poll(async () => renderer.evaluate(() => {
    const list=document.querySelector('.document-import-list')!.getBoundingClientRect()
    const settings=document.querySelector('.document-import-settings')!.getBoundingClientRect()
    const tasks=document.querySelector('.document-import-tasks')!.getBoundingClientRect()
    return { gap:Math.round(tasks.top-list.bottom),sameColumn:Math.abs(tasks.left-list.left)<2,settingsTaller:settings.bottom>list.bottom+24 }
  })).toEqual({ gap:24,sameColumn:true,settingsTaller:true })
  const layout = await renderer.evaluate(() => {
    const rect = (selector: string) => { const value = document.querySelector(selector)!.getBoundingClientRect(); return { top: value.top, bottom: value.bottom, left: value.left, width: value.width } }
    return { list: rect('.document-import-list'), tasks: rect('.document-import-tasks'), settings: rect('.document-import-settings') }
  })
  expect(layout.settings.bottom).toBeGreaterThan(layout.list.bottom)
  expect(Math.abs(layout.tasks.top - layout.list.bottom - 24)).toBeLessThanOrEqual(1)
  expect(Math.abs(layout.tasks.left - layout.list.left)).toBeLessThanOrEqual(1)
  expect(Math.abs(layout.tasks.width - layout.list.width)).toBeLessThanOrEqual(1)
  await renderer.screenshot({ path: path.join(boundary, 'document-import-ready.png'), fullPage: true })
  await choose(renderer, sources)
  const issues = renderer.getByRole('dialog', { name: '部分文献未导入', exact: true })
  await expect(issues).toBeVisible({ timeout: 20_000 })
  await expect(issues).toContainText('NeedsOCR')
  await expect(issues).toContainText(/解析模型|OCR 模型/)
  await expect(issues).not.toContainText('ReadyA')
  await expect(issues).not.toContainText('ReadyB')
  await renderer.screenshot({ path: info.outputPath('mixed-source-issues.png') })
  await issues.getByRole('button', { name: '返回导入', exact: true }).click()
  await expectImportReady(renderer)
  await expect.poll(async () => (await renderer.evaluate(async () => { const library = await window.shiliao!.libraries.snapshot(); return window.shiliao!.imports.history(library.generation) })).total, { timeout: 20_000 }).toBe(2)
  await expect.poll(async () => (await renderer.evaluate(() => window.shiliao!.tasks.list!())).rows.filter(row => row.kind === 'ingest').map(row => row.state), { timeout: 20_000 }).toEqual(['done', 'done'])
  const originalTaskIds = (await ingestTasks(renderer)).map(task => task.task_id)
  await choose(renderer, [sources[2]!])
  const failure = renderer.getByRole('dialog', { name: '未能导入', exact: true })
  await expect(failure).toContainText('NeedsOCR')
  await expect(failure).toContainText(/解析模型|OCR 模型/)
  await renderer.keyboard.press('Escape')
  await expectImportReady(renderer)
  expect((await ingestTasks(renderer)).map(task => task.task_id)).toEqual(originalTaskIds)
  const result = JSON.parse(py("import sqlite3,json,sys;c=sqlite3.connect(sys.argv[1]);print(json.dumps({'documents':c.execute('select title from documents order by title').fetchall(),'jobs':c.execute(\"select id,status,params from jobs where kind='ingest' order by id\").fetchall()}));c.close()", path.join(boundary, '逐文献就绪受理合成库/library.sqlite3')))
  expect(result.documents).toEqual([['ReadyA'], ['ReadyB']])
  expect(result.jobs).toHaveLength(2)
  const params = result.jobs.map((row: any[]) => JSON.parse(row[2]))
  expect(new Set(params.map((value: any) => value.task_id)).size).toBe(2)
  expect(params.every((value: any) => value.source_hashes.length === 1)).toBe(true)
  expect(new Set(params.map((value: any) => value.submission_id)).size).toBe(1)
  const receipt = await renderer.evaluate(async id => { const library = await window.shiliao!.libraries.snapshot(); return window.shiliao!.imports.submission!(library.generation, id) }, params[0].submission_id)
  expect(receipt?.accepted_count).toBe(2); expect(receipt?.rejected_count).toBe(0)
  for (let n = 0; n < sources.length; n++) expect(await readFile(sources[n]!)).toEqual(originals[n])
  await renderer.setViewportSize({ width: 900, height: 900 })
  await renderer.locator('.main-area').evaluate(element => { element.scrollTop = 0 })
  await renderer.screenshot({ path: path.join(boundary, 'document-import-narrow.png'), fullPage: true })
  const bounds = await renderer.evaluate(() => ({ width: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth }))
  expect(bounds.scroll).toBeLessThanOrEqual(bounds.width + 1)
  await info.attach('独立受理回执', { body: JSON.stringify(receipt), contentType: 'application/json' })
  await renderer.getByRole('button', { name: '任务历史', exact: true }).click()
  const history = renderer.getByLabel('任务历史页面')
  const subject = history.getByRole('row').filter({ hasText: 'ReadyA' })
  await expect(history.locator('tbody tr')).toHaveCount(2)
  await subject.getByRole('button', { name: '归档', exact: true }).click()
  const prompt = renderer.getByRole('alertdialog')
  await expect(prompt).toContainText('ReadyA')
  await expect(prompt.getByRole('button', { name: '确认归档' })).toBeEnabled()
  await renderer.screenshot({ path: info.outputPath('task-archive-preview.png') })
  await prompt.getByRole('button', { name: '确认归档' }).click()
  await expect(subject).toHaveCount(0)
  await expect(history.locator('tbody tr')).toHaveCount(1)
  await history.getByRole('button', { name: '已归档', exact: true }).click()
  await expect(subject).toHaveCount(1)
  await renderer.screenshot({ path: info.outputPath('task-archive-list.png') })
  await subject.getByRole('button', { name: '移回未归档' }).click()
  await prompt.getByRole('button', { name: '确认移回' }).click()
  await expect(history).toContainText('暂无已归档的任务')
  await history.getByRole('button', { name: '未归档', exact: true }).click()
  await expect(history.locator('tbody tr')).toHaveCount(2)
  const restored = await renderer.evaluate(async () => {
    const library = await window.shiliao!.libraries.snapshot()
    return window.shiliao!.imports.history(library.generation)
  })
  expect(restored.rows.map(job => job.id).sort()).toEqual(result.jobs.map((row: number[]) => row[0]).sort())
  for (let n = 0; n < sources.length; n++) expect(await readFile(sources[n]!)).toEqual(originals[n])
})

test('all-ready files are admitted once and navigation leaves the next import immediately available', async () => {
  const renderer = await launch('空清单往返合成库')
  const sources = ['AdmittedA.txt', 'AdmittedB.md'].map(name => path.join(boundary, name))
  await writeFile(sources[0]!, 'Synthetic admitted document A.', 'utf8')
  await writeFile(sources[1]!, 'Synthetic admitted document B.', 'utf8')
  await choose(renderer, sources)
  await expect(renderer.getByText('已加入 2 篇', { exact: false })).toBeVisible()
  await expectImportReady(renderer)
  await expect.poll(async () => (await renderer.evaluate(() => window.shiliao!.tasks.list!())).rows.filter(row => row.kind === 'ingest').map(row => row.state), { timeout: 20_000 }).toEqual(['done', 'done'])
  const taskIds = (await renderer.evaluate(() => window.shiliao!.tasks.list!())).rows.filter(row => row.kind === 'ingest').map(row => row.task_id)
  await renderer.getByRole('button', { name: '设置', exact: true }).click()
  await expect(renderer.getByRole('heading', { name: '设置', exact: true })).toBeVisible()
  await renderer.getByRole('button', { name: '文献管理', exact: true }).click()
  await expectImportReady(renderer)
  await renderer.evaluate(() => window.shiliao!.modelServices!.list())
  await expect(renderer.getByRole('alert')).toHaveCount(0)
  await expect(renderer.getByText('已选 0 篇', { exact: false })).toHaveCount(0)
  expect((await renderer.evaluate(() => window.shiliao!.tasks.list!())).rows.filter(row => row.kind === 'ingest').map(row => row.task_id)).toEqual(taskIds)
  const library = await renderer.evaluate(() => window.shiliao!.libraries.snapshot())
  expect(library.counts.documents).toBe(2)
  expect((await renderer.evaluate(generation => window.shiliao!.imports.history(generation), library.generation)).total).toBe(2)
  await renderer.locator('.main-area').evaluate(element => { element.scrollTop = 0 })
  await renderer.screenshot({ path: path.join(boundary, 'document-import-empty-reviewed.png'), fullPage: true })
  const third = path.join(boundary, 'AdmittedC.txt')
  await writeFile(third, 'Synthetic admitted document C.', 'utf8')
  await choose(renderer, [third])
  await expect(renderer.getByText('已加入 1 篇', { exact: false })).toBeVisible()
  await expectImportReady(renderer)
  await expect.poll(async () => (await ingestTasks(renderer)).map(task => task.state), { timeout: 20_000 }).toEqual(['done', 'done', 'done'])
  expect((await ingestTasks(renderer)).slice(0, 2).map(task => task.task_id)).toEqual(taskIds)
  await choose(renderer, [third])
  const duplicate = renderer.getByRole('dialog', { name: '未能导入', exact: true })
  await expect(duplicate).toContainText('AdmittedC')
  await duplicate.getByRole('button', { name: '在全目查看', exact: true }).click()
  await expect(renderer.getByRole('heading', { name: '全目', exact: true })).toBeVisible()
  await expect(renderer.locator('tr[data-row-id]')).toHaveCount(1)
  await expect(renderer.locator('tr[data-row-id]')).toContainText('AdmittedC')
  expect(await ingestTasks(renderer)).toHaveLength(3)
})

test('one submission has independent OCR tasks, fragment concurrency and a durable backlog beyond 64', async ({}, info) => {
  test.setTimeout(240_000)
  await mkdir(boundary, { recursive: true })
  const sources = Array.from({ length: 70 }, (_, index) => path.join(boundary, `Queue${String(index).padStart(2, '0')}.pdf`))
  py("import pymupdf,sys,json;\nfor n,f in enumerate(json.loads(sys.argv[1])):\n d=pymupdf.open();count=100 if n==0 else 40 if n==1 else 1\n for p in range(1,count+1):d.new_page(width=240,height=100).insert_text((10,35),'Doc'+str(n)+' physical '+str(p))\n d.save(f);d.close()", JSON.stringify(sources))
  const released = new Set<number>(), jobs = new Map<string, { index: number; texts: string[]; done: boolean }>(), errors: string[] = []
  let base = '', counter = 0, inflight = 0, peak = 0
  const extract = promisify(execFile)
  const server = createServer(async (request, response) => {
    try {
      const chunks: Buffer[] = []; for await (const chunk of request) chunks.push(Buffer.from(chunk))
      const body = Buffer.concat(chunks)
      const json = (value: unknown) => { response.writeHead(200, { 'Content-Type': 'application/json' }); response.end(JSON.stringify(value)) }
      if (request.method === 'POST' && request.url === '/api/v2/ocr/jobs') {
        const fields = multipart(request, body), id = 'job-' + (++counter), file = path.join(boundary, id + '.pdf')
        await writeFile(file, fields.file!)
        // Keep the mock HTTP server responsive to other fragments during PDF extraction.
        const { stdout } = await extract(python, ['-X', 'utf8', '-c',
          "import pymupdf,json,sys;d=pymupdf.open(sys.argv[1]);print(json.dumps([p.get_text().strip() for p in d]));d.close()", file],
          { cwd: root, windowsHide: true, encoding: 'utf8', env: { ...process.env, SK_RUNTIME_DIR: runtime } })
        const texts = JSON.parse(stdout) as string[]
        const index = Number(/^Doc(\d+)/.exec(texts[0]!)![1]); jobs.set(id, { index, texts, done: false }); peak = Math.max(peak, ++inflight)
        json({ code: 0, data: { jobId: id } })
      } else if (request.method === 'GET' && request.url?.startsWith('/api/v2/ocr/jobs/')) {
        const id = request.url.split('/').at(-1)!, job = jobs.get(id)!
        json({ code: 0, data: { state: released.has(job.index) ? 'done' : 'running', resultUrl: { jsonUrl: base + '/result/' + id } } })
      } else if (request.url?.startsWith('/result/')) {
        const job = jobs.get(request.url.split('/').at(-1)!)!
        if (!job.done) { job.done = true; inflight-- }
        response.writeHead(200, { 'Content-Type': 'application/x-ndjson' }); response.end(JSON.stringify({ result: { layoutParsingResults: job.texts.map(text => ({ markdown: { text } })) } }) + '\n')
      } else throw new Error('Unexpected synthetic route ' + request.url)
    } catch (error) { errors.push(String(error)); response.writeHead(500); response.end('synthetic fixture error') }
  })
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve)); base = `http://127.0.0.1:${(server.address() as { port: number }).port}`
  try {
    const renderer = await launch('批量独立任务合成库')
    await renderer.evaluate(async base_url => { await window.shiliao!.modelServices!.save({ schema_version: 3, id: 'document-paddle', name: 'document-paddle', type: 'ocr', provider: 'paddleocr', protocol: 'paddleocr-api', model: 'PaddleOCR-VL-1.6', base_url, enabled: true }, 'synthetic-document-key'); await window.shiliao!.tasks.setConcurrency!({ mode: 'manual', limit: 2 }) }, base)
    // Reloading the view refreshes the shared service catalogue without choosing a model automatically.
    await renderer.getByRole('button', { name: '全目', exact: true }).click()
    await renderer.getByRole('button', { name: '文献管理', exact: true }).click()
    await selectImportValue(renderer, '解析模型', 'document-paddle')
    await choose(renderer, sources)
    await expect(renderer.getByText('已加入 70 篇', { exact: false })).toBeVisible({ timeout: 40_000 })
    await expectImportReady(renderer)
    const generation = (await renderer.evaluate(() => window.shiliao!.libraries.snapshot())).generation
    await expect.poll(async () => (await renderer.evaluate(g => window.shiliao!.tasks.documents!(g), generation)).total, { timeout: 20_000 }).toBe(70)
    const first = await renderer.evaluate(g => window.shiliao!.tasks.documents!(g), generation)
    const last = await renderer.evaluate(g => window.shiliao!.tasks.documents!(g, 50), generation)
    expect(first.rows).toHaveLength(50); expect(last.rows).toHaveLength(20)
    expect(first.counts.all).toBe(70); expect(first.counts.running).toBeLessThanOrEqual(2)
    const filters=renderer.getByRole('group',{name:'文献任务状态筛选'})
    const runningFilter=filters.getByRole('button',{name:/^运行中\s*2$/})
    await runningFilter.click()
    await expect(runningFilter).toHaveAttribute('aria-pressed','true')
    await expect(renderer.locator('.document-task-list article')).toHaveCount(2)
    await expect(documentTask(renderer,'Queue00')).toBeVisible()
    await expect(documentTask(renderer,'Queue01')).toBeVisible()
    const allFilter=filters.getByRole('button',{name:/^全部\s*70$/})
    await allFilter.click()
    await expect(allFilter).toHaveAttribute('aria-pressed','true')
    await expect(renderer.locator('.document-task-list article')).toHaveCount(50)
    await expect.poll(() => peak, { timeout: 20_000 }).toBeGreaterThanOrEqual(2)
    expect(peak).toBeLessThanOrEqual(4)
    // Both slots belong to the first submission. Control a second, entirely
    // queued submission from the toolbar, including its two off-screen jobs.
    const other = Array.from({length:52},(_,index)=>path.join(boundary,`BatchB${String(index).padStart(2,'0')}.txt`))
    await Promise.all(other.map((file,index)=>writeFile(file,'Second collection '+index)))
    await choose(renderer,other)
    await expect(renderer.getByText('已加入 52 篇',{exact:false})).toBeVisible()
    await renderer.getByRole('button',{name:'管理批次',exact:true}).click()
    const manager=renderer.getByRole('dialog',{name:'管理任务批次'})
    const secondBatch=manager.getByRole('region').filter({hasText:'BatchB00'})
    await expect(secondBatch).toContainText('排队 52')
    await secondBatch.getByRole('button',{name:'暂停批次'}).click()
    await expect(secondBatch).toContainText('暂停 52')
    await expect(manager.getByRole('region').filter({hasText:'Queue00'})).toContainText('运行中 2')
    await manager.screenshot({path:path.join(boundary,'two-submissions.png')})
    await secondBatch.getByRole('button',{name:'继续批次'}).click()
    await expect(secondBatch).toContainText('排队 52')
    await secondBatch.getByRole('button',{name:'取消批次'}).click()
    const confirm=renderer.getByRole('alertdialog')
    await expect(confirm).toContainText('停止本批 52 篇')
    await confirm.getByRole('button',{name:'确认取消批次'}).click()
    await expect(secondBatch).toHaveCount(0)
    await manager.getByRole('button',{name:'关闭',exact:true}).click()
    expect((await renderer.evaluate(g=>window.shiliao!.tasks.documents!(g),generation)).counts).toMatchObject({all:70,pending:68,running:2})
    const admittedTaskIds = (await renderer.evaluate(() => window.shiliao!.tasks.list!())).rows.filter(row => row.kind === 'ingest').map(row => row.task_id)
    await renderer.getByRole('button', { name: '设置', exact: true }).click()
    await expect(renderer.getByRole('heading', { name: '设置', exact: true })).toBeVisible()
    await renderer.getByRole('button', { name: '文献管理', exact: true }).click()
    await renderer.evaluate(() => window.shiliao!.modelServices!.list())
    await renderer.waitForTimeout(500)
    await expect(renderer.getByRole('alert')).toHaveCount(0)
    expect((await renderer.evaluate(g => window.shiliao!.tasks.documents!(g), generation)).total).toBe(70)
    expect((await renderer.evaluate(() => window.shiliao!.tasks.list!())).rows.filter(row => row.kind === 'ingest').map(row => row.task_id)).toEqual(admittedTaskIds)
    const victim = last.rows.find(row => row.state === 'pending')!
    await renderer.evaluate(id => window.shiliao!.tasks.cancel(id!), victim.task_id)
    expect((await renderer.evaluate(id => window.shiliao!.tasks.snapshot(id!), victim.task_id)).state).toBe('cancelled')
    await renderer.screenshot({ path: path.join(boundary, 'document-import-queue.png'), fullPage: true })
    const running = (await renderer.evaluate(() => window.shiliao!.tasks.list!())).rows.filter(row => row.state === 'running')
    expect(running.length).toBe(2)
    const a = running.find(row => row.title === 'Queue00')!, b = running.find(row => row.title === 'Queue01')!
    await renderer.getByRole('button', { name: '下一页任务', exact: true }).click()
    const compact = documentTask(renderer, 'Queue00')
    await expect(compact).toBeVisible()
    await expect(compact.getByRole('progressbar', { name: 'Queue00进度', exact: true })).toBeVisible()
    await expect(compact.getByRole('progressbar')).not.toHaveAttribute('aria-valuenow')
    await expect(compact.getByLabel('文献任务阶段', { exact: true })).toContainText(/OCR|解析|提交|准备|额度|网络/)
    await expect(compact.getByRole('button')).toHaveCount(2)
    await expect(compact.getByRole('button', { name: '查看原件与阶段明细', exact: true })).toHaveCount(0)
    await expect(compact).not.toContainText('个原件')
    await expect(compact).not.toContainText('当前阶段')
    await expect(compact).not.toContainText('解析分片已完成')
    expect((await compact.boundingBox())!.height).toBeLessThanOrEqual(112)
    await compact.getByRole('button', { name: '暂停文献 Queue00', exact: true }).click()
    released.add(0); released.add(1)
    await expect.poll(async () => (await renderer.evaluate(id => window.shiliao!.tasks.snapshot(id!), a.task_id)).state, { timeout: 30_000 }).toBe('paused')
    await expect.poll(async () => (await renderer.evaluate(id => window.shiliao!.tasks.snapshot(id!), b.task_id)).state, { timeout: 40_000 }).toBe('done')
    // A remote job can outlive local cancellation. Retain the overall count
    // and independently verify the bounded window before cancelling the queue.
    const peakBeforeStopping = peak
    expect(peakBeforeStopping).toBeLessThanOrEqual(4)
    // Stop the backlog so that resuming A has a free execution slot.
    for (const row of [...first.rows, ...last.rows]) {
      if (row.task_id === a.task_id) continue
      const current = await renderer.evaluate(id => window.shiliao!.tasks.snapshot(id!), row.task_id)
      if (!['done', 'cancelled', 'failed', 'partial'].includes(current.state)) await renderer.evaluate(id => window.shiliao!.tasks.cancel(id!), row.task_id)
    }
    await compact.getByRole('button', { name: '继续文献 Queue00', exact: true }).click()
    await expect.poll(async () => (await renderer.evaluate(id => window.shiliao!.tasks.snapshot(id!), a.task_id)).state, { timeout: 60_000 }).toBe('done')
    const saved = JSON.parse(py("import sqlite3,json,sys;c=sqlite3.connect(sys.argv[1]);print(json.dumps({'pages':c.execute('select d.title,p.page_no,p.ocr_text from pages p join documents d on d.id=p.document_id where d.title in (\"Queue00\",\"Queue01\") order by d.title,p.page_no').fetchall(),'requests':c.execute('select count(*) from parse_requests').fetchone()[0]}));c.close()", path.join(boundary, '批量独立任务合成库/library.sqlite3')))
    expect(saved.pages).toHaveLength(140)
    for (const [title, number, text] of saved.pages) expect(text).toBe(`Doc${title === 'Queue00' ? 0 : 1} physical ${number}`)
    expect([...jobs.values()].filter(value => value.index === 0)).toHaveLength(5)
    expect([...jobs.values()].filter(value => value.index === 1)).toHaveLength(2)
    expect(errors).toEqual([])
    const outstanding = [...jobs.values()].filter(row => !row.done)
    expect(outstanding.every(row => row.index > 1)).toBe(true)
    const evidence = { peak, peakBeforeStopping, pendingAtRemote: outstanding.length, accepted: 70,
      firstPage: first.rows.length, lastPage: last.rows.length, sourcePages: saved.pages.length }
    await writeFile(path.join(boundary, 'document-task-evidence.json'), JSON.stringify({ ...evidence, independentlyCancelled: victim.task_id }))
    await info.attach('独立文献与持久队列证据', { body: JSON.stringify(evidence), contentType: 'application/json' })
  } finally { for (let index = 0; index < 70; index++) released.add(index); server.closeAllConnections(); await new Promise<void>(resolve => server.close(() => resolve())) }
})
