import { chromium, expect, test, type Browser, type Locator, type Page } from '@playwright/test'
import { spawn, spawnSync, type ChildProcess } from 'node:child_process'
import { createWriteStream } from 'node:fs'
import { access, mkdir, readFile, writeFile } from 'node:fs/promises'
import { createServer } from 'node:net'
import { createHash } from 'node:crypto'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { verifyProofPdfResize } from '../e2e/reader-pdf-drag'
import { headinglessMarkdown, markdownStart, markdownTarget, selectMarkdownEndpoints } from '../e2e/reader-long-markdown'

const root = path.resolve(fileURLToPath(new URL('../../', import.meta.url)))
const boundary = path.join(root, '.tmp', `reader-desktop-${Date.now()}-${process.pid}`)
const libraryPath = path.join(boundary, 'library')
const python = path.join(root, '.venv', 'Scripts', 'python.exe')
const executable = process.env.SK_ELECTRON_EXECUTABLE
let browser: Browser | undefined, child: ChildProcess | undefined, page: Page

async function freePort() {
  const server = createServer()
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  const port = (server.address() as { port: number }).port
  await new Promise<void>(resolve => server.close(() => resolve()))
  return port
}
async function launch(profile = 'default', openLibrary = true) {
  if (!executable) throw new Error('SK_ELECTRON_EXECUTABLE must name the new complete reader build')
  await access(executable)
  const user = path.join(boundary, 'user', profile)
  await mkdir(user, { recursive: true })
  const port = await freePort()
  const env: NodeJS.ProcessEnv = { ...process.env, SK_ELECTRON_DEMO: '0', SK_ELECTRON_USER_DATA: user,
    SK_RUNTIME_DIR: path.join(boundary, 'runtime'), SK_ELECTRON_TEST: '1', SK_ELECTRON_TEST_ROOT: boundary,
    SK_ELECTRON_TEST_PORT: String(port), NO_PROXY: '127.0.0.1,localhost', no_proxy: '127.0.0.1,localhost' }
  delete env.SK_PYTHON; delete env.ELECTRON_RUN_AS_NODE; delete env.SK_STARTUP_LIBRARY
  child = spawn(executable, openLibrary ? ['--library', libraryPath] : [], { cwd: path.join(root, 'web'), windowsHide: true, env })
  // Drain both pipes during rapid navigation. Electron can synchronously log
  // rejected IPC calls, blocking the host if the test never consumes stderr.
  child.stdout?.pipe(createWriteStream(path.join(boundary, profile + '-stdout.log'), { flags: 'a' }))
  child.stderr?.pipe(createWriteStream(path.join(boundary, profile + '-stderr.log'), { flags: 'a' }))
  let startupError: Error | undefined
  child.once('error', error => { startupError = error })
  for (let i = 0; i < 240; i++) {
    if (startupError) throw startupError
    if (child.exitCode !== null) throw new Error(`Reader exited before startup: ${child.exitCode}`)
    try { browser = await chromium.connectOverCDP(`http://127.0.0.1:${port}`, { timeout: 1500 }); break } catch {}
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  if (!browser) throw new Error('Reader did not expose its isolated test connection')
  let renderer: Page | undefined
  for (let i = 0; i < 240; i++) {
    if (startupError) throw startupError
    if (child.exitCode !== null) throw new Error(`Reader exited before renderer startup: ${child.exitCode}`)
    renderer = browser.contexts().flatMap(context => context.pages()).find(candidate => candidate.url().startsWith('app://renderer/index.html'))
    if (renderer && !renderer.isClosed()) break
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  if (!renderer) throw new Error('Reader renderer did not finish creating its application page')
  page = renderer
  await page.waitForLoadState('domcontentloaded')
  await expect(page.getByText('Electron 已连接', { exact: true })).toBeVisible({ timeout: 30_000 })
  // Expanded reading intentionally keeps the catalogue mounted but hidden on
  // restart; attachment proves it has loaded without changing restored layout.
  if (openLibrary) await expect(page.locator('tr[data-row-id="1"]')).toBeAttached({ timeout: 30_000 })
  else await expect(page.locator('.library-welcome')).toBeVisible({ timeout: 30_000 })
  await page.setViewportSize({ width: 1600, height: 1000 })
}
async function stop() {
  const running = child
  if (page && !page.isClosed()) await page.evaluate(() => window.shiliao!.host.quitForTest!()).catch(() => {})
  if (running && running.exitCode === null) await Promise.race([
    new Promise<void>(resolve => running.once('exit', () => resolve())), new Promise<void>(resolve => setTimeout(resolve, 5000)),
  ])
  await browser?.close().catch(() => {}); browser = undefined
  if (running?.exitCode === null) running.kill()
  child = undefined
}
async function formalText(docId = 1, number = 1) {
  return page.evaluate(async ({ docId, number }) => {
    const { generation } = await window.shiliao!.libraries.snapshot()
    const response = await window.shiliao!.reader!.request('page', { generation, doc_id: docId, page: number, query: {} })
    return response.segments.map((part: any) => part.text).join('') as string
  }, { docId, number })
}
const session = () => page.locator('.reader-session:visible').last()
const source = () => session().getByRole('button', { name: '原件', exact: true })
async function chooseSource(name: string) {
  await session().getByRole('combobox', { name: '选择原件' }).click()
  await page.getByRole('option', { name, exact: true }).click()
}
async function findInMarkdown(pane: Locator, text: string) {
  await pane.getByRole('button', { name: '在 Markdown 中查找', exact: true }).click()
  const search = pane.getByLabel('查找 Markdown', { exact: true })
  await search.fill(text)
  await search.press('Enter')
  await expect(pane.getByText(text, { exact: true }).first()).toBeInViewport({ timeout: 25_000 })
  await search.press('Escape')
}

function clipboardHash() {
  // Only the digest of the synthetic copy is returned, never clipboard text.
  const script = "$text=[string](Get-Clipboard -Raw);$text=$text.Replace(\"`r`n\",\"`n\");$sha=[Security.Cryptography.SHA256]::Create();try{[BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($text))).Replace('-','').ToLowerInvariant()}finally{$sha.Dispose()}"
  const result = spawnSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', script], { windowsHide: true, encoding: 'utf8' })
  expect(result.status, 'Native clipboard digest helper must complete').toBe(0)
  return result.stdout.trim()
}

async function measureNavigation(target: number) {
  return page.evaluate(async target => {
    const pane = [...document.querySelectorAll<HTMLElement>('.reader-session')].reverse().find(element => element.getBoundingClientRect().width > 0)!
    const input = pane.querySelector<HTMLInputElement>('input[aria-label="扫描页序号"]')!
    const needle = `性能第${target}页：`
    const ready = () => {
      const content = pane.querySelector<HTMLElement>('.reader-main-content')!
      return input.value === String(target) && pane.getAttribute('aria-busy') !== 'true'
        && getComputedStyle(content).visibility !== 'hidden' && content.getBoundingClientRect().height > 0
        && Boolean(pane.querySelector('.cm-content')?.textContent?.includes(needle))
    }
    const started = performance.now()
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, String(target))
    input.dispatchEvent(new Event('input', { bubbles: true }))
    input.dispatchEvent(new Event('change', { bubbles: true }))
    await new Promise<void>((resolve, reject) => {
      const check = () => {
        if (performance.now() - started > 10_000) { reject(new Error(`Reader never reached page ${target}`)); return }
        if (!ready()) { requestAnimationFrame(check); return }
        requestAnimationFrame(() => requestAnimationFrame(() => { if (ready()) resolve(); else check() }))
      }
      requestAnimationFrame(check)
    })
    return { target, durationMs: performance.now() - started, finishedAt: performance.now(), visibility: document.visibilityState }
  }, target)
}

async function startSqlLoad() {
  const script = String.raw`
import sqlite3,sys,threading
stop=threading.Event()
def input_closed():
 sys.stdin.buffer.read();stop.set()
threading.Thread(target=input_closed,daemon=True).start()
conn=sqlite3.connect(sys.argv[1],timeout=5);writes=0
print('READY',flush=True)
try:
 while not stop.wait(.1):
  conn.execute("INSERT INTO ingest_log(document_id,action,detail) VALUES(2,'synthetic-load','unrelated background write')")
  conn.commit();writes+=1
finally:
 conn.close();print('WRITES='+str(writes),flush=True)
`
  const writer = spawn(python, ['-X', 'utf8', '-u', '-c', script, path.join(libraryPath, 'library.sqlite3')], { windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'] })
  let output = '', errors = ''
  writer.stdin.on('error', () => {})
  writer.stdout.on('data', chunk => { output += String(chunk) })
  writer.stderr.on('data', chunk => { errors += String(chunk) })
  await new Promise<void>((resolve, reject) => {
    const timer = setTimeout(() => { writer.kill(); reject(new Error('Synthetic SQLite load did not become ready')) }, 10_000)
    const data = () => { if (output.includes('READY')) { clearTimeout(timer); writer.stdout.off('data', data); resolve() } }
    writer.stdout.on('data', data)
    writer.once('error', error => { clearTimeout(timer); reject(error) })
    writer.once('exit', code => { if (!output.includes('READY')) { clearTimeout(timer); reject(new Error(`Synthetic SQLite load exited early: ${code}`)) } })
  })
  return async () => {
    writer.stdin.end()
    if (writer.exitCode === null) await Promise.race([
      new Promise<void>(resolve => writer.once('exit', () => resolve())), new Promise<void>(resolve => setTimeout(resolve, 5000)),
    ])
    if (writer.exitCode === null) writer.kill()
    expect(writer.exitCode, errors.slice(-500)).toBe(0)
    return Number(/WRITES=(\d+)/.exec(output)?.[1] || 0)
  }
}

test.beforeAll(async () => {
  await mkdir(boundary, { recursive: true })
  const largeOriginal = path.join(boundary, 'source-window.md')
  await writeFile(largeOriginal, headinglessMarkdown(1_000_000), 'utf8')
  const seeded = spawnSync(python, ['-X', 'utf8', '-c', String.raw`
import hashlib, shutil, sys
from pathlib import Path
import pymupdf
from src.db import init_library
from src.textnorm import prepare_for_index
from src.reader import link_source
library=Path(sys.argv[1]);conn,_=init_library(library)
originals=library/'storage/originals'
pdf=pymupdf.open()
for i in range(4): pdf.new_page(width=400,height=240).insert_text((30,90),'Synthetic Original Page '+str(i+1),fontsize=18)
pdf.save(originals/'original.pdf');pdf.close()
(originals/'source.md').write_text('# Original Markdown\n\n**source emphasis** and text.\n',encoding='utf-8')
large_paragraph = 'Synthetic packaged Markdown paragraph ' + 'only fixture words '*20
large_markdown = '# Synthetic worker opening\n\n' + (large_paragraph + '\n\n')*220 + '## Synthetic worker ending\n'
(originals/'source-large.md').write_text(large_markdown,encoding='utf-8')
shutil.copyfile(sys.argv[2],originals/'source-window.md')
(originals/'source.txt').write_text('Original TXT content',encoding='utf-8')
pix=pymupdf.Pixmap(pymupdf.csRGB,pymupdf.IRect(0,0,80,60),False);pix.clear_with(220)
pix.save(originals/'image.png');(originals/'photo.jpg').write_bytes(pix.tobytes('jpeg'))
markdown='# 章节一\n\n甲 **乙𠮷** &amp; 丙。\n\n## 注记\n\n用于持久标记的正文。\n'
(originals/'body.md').write_text(markdown,encoding='utf-8')
with conn:
 conn.execute("INSERT INTO documents(title,page_count,ocr_status) VALUES('桌面合成史料',3,'done')")
 conn.execute("INSERT INTO documents(title,page_count,ocr_status) VALUES('桌面合成Markdown',1,'done')")
 files={}
 for doc,name in [(1,'original.pdf'),(1,'source.md'),(1,'source-large.md'),(1,'source.txt'),(1,'image.png'),(1,'photo.jpg'),(2,'body.md'),(1,'source-window.md')]:
  p=originals/name;digest=hashlib.sha256(p.read_bytes()).hexdigest()
  fid=conn.execute('INSERT INTO files(document_id,role,file_path,file_ext,content_hash) VALUES(?,?,?,?,?)',(doc,'body' if name in ('original.pdf','body.md') else 'attachment','storage/originals/'+name,p.suffix,digest)).lastrowid
  files[name]=fid
 for doc,number,text,fid in [(1,i,'正式第'+str(i)+'页：铁路史料合成正文。\n'+('Reader synthetic text '*230)[:4000],files['original.pdf']) for i in range(1,4)]+[(2,1,markdown,files['body.md'])]:
  norm,seg=prepare_for_index(text)
  pid=conn.execute("INSERT INTO pages(document_id,page_no,source_file_id,ocr_text,ocr_text_norm,ocr_text_seg,ocr_status) VALUES(?,?,?,?,?,?,'done')",(doc,number,fid,text,norm,seg)).lastrowid
  link_source(conn,pid,fid,number+1 if doc==1 else number,basis='plan',role='body',confirmed=True)
performance_pages=[]
for i in range(1,129):
 prefix='性能第'+str(i)+'页：'
 performance_pages.append(prefix+('Reader synthetic text '*300)[:4096-len(prefix.encode('utf-8'))])
performance_source=originals/'performance.txt'
performance_source.write_text('\f'.join(performance_pages),encoding='utf-8')
with conn:
 performance_doc=conn.execute("INSERT INTO documents(title,page_count,ocr_status) VALUES('桌面性能合成文献',128,'done')").lastrowid
 performance_file=conn.execute('INSERT INTO files(document_id,role,file_path,file_ext,content_hash) VALUES(?,?,?,?,?)',(performance_doc,'body','storage/originals/performance.txt','.txt',hashlib.sha256(performance_source.read_bytes()).hexdigest())).lastrowid
 for number,text in enumerate(performance_pages,1):
  norm,seg=prepare_for_index(text)
  pid=conn.execute("INSERT INTO pages(document_id,page_no,source_file_id,ocr_text,ocr_text_norm,ocr_text_seg,ocr_status) VALUES(?,?,?,?,?,?,'done')",(performance_doc,number,performance_file,text,norm,seg)).lastrowid
  link_source(conn,pid,performance_file,number,basis='plan',role='body',confirmed=True)
with pymupdf.open() as scans:
 for i in range(3): scans.new_page(width=400,height=240).insert_text((30,90),'Aligned Scan '+str(i+1),fontsize=18)
 scans.save(originals/'aligned.pdf')
aligned_text=['OCR scan one','OCR scan two','OCR scan three']
(originals/'aligned.md').write_text('\f'.join(aligned_text),encoding='utf-8')
with conn:
 aligned_doc=conn.execute("INSERT INTO documents(title,page_count,ocr_status) VALUES('桌面页码与OCR对照',3,'done')").lastrowid
 for name,role in [('aligned.md','ocr_md'),('aligned.pdf','original')]:
  p=originals/name
  fid=conn.execute('INSERT INTO files(document_id,role,file_path,file_ext,content_hash) VALUES(?,?,?,?,?)',
   (aligned_doc,role,'storage/originals/'+name,p.suffix,hashlib.sha256(p.read_bytes()).hexdigest())).lastrowid
  if name=='aligned.md': aligned_md=fid
 for number,text in enumerate(aligned_text,1):
  norm,seg=prepare_for_index(text)
  conn.execute("INSERT INTO pages(document_id,page_no,source_file_id,ocr_text,ocr_text_norm,ocr_text_seg,ocr_status) VALUES(?,?,?,?,?,?,'done')",
   (aligned_doc,number,aligned_md,text,norm,seg))
with pymupdf.open() as scans:
 for i in range(3): scans.new_page(width=400,height=240).insert_text((30,90),'Legacy Scan '+str(i+1),fontsize=18)
 scans.save(originals/'legacy.pdf')
with conn:
 legacy_doc=conn.execute("INSERT INTO documents(title,page_count,ocr_status) VALUES('桌面旧库扫描OCR',3,'done')").lastrowid
 legacy_pdf=conn.execute('INSERT INTO files(document_id,role,file_path,file_ext,content_hash) VALUES(?,?,?,?,?)',
  (legacy_doc,'original','storage/originals/legacy.pdf','.pdf',hashlib.sha256((originals/'legacy.pdf').read_bytes()).hexdigest())).lastrowid
 for number in range(1,4):
  text='Legacy OCR page '+str(number);norm,seg=prepare_for_index(text)
  conn.execute("INSERT INTO pages(document_id,page_no,source_file_id,ocr_text,ocr_text_norm,ocr_text_seg,ocr_status,ocr_engine) VALUES(?,?,?,?,?,?,'done','legacy-synthetic-ocr')",
   (legacy_doc,number,legacy_pdf,text,norm,seg))
conn.close()
`, libraryPath, largeOriginal], { cwd: root, windowsHide: true, encoding: 'utf8', env: { ...process.env, SK_RUNTIME_DIR: path.join(boundary, 'seed-runtime') } })
  expect(seeded.status, seeded.stderr).toBe(0)
})
test.afterEach(stop)

test('packaged inline page labels, batch save and automatic Markdown scan pairing', async () => {
  test.setTimeout(180_000)
  await launch('page-labels')
  await page.locator('tr[data-row-id="4"]').dblclick()
  await page.getByRole('button', { name: '展开阅览工作区', exact: true }).click()
  await session().getByRole('button', { name: '校对', exact: true }).click()
  await expect(session().locator('.textLayer')).toContainText('Aligned Scan 1')
  await expect(session().getByRole('button', { name: /确认此页|手动选择对应页/ })).toHaveCount(0)
  const editor = session().getByLabel('正文校对编辑器', { exact: true })
  await editor.fill('页码保存时保留的未提交 OCR 草稿')
  await session().getByRole('button', { name: '目录与标记', exact: true }).click()
  await session().getByRole('tab', { name: '页码', exact: true }).click()
  await session().getByRole('button', { name: '编号操作', exact: true }).click()
  await page.getByRole('menuitem', { name: '连续编号…', exact: true }).click()
  const numbering = page.getByRole('dialog', { name: '连续编号', exact: true })
  await numbering.getByLabel('起始扫描页', { exact: true }).fill('2')
  await numbering.getByLabel('对应原书页码', { exact: true }).fill('11')
  await numbering.getByRole('button', { name: '预览编号', exact: true }).click()
  await page.screenshot({ path: path.join(boundary, 'reader-numbering-preview.png') })
  await numbering.getByRole('button', { name: '确认保存 2 页', exact: true }).click()
  await expect(editor).toHaveText('页码保存时保留的未提交 OCR 草稿')
  const scan = session().getByLabel('扫描页序号', { exact: true })
  await scan.fill('3')
  await expect(session().getByLabel('扫描页对应的原书页码', { exact: true })).toContainText('原书页 12')
  await expect(session().locator('.textLayer')).toContainText('Aligned Scan 1')
  await scan.press('Enter')
  await expect(editor).toContainText('OCR scan three')
  await expect(session().locator('.textLayer')).toContainText('Aligned Scan 3')
  await page.screenshot({ path: path.join(boundary, 'reader-page-labels-alignment.png') })
  await stop(); await launch('page-labels')
  await expect(session().locator('.textLayer')).toContainText('Aligned Scan 3')
  await expect(session().getByLabel('扫描页对应的原书页码', { exact: true })).toContainText('原书页 12')
  const labels = await page.evaluate(async () => {
    const { generation } = await window.shiliao!.libraries.snapshot()
    return window.shiliao!.reader!.request('labels-list', { generation, doc_id: 4 })
  })
  expect(labels.rows.map((row: any) => [row.scanPageNo, row.label])).toEqual([[2, '11'], [3, '12']])
})

test('packaged legacy PDF OCR follows its original without saved page links', async () => {
  test.setTimeout(90_000)
  await launch('legacy-ocr')
  await page.locator('tr[data-row-id="5"]').dblclick()
  await page.getByRole('button', { name: '展开阅览工作区', exact: true }).click()
  await session().getByRole('button', { name: '校对', exact: true }).click()
  await expect(session().locator('.textLayer')).toContainText('Legacy Scan 1')
  await expect(session().getByRole('button', { name: '手动选择对应页', exact: true })).toHaveCount(0)
  await expect(session().getByLabel('正文校对编辑器', { exact: true })).toHaveText('Legacy OCR page 1')
  await session().getByRole('button', { name: '下一页', exact: true }).click()
  await expect(session().locator('.textLayer')).toContainText('Legacy Scan 2')
  await expect(session().getByLabel('正文校对编辑器', { exact: true })).toHaveText('Legacy OCR page 2')
  await session().getByRole('button', { name: '原件', exact: true }).click()
  await session().getByLabel('只读 PDF 原件', { exact: true }).press('ArrowRight')
  await expect(session().locator('.textLayer')).toContainText('Legacy Scan 3')
  await session().getByRole('button', { name: '校对', exact: true }).click()
  await expect(session().getByLabel('正文校对编辑器', { exact: true })).toHaveText('Legacy OCR page 3')
  await expect(session().getByLabel('扫描页序号', { exact: true })).toHaveValue('3')
  await page.screenshot({ path: path.join(boundary, 'reader-legacy-ocr-alignment.png') })
})

test('packaged reader preserves drafts, manual commits, one previous version and restart recovery', async () => {
  test.setTimeout(180_000)
  await launch('drafts')
  await page.locator('tr[data-row-id="1"]').dblclick()
  await expect(session()).toBeVisible()
  await page.getByRole('button', { name: '展开阅览工作区', exact: true }).click()
  const original = await formalText()
  await session().getByRole('button', { name: '校对', exact: true }).click()
  await session().getByLabel('正文校对编辑器', { exact: true }).fill('人工逐字校对𠮷：正式保存前只在草稿。')
  await expect(session()).toContainText('草稿已保存，尚未提交正文')
  expect(await formalText()).toBe(original)
  const tabs = page.locator('.reader-dock-tab')
  await tabs.first().click({ button: 'right' })
  await page.getByRole('menuitem', { name: '复制本标签页', exact: true }).click()
  await expect(tabs).toHaveCount(2)
  await expect(session().getByLabel('正文校对编辑器', { exact: true })).toContainText('正式第1页')
  await expect(session().getByLabel('正文校对编辑器', { exact: true })).not.toContainText('人工逐字校对')
  await expect(session().getByRole('button', { name: '保存正文', exact: true })).toBeDisabled()
  await tabs.nth(1).getByRole('button', { name: /^关闭 / }).click()
  await expect(tabs).toHaveCount(1)
  await expect(session().getByLabel('正文校对编辑器', { exact: true })).toContainText('人工逐字校对')
  await session().getByRole('button', { name: '保存正文', exact: true }).click()
  await expect.poll(formalText).toBe('人工逐字校对𠮷：正式保存前只在草稿。')
  await expect(session().getByRole('button', { name: '保存正文', exact: true })).toBeDisabled()
  await session().getByRole('button', { name: '上一版本', exact: true }).click()
  await page.getByRole('dialog', { name: '上一版本', exact: true }).getByRole('button', { name: '恢复此版本', exact: true }).click()
  await expect.poll(formalText).toBe(original)
  await session().getByRole('button', { name: '正文', exact: true }).click()
  await session().getByLabel('正文源码阅读', { exact: true }).click({ button: 'right' })
  await page.getByRole('menuitem', { name: '复制引用与出处', exact: true }).click()
  await expect(session()).toContainText('引用与出处已复制')
  await expect(session().getByLabel('本地出处链接', { exact: true })).toHaveCount(0)
  const citation = await page.evaluate(async () => {
    const { generation } = await window.shiliao!.libraries.snapshot()
    return window.shiliao!.reader!.request('citation', { generation, doc_id: 1, page: 1 })
  })
  expect(clipboardHash()).toBe(createHash('sha256').update(citation.text.replace(/\r\n/g, '\n')).digest('hex'))
  await session().getByRole('button', { name: '校对', exact: true }).click()
  await session().getByLabel('正文校对编辑器', { exact: true }).fill('重启可恢复的未提交草稿𠮷')
  await expect(session()).toContainText('草稿已保存，尚未提交正文')
  await page.screenshot({ path: path.join(boundary, 'reader-edit.png') })
  await stop(); await launch('drafts', false)
  await expect(session()).toHaveCount(0)
  await page.locator('.library-welcome .recent-library').click()
  await expect(page.getByRole('button', { name: '返回侧边阅览', exact: true })).toBeVisible()
  await expect(session()).toBeVisible()
  await session().getByRole('button', { name: /^恢复 / }).first().click()
  await expect(session().getByLabel('正文校对编辑器', { exact: true })).toHaveText('重启可恢复的未提交草稿𠮷')
  expect(await formalText()).toBe(original)
  await page.screenshot({ path: path.join(boundary, 'reader-draft-recovered.png') })
})

test('packaged reader displays local formats with range isolation and preserves original bytes', async () => {
  test.setTimeout(150_000)
  const file = path.join(libraryPath, 'storage', 'originals', 'original.pdf')
  const before = createHash('sha256').update(await readFile(file)).digest('hex')
  await launch('formats')
  if (!await session().count()) await page.locator('tr[data-row-id="1"]').dblclick()
  await source().click(); await chooseSource('original.pdf')
  await expect(session().locator('.textLayer')).toContainText('Synthetic Original Page 2')
  await page.waitForLoadState('networkidle')
  const reloadedResources: string[] = []
  const observe = (request: { url(): string }) => { if (request.url().includes('/source-resource/')) reloadedResources.push(request.url()) }
  page.on('request', observe)
  const wrote = spawnSync(python, ['-X', 'utf8', '-c', "import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute(\"INSERT INTO ingest_log(document_id,action,detail) VALUES(2,'synthetic-progress','unrelated background write')\"); c.commit(); c.close()", path.join(libraryPath, 'library.sqlite3')], { windowsHide: true, encoding: 'utf8' })
  expect(wrote.status, 'Unrelated synthetic SQLite write must complete').toBe(0)
  await page.waitForTimeout(4500)
  page.off('request', observe)
  await expect(session().locator('.textLayer')).toContainText('Synthetic Original Page 2')
  expect(reloadedResources, 'Unrelated writes must not reload the selected PDF').toEqual([])
  const resource = await page.evaluate(async () => {
    const { generation } = await window.shiliao!.libraries.snapshot()
    const rows = await window.shiliao!.catalogue.sources!(generation, [1])
    const url = rows.rows.find(row => row.format === '.pdf')!.url
    const result = await fetch(url, { headers: { Range: 'bytes=0-15' } })
    return { status: result.status, range: result.headers.get('Content-Range'), size: (await result.arrayBuffer()).byteLength }
  })
  expect(resource.status).toBe(206); expect(resource.size).toBe(16); expect(resource.range).toMatch(/^bytes 0-15\//)
  await session().getByLabel('只读 PDF 原件', { exact: true }).press('ArrowRight')
  await expect(session().locator('.textLayer')).toContainText('Synthetic Original Page 3')
  await expect(session().getByLabel('扫描页序号', { exact: true })).toHaveValue('1')
  await chooseSource('source.md'); await expect(session().locator('.reader-markdown-preview')).toContainText('source emphasis')
  await chooseSource('source-large.md')
  const sourcePane = session().locator('.reader-source-pane')
  await expect(sourcePane.getByRole('button', { name: 'Markdown 源码', exact: true })).toHaveAttribute('aria-pressed', 'true')
  await expect(sourcePane.locator('.cm-content')).toContainText('Synthetic worker opening')
  await expect(sourcePane.locator('.reader-markdown-preview')).toHaveCount(0)
  const workerStarted = page.waitForEvent('worker', {
    predicate: worker => /^app:\/\/renderer\/.*readerMarkdown\.worker/.test(worker.url()),
    timeout: 15_000,
  })
  await sourcePane.getByRole('button', { name: '排版预览', exact: true }).click()
  const markdownWorker = await workerStarted
  await expect(sourcePane.locator('.reader-markdown-preview h1')).toHaveText('Synthetic worker opening')
  await expect(sourcePane.locator('.reader-markdown-preview h2')).toHaveCount(0)
  await findInMarkdown(sourcePane, 'Synthetic worker ending')
  await chooseSource('source.txt'); await expect(session().locator('.reader-text-kernel:visible')).toContainText('Original TXT content')
  await expect(sourcePane.locator('.reader-markdown-preview')).toHaveCount(0)
  await expect.poll(() => page.workers().includes(markdownWorker)).toBe(false)
  await chooseSource('image.png'); await expect(session().locator('.reader-image-kernel img')).toBeVisible()
  await expect(session().getByLabel('原件物理页', { exact: true })).toHaveValue('1')
  await chooseSource('photo.jpg'); await expect(session().locator('.reader-image-kernel img')).toBeVisible()
  await page.screenshot({ path: path.join(boundary, 'reader-formats.png') })
  await session().getByRole('button', { name: '正文', exact: true }).click()
  await session().getByRole('button', { name: '校对', exact: true }).click()
  await expect(page.locator('.reader-dock-tab')).toHaveCount(1)
  await expect(session().getByLabel('正文校对编辑器', { exact: true })).toContainText('正式第1页')
  await expect(session().locator('.textLayer')).toContainText('Synthetic Original Page 2')
  await session().getByLabel('只读 PDF 原件', { exact: true }).press('ArrowRight')
  await expect(session().getByLabel('正文校对编辑器', { exact: true })).toContainText('正式第2页')
  await expect(session().locator('.textLayer')).toContainText('Synthetic Original Page 3')
  expect(createHash('sha256').update(await readFile(file)).digest('hex')).toBe(before)
})

test('packaged long headingless Markdown original restores its source position after restart', async () => {
  test.setTimeout(150_000)
  await launch('markdown-window')
  await page.locator('tr[data-row-id="1"]').dblclick()
  await page.getByRole('button', { name: '展开阅览工作区', exact: true }).click()
  await source().click()
  await chooseSource('source-window.md')
  const sourcePane = () => session().locator('.reader-source-pane')
  const preview = () => sourcePane().locator('.reader-markdown-preview')
  await expect(sourcePane().locator('.cm-content')).toContainText(markdownStart)
  await sourcePane().getByRole('button', { name: '排版预览', exact: true }).click()
  await expect(preview().getByText(markdownStart, { exact: false }).first()).toBeInViewport({ timeout: 25_000 })
  await expect(preview().getByText(markdownTarget, { exact: true })).toHaveCount(0)
  await findInMarkdown(sourcePane(), markdownTarget)
  await expect(session().getByLabel('原件物理页', { exact: true })).toHaveValue('1')

  await stop()
  await launch('markdown-window')
  await expect(preview().getByText(markdownTarget, { exact: true })).toBeInViewport({ timeout: 30_000 })
  await expect(preview().getByText(markdownStart, { exact: false })).toHaveCount(0)
  await expect(session().getByLabel('原件物理页', { exact: true })).toHaveValue('1')
  await page.screenshot({ path: path.join(boundary, 'reader-markdown-restored.png') })
})

test('GUI-READ-039 packaged proofreading keeps its PDF visible while dragging and follows mapped pages', async ({}, testInfo) => {
  test.setTimeout(150_000)
  await launch('proof-resize')
  const { version } = await page.evaluate(() => window.shiliao!.host.bootstrap())
  const sourceVersion = /__version__\s*=\s*["']([^"']+)["']/.exec(await readFile(path.join(root, 'src/version.py'), 'utf8'))?.[1]
  expect(version).toBe(sourceVersion)
  await page.locator('tr[data-row-id="1"]').dblclick()
  await page.getByRole('button', { name: '展开阅览工作区', exact: true }).click()
  const original = await formalText()
  const requests: { method: string; range?: string }[] = []
  page.on('request', request => {
    if (request.url().includes('/source-resource/')) requests.push({ method: request.method(), range: request.headers()['range'] })
  })
  await session().getByRole('button', { name: '校对', exact: true }).click()
  const sourceInfo = session().getByRole('button', { name: '原件信息', exact: true })
  const sourceDetails = session().getByRole('region', { name: '原件页与文件名', exact: true })
  const canvas = session().locator('.reader-pdf-kernel canvas')
  await expect(sourceInfo).toHaveAttribute('aria-expanded', 'false')
  await expect(sourceDetails).not.toBeVisible()
  await expect(canvas).toBeVisible()
  const initialCanvas = await canvas.elementHandle()
  await page.screenshot({ path: path.join(boundary, 'reader-source-info-collapsed.png') })
  await sourceInfo.click()
  await expect(sourceDetails).toContainText('原件页 2 ·')
  await page.screenshot({ path: path.join(boundary, 'reader-source-info-expanded.png') })
  await sourceInfo.press('Space')
  await expect(sourceDetails).not.toBeVisible()
  expect(await canvas.evaluate((element, initial) => element === initial, initialCanvas)).toBe(true)
  await verifyProofPdfResize(page, session(), testInfo, {
    firstPdf: 'Synthetic Original Page 2', nextPdf: 'Synthetic Original Page 3',
    nextOcr: '正式第2页', nextPhysical: 3,
  }, () => requests)
  expect(await formalText()).toBe(original)
})

test('packaged rapid navigation reaches the latest page and records warm rendering latency', async () => {
  test.setTimeout(150_000)
  await launch('performance')
  await page.locator('tr[data-row-id="3"]').dblclick()
  await expect(session()).toBeVisible()
  await session().getByRole('button', { name: '正文', exact: true }).click()
  const expandReader = page.getByRole('button', { name: '展开阅览工作区', exact: true })
  if (await expandReader.count()) await expandReader.click()
  await expect(session().locator('.cm-content')).toContainText('性能第1页：')
  await page.evaluate(() => document.fonts.ready)
  const warmTargets = Array.from({ length: 20 }, (_, index) => 4 + index * 3)
  const warm = []
  for (const target of warmTargets) warm.push(await measureNavigation(target))
  const cached = []
  for (let index = 0; index < 20; index++) cached.push(await measureNavigation(index % 2 ? 61 : 58))
  const rapid = await page.evaluate(async () => {
    const pane = [...document.querySelectorAll<HTMLElement>('.reader-session')].reverse().find(element => element.getBoundingClientRect().width > 0)!
    const input = pane.querySelector<HTMLInputElement>('input[aria-label="扫描页序号"]')!
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!
    const targets = [...Array.from({ length: 21 }, (_, index) => 2 + index * 3), 64]
    let lastTrigger = 0
    for (const target of targets) {
      lastTrigger = performance.now()
      setter.call(input, String(target)); input.dispatchEvent(new Event('input', { bubbles: true })); input.dispatchEvent(new Event('change', { bubbles: true }))
      if (target !== 64) await new Promise(resolve => setTimeout(resolve, 100))
    }
    await new Promise<void>((resolve, reject) => {
      const check = () => {
        const content = pane.querySelector<HTMLElement>('.reader-main-content')!
        if (performance.now() - lastTrigger > 10_000) { reject(new Error('10Hz navigation never reached the final page')); return }
        if (input.value !== '64' || pane.getAttribute('aria-busy') === 'true' || getComputedStyle(content).visibility === 'hidden' || !pane.querySelector('.cm-content')?.textContent?.includes('性能第64页：')) { requestAnimationFrame(check); return }
        requestAnimationFrame(() => requestAnimationFrame(() => resolve()))
      }
      requestAnimationFrame(check)
    })
    return { targets, finalPage: 64, finalLatencyMs: performance.now() - lastTrigger, visibility: document.visibilityState }
  })
  await page.waitForTimeout(400)
  await expect(session().locator('.cm-content')).toContainText('性能第64页：')
  await page.screenshot({ path: path.join(boundary, 'reader-rapid-navigation.png') })
  const underLoad = []
  const stopSqlLoad = await startSqlLoad()
  let backgroundWrites = 0
  try {
    // The host's synthetic task exercises real task events/polling without OCR,
    // network calls or any supplier/model credentials.
    await page.evaluate(() => window.shiliao!.tasks.start())
    for (const target of Array.from({ length: 20 }, (_, index) => 68 + index * 3)) {
      underLoad.push(await measureNavigation(target))
      await page.waitForTimeout(75)
    }
  } finally {
    try {
      backgroundWrites = await stopSqlLoad()
    } finally {
      await page.evaluate(() => window.shiliao!.tasks.cancel()).catch(() => {})
    }
  }
  expect(backgroundWrites).toBeGreaterThan(10)
  const summarise = (values: Array<{ durationMs: number }>) => {
    const sorted = values.map(value => value.durationMs).sort((a, b) => a - b)
    return { samples: values, p95Ms: sorted[Math.ceil(sorted.length * .95) - 1], medianMs: (sorted[9]! + sorted[10]!) / 2 }
  }
  const report = { method: 'Renderer performance.now from actual page input/change to matching visible CodeMirror text plus two requestAnimationFrame callbacks; excludes Playwright transport overhead',
    targetBytes: 4096, warm: summarise(warm), cache: summarise(cached), loaded: summarise(underLoad), rapid,
    load: { sqliteIntervalMs: 100, backgroundWrites, taskEventsAndTwoSecondPolling: true, modelsOrNetwork: false },
    warmSelection: 'First visits separated by three pages to avoid adjacent-page prefetch', cacheSelection: 'Repeated visits to the two most recent warm targets within the 30-second freshness window' }
  await writeFile(path.join(boundary, 'warm-rendering.json'), JSON.stringify(report, null, 2))
  expect(await page.evaluate(() => document.querySelector('.reader-main-content')!.getBoundingClientRect().height)).toBeGreaterThan(48)
  await page.screenshot({ path: path.join(boundary, 'reader-background-load.png') })
})

test('packaged context marks deduplicate, cancel notes and recover a draft removal', async () => {
  test.setTimeout(180_000)
  await launch('context-marks')
  await page.locator('tr[data-row-id="2"]').dblclick()
  await page.getByRole('button', { name: '展开阅览工作区', exact: true }).click()
  const preview = session().getByLabel('Markdown 排版预览', { exact: true })
  const marks = () => page.evaluate(async () => {
    const { generation } = await window.shiliao!.libraries.snapshot()
    return window.shiliao!.reader!.request('annotations-list', { generation, doc_id: 2, page: 1 })
  })
  for (let repeat = 0; repeat < 2; repeat++) {
    await selectMarkdownEndpoints(preview, '乙𠮷', '乙𠮷')
    await preview.getByText('乙𠮷', { exact: true }).click({ button: 'right' })
    await page.getByRole('menuitem', { name: /^高亮/ }).click()
  }
  expect((await marks()).total).toBe(1)
  await page.evaluate(() => document.getSelection()?.removeAllRanges())
  await preview.locator('[data-reader-annotation]').first().click({ button: 'right' })
  await page.screenshot({ path: path.join(boundary, 'reader-context-cancel.png') })
  await page.getByRole('menuitem', { name: '取消高亮', exact: true }).click()
  await expect.poll(async () => (await marks()).total).toBe(0)

  await selectMarkdownEndpoints(preview, '乙𠮷', '乙𠮷')
  await preview.getByText('乙𠮷', { exact: true }).click({ button: 'right' })
  await page.getByRole('menuitem', { name: /^备注/ }).click()
  const note = page.getByRole('dialog', { name: '添加备注', exact: true })
  await note.getByLabel('所选文字备注', { exact: true }).fill('合成备注取消检查')
  await note.getByRole('button', { name: '添加备注', exact: true }).click()
  await expect.poll(async () => (await marks()).total).toBe(1)
  await preview.locator('[data-reader-annotation]').first().click({ button: 'right' })
  await page.getByRole('menuitem', { name: '删除备注', exact: true }).click()
  await expect.poll(async () => (await marks()).total).toBe(1)
  await page.getByRole('button', { name: '确认取消标记与备注', exact: true }).click()
  await expect.poll(async () => (await marks()).total).toBe(0)

  await selectMarkdownEndpoints(preview, '乙𠮷', '乙𠮷')
  await preview.getByText('乙𠮷', { exact: true }).click({ button: 'right' })
  await page.getByRole('menuitem', { name: /^高亮/ }).click()
  await expect.poll(async () => (await marks()).total).toBe(1)
  await session().getByRole('button', { name: '校对', exact: true }).click()
  const editor = session().getByLabel('正文校对编辑器', { exact: true })
  await editor.press('Control+End')
  await editor.pressSequentially('合成校对补字')
  await session().locator('.reader-text-context .reader-annotation-highlight').first().click({ button: 'right' })
  await page.getByRole('menuitem', { name: '取消高亮', exact: true }).click()
  await expect(session().locator('.reader-text-context .reader-annotation-highlight')).toHaveCount(0)
  await expect.poll(async () => (await marks()).total).toBe(1)
  await expect(session()).toContainText('草稿已保存，尚未提交正文')
  await stop(); await launch('context-marks')
  await session().getByRole('button', { name: /^恢复 / }).first().click()
  await expect(session().getByLabel('正文校对编辑器', { exact: true })).toContainText('合成校对补字')
  await expect(session().locator('.reader-text-context .reader-annotation-highlight')).toHaveCount(0)
  await session().getByRole('button', { name: '保存正文', exact: true }).click()
  await expect.poll(async () => (await marks()).total).toBe(0)
  await page.screenshot({ path: path.join(boundary, 'reader-context-draft-removal.png') })
})

test('packaged single-page labels stay unsaved until the save button is clicked', async () => {
  test.setTimeout(120_000)
  await launch('explicit-label-save')
  await page.evaluate(async () => {
    const { generation } = await window.shiliao!.libraries.snapshot()
    await window.shiliao!.reader!.request('labels-set', { generation, doc_id: 4, scan_page_no: 1, label: '9' })
  })
  await page.locator('tr[data-row-id="4"]').dblclick()
  await page.getByRole('button', { name: '展开阅览工作区', exact: true }).click()
  await session().getByRole('button', { name: '目录与标记', exact: true }).click()
  await session().getByRole('tab', { name: '页码', exact: true }).click()
  const savedLabel = (scanPageNo = 1) => page.evaluate(async (scanPageNo) => {
    const { generation } = await window.shiliao!.libraries.snapshot()
    const response = await window.shiliao!.reader!.request('labels-list', { generation, doc_id: 4, scan_page_no: scanPageNo })
    return response.rows[0]?.label as string ?? ''
  }, scanPageNo)
  const field = session().getByLabel('原书页码', { exact: true })
  await expect(field).toHaveValue('9')
  await field.fill('10')
  await field.press('Enter')
  await session().getByRole('tab', { name: '书签', exact: true }).click()
  await session().getByRole('tab', { name: '页码', exact: true }).click()
  await expect(session().locator('.reader-current-status')).toHaveText('未保存')
  expect(await savedLabel()).toBe('9')
  await session().getByRole('button', { name: '下一页', exact: true }).click()
  await expect(session().getByLabel('扫描页序号', { exact: true })).toHaveValue('2')
  await expect(field).toHaveValue(await savedLabel(2))
  await session().getByRole('button', { name: '上一页', exact: true }).click()
  await expect(field).toHaveValue('9')
  await expect(session().locator('.reader-current-status')).toHaveText('已保存')
  await expect(session().getByRole('button', { name: '保存当前页码', exact: true })).toBeDisabled()
  expect(await savedLabel()).toBe('9')
  await page.screenshot({ path: path.join(boundary, 'reader-page-label-navigation-reset.png') })
  await field.fill('10')
  await page.screenshot({ path: path.join(boundary, 'reader-page-label-unsaved.png') })
  await session().getByRole('button', { name: '保存当前页码', exact: true }).click()
  await expect.poll(savedLabel).toBe('10')
  await expect(session().locator('.reader-current-status')).toHaveText('已保存')
  await expect(session().getByRole('button', { name: '保存当前页码', exact: true })).toBeDisabled()
  await page.screenshot({ path: path.join(boundary, 'reader-page-label-explicit-save.png') })
  await stop(); await launch('explicit-label-save')
  expect(await savedLabel()).toBe('10')
})
