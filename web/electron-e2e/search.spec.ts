import { chromium, expect, test, type Browser, type Page } from '@playwright/test'
import { spawn, spawnSync, type ChildProcess } from 'node:child_process'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { createHash } from 'node:crypto'
import { createServer } from 'node:net'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { emptyQuery } from '../src/domain/catalogue'

const root = fileURLToPath(new URL('../../', import.meta.url))
const boundary = path.join(root, '.tmp', `search-desktop-${Date.now()}-${process.pid}`)
const library = path.join(boundary, 'library')
const executable = process.env.SK_ELECTRON_EXECUTABLE
let browser: Browser | undefined, child: ChildProcess | undefined, page: Page
let originalHash=''
let sourceVersion: string

test.beforeAll(async () => {
  const source = await readFile(path.join(root, 'src', 'version.py'), 'utf8')
  const version = /^__version__\s*=\s*["']([^"']+)["']/m.exec(source)?.[1]
  if (!version) throw new Error('Missing application version in src/version.py')
  sourceVersion = version
  if (!executable) throw new Error('SK_ELECTRON_EXECUTABLE must name the new complete build')
  await mkdir(boundary, { recursive: true })
  const fixture = `
import sys
import hashlib
from pathlib import Path
from src import repo
from src.db import init_library
from src.textnorm import prepare_for_index
conn,_=init_library(sys.argv[1])
newline=chr(10)
h2=(newline+newline).join(['# 第一章','交通交通。','## 第二节','交通与银行同段。','## 第三节','交通另段。','银行另段。',*(['长文合成段落。'*16]*1200),'# 第四章','交通交通交通。'])
for title,texts in [('合成上海铁路资料',['上海 铁路建设 铁路沿线','上海 银行记录',*['上海 铁路档案 第'+str(n)+'页' for n in range(3,16)]]),('合成南京铁路记录',['南京 铁路建设']),('合成南京教育记录',['南京 教育记录']),('合成复合词辨析',['经济发展','工作计划','计划经济发展','计划与经济分散','計劃經濟制度','计划经济体制改革']),('合成长页性能资料',[('长页合成原文用于查询和排序性能核对。'*4000)+'上海 目标位置']*4),('合成国家与城市',['中华人民共和国在北京','中华 北京经济','中华人民共和国在南京','北京与世界','中華人民共和國在北京','中华人民共和国AND北京']),('合成H2长篇Markdown',[h2]),('合成H2分散条件',['交通'+newline+newline+'银行','交通第二页。']),('合成连续命中测试',['# 连续章节'+newline+newline+(newline+newline).join('延安合成正文第'+str(number)+'段。' for number in range(260))])]:
    doc=repo.create_document(conn,title)
    conn.execute('UPDATE documents SET author=?,pub_year=? WHERE id=?',('合成作者','1937',doc))
    source=None
    if title in {'合成H2长篇Markdown','合成连续命中测试'}:
        path=Path(sys.argv[1])/'storage/originals'/('h2-native.md' if doc==7 else 'continuous-native.md')
        path.write_text(texts[0],encoding='utf-8')
        source=conn.execute('INSERT INTO files(document_id,role,file_path,file_ext,content_hash) VALUES(?,?,?,?,?)',(doc,'body',path.relative_to(Path(sys.argv[1])).as_posix(),'.md',hashlib.sha256(path.read_bytes()).hexdigest())).lastrowid
    for number,text in enumerate(texts,1):
        repo.ensure_page_placeholder(conn,doc,number,source)
        norm,seg=prepare_for_index(text)
        conn.execute("UPDATE pages SET ocr_text=?,ocr_text_norm=?,ocr_text_seg=?,ocr_status='done' WHERE document_id=? AND page_no=?",(text,norm,seg,doc,number))
conn.execute("INSERT INTO page_times(document_id,scan_page_no,year_int,confidence,source) VALUES(1,1,1937,'confirmed','manual')")
conn.execute("INSERT INTO page_times(document_id,scan_page_no,year_int,confidence,source) VALUES(2,1,1940,'pending','manual')")
conn.execute("INSERT INTO page_labels(document_id,scan_page_no,book_page_label) VALUES(1,3,'甲三')")
conn.commit()
conn.close()
`
  const seeded = spawnSync(path.join(root, '.venv', 'Scripts', 'python.exe'), ['-c', fixture, library], {
    cwd: root, windowsHide: true, encoding: 'utf8', env: { ...process.env, PYTHONUTF8: '1' },
  })
  expect(seeded.status, seeded.stderr).toBe(0)
  originalHash=createHash('sha256').update(await readFile(path.join(library,'storage/originals/h2-native.md'))).digest('hex')
  const server = createServer()
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  const port = (server.address() as { port: number }).port
  await new Promise<void>(resolve => server.close(() => resolve()))
  const env: NodeJS.ProcessEnv = { ...process.env, SK_ELECTRON_DEMO: '0',
    SK_ELECTRON_USER_DATA: path.join(boundary, 'user'), SK_RUNTIME_DIR: path.join(boundary, 'runtime'),
    SK_ELECTRON_TEST: '1', SK_ELECTRON_TEST_ROOT: boundary, SK_ELECTRON_TEST_PORT: String(port),
    NO_PROXY: '127.0.0.1,localhost', no_proxy: '127.0.0.1,localhost' }
  delete env.SK_PYTHON; delete env.SK_STARTUP_LIBRARY; delete env.ELECTRON_RUN_AS_NODE
  child = spawn(executable, ['--library', library], { cwd: path.join(root, 'web'), env, windowsHide: true })
  for (let attempt = 0; attempt < 120; attempt++) {
    if (child.exitCode !== null) throw new Error(`Application exited before startup: ${child.exitCode}`)
    try { browser = await chromium.connectOverCDP(`http://127.0.0.1:${port}`, { timeout: 1000 }); break } catch {}
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  if (!browser) throw new Error('Application did not expose its isolated test connection')
  for (let attempt = 0; attempt < 120; attempt++) {
    const candidate = browser.contexts().flatMap(context => context.pages()).find(value => value.url().startsWith('app://renderer/index.html'))
    if (candidate) { page = candidate; break }
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  if (!page) throw new Error('Renderer was not created')
  await expect(page.getByText('Electron 已连接', { exact: true })).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('tr[data-row-id="1"]')).toBeVisible({ timeout: 30_000 })
})

test('packaged long-page search and table sorting record visible result latency', async () => {
  test.setTimeout(120_000)
  const closeDock=page.getByRole('button',{name:'收起工作区',exact:true})
  if (await closeDock.count()) await closeDock.click()
  const input=page.getByLabel('全文检索式')
  const finish=async () => {
    await expect(page.locator('tbody tr')).toHaveCount(2)
    await expect(page.getByTestId('catalogue-scroll')).toHaveAttribute('aria-busy','false')
    await page.evaluate(()=>new Promise<void>(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve()))))
    return page.evaluate(()=>performance.now())
  }
  const start=await page.evaluate(()=>performance.now())
  await input.fill('上海');await input.press('Enter')
  const queryMs=(await finish())-start
  await expect(page.locator('tr[data-row-id="5"] .hit-total')).toHaveText('4')
  await expect(page.locator('tr[data-row-id="5"] .hit-snippet')).toContainText('上海')
  const sortMs=[]
  for(let index=0;index<6;index++) {
    const began=await page.evaluate(()=>performance.now())
    await page.getByRole('button',{name:'命中页数',exact:true}).click()
    sortMs.push((await finish())-began)
  }
  expect(queryMs).toBeLessThan(2000)
  expect(Math.max(...sortMs)).toBeLessThan(2000)
  await writeFile(path.join(boundary,'performance.json'),JSON.stringify({syntheticOnly:true,warmRuntime:true,
    originalCharactersPerLongPage:'长页合成原文用于查询和排序性能核对。'.length*4000+'上海 目标位置'.length,measurement:'Renderer event through settled visible table and two animation frames; includes automation overhead',queryMs,sortSamplesMs:sortMs},null,2))
  await page.screenshot({path:path.join(boundary,'long-page-table-alpha11.png')})
})

test.afterAll(async () => {
  const running = child
  if (page && !page.isClosed()) await page.evaluate(() => window.shiliao!.host.quitForTest!()).catch(() => {})
  if (running && running.exitCode === null) await Promise.race([
    new Promise<void>(resolve => running.once('exit', () => resolve())),
    new Promise<void>(resolve => setTimeout(resolve, 5000)),
  ])
  await browser?.close().catch(() => {})
  if (running?.exitCode === null) running.kill()
})

test('packaged table sorting, complete Chinese terms and lazy hit pages use the real backend', async () => {
  test.setTimeout(120_000)
  const host = await page.evaluate(() => window.shiliao!.host.bootstrap())
  expect(host.version).toBe(sourceVersion)
  await page.getByRole('combobox', { name: '主检索匹配方式' }).click()
  await expect(page.getByRole('option')).toHaveText(['包含', '等于', '以…开头', '不包含'])
  await page.keyboard.press('Escape')
  const input = page.getByLabel('全文检索式')
  await input.fill('铁路 AND (上海 OR 南京)'); await input.press('Enter')
  const groups = page.locator('tbody tr')
  const first = page.locator('tr[data-row-id="1"]')
  await expect(groups).toHaveCount(2)
  await expect(first.locator('.hit-total')).toHaveText('14')
  await expect(first.locator('mark').first()).toHaveText('上海')
  const checked = first.getByRole('checkbox')
  await checked.check()
  await page.getByRole('button', { name:'命中页数', exact:true }).click()
  await expect(page.locator('th[aria-sort="descending"]')).toContainText('命中页数')
  await expect(checked).toBeChecked()
  await input.fill('(铁路 OR)'); await input.press('Enter')
  await expect(page.getByRole('alert')).toBeVisible()
  await expect(input).toHaveAttribute('aria-invalid', 'true')
  await expect(checked).toBeChecked()
  await expect(groups).toHaveCount(2)
  await input.fill('铁路 AND (上海 OR 南京)')
  await page.getByRole('button', { name: '其他筛选', exact: true }).click()
  await page.getByLabel('仅已确认时间标注', { exact: true }).check()
  await input.press('Enter')
  await expect(groups).toHaveCount(1)
  await expect(groups.first()).toHaveAttribute('data-row-id', '1')
  await expect(checked).not.toBeChecked()
  const result = await page.evaluate(async query => {
    const { generation } = await window.shiliao!.libraries.snapshot()
    return window.shiliao!.catalogue.page(generation, 1, 1, query)
  }, { ...emptyQuery(), keyword: '铁路 AND (上海 OR 南京)' })
  expect(result.segments.filter(part => part.hit).map(part => part.text)).toEqual(['上海', '铁路', '铁路'])
  await page.getByLabel('仅已确认时间标注', { exact: true }).uncheck()
  await input.press('Enter')
  await expect(first.locator('.hit-total')).toHaveText('14')
  await first.getByRole('button', { name: '打开扫描 1', exact: true }).click()
  const dock = page.getByRole('region', { name: '文献命中导航', exact: true })
  await expect(dock).toContainText('本书 14 个命中页')
  await dock.getByRole('button', { name: '展开命中段落列表', exact: true }).click()
  await expect(dock.getByLabel('章节与段落命中')).toHaveAttribute('data-loaded','14')
  await expect(dock.getByRole('button',{name:'页码列表',exact:true})).toHaveCount(0)
  await expect(dock.locator('.hit-section-button')).toHaveCount(14)
  await expect(dock.getByRole('button',{name:/定位扫描 15未分章命中段落/})).toContainText('上海')
  await expect(dock.getByRole('alert')).toHaveCount(0)
  await dock.getByRole('button', { name:/定位原书 甲三 · 扫描 3未分章命中段落/ }).click()
  await expect(dock).toContainText('当前 2 / 14')
  await expect(page.getByLabel('扫描页序号', { exact: true })).toHaveValue('3')
  const geometry = await page.locator('.reader-hit-layout').evaluate(element => {
    const navigation = element.querySelector('.reader-search-dock')!.getBoundingClientRect()
    const content = element.querySelector('.reader-main-content')!.getBoundingClientRect()
    return { noOverlap: navigation.right <= content.left + 1 || navigation.bottom <= content.top + 1 }
  })
  expect(geometry.noOverlap).toBe(true)
  await input.fill('教育'); await input.press('Enter')
  await expect(groups).toHaveCount(1)
  await expect(groups.first()).toHaveAttribute('data-row-id', '3')
  await expect(dock).toContainText('本书 14 个命中页')
  await expect(dock).toContainText('铁路 AND (上海 OR 南京)')
  await dock.getByRole('button', { name:/定位扫描 1未分章命中段落/ }).click()
  await expect(dock).toContainText('当前 1 / 14')
  await expect(page.getByLabel('扫描页序号', { exact: true })).toHaveValue('1')
  await input.fill('计划经济'); await input.press('Enter')
  await expect(groups).toHaveCount(1)
  await expect(groups.first()).toHaveAttribute('data-row-id','4')
  await expect(groups.first().locator('.hit-total')).toHaveText('3')
  await expect(groups.first().locator('.hit-pages button')).toHaveText(['p.3*','p.5*','p.6*'])
  await groups.first().getByRole('button',{name:'打开扫描 3',exact:true}).click()
  await expect(dock).toContainText('本书 3 个命中页')
  await input.fill('中华人民共和国AND北京');await input.press('Enter')
  await expect(groups).toHaveCount(1)
  await expect(groups.first()).toHaveAttribute('data-row-id','6')
  await expect(groups.first().locator('.hit-pages button')).toHaveText(['p.1*','p.5*','p.6*'])
  await expect(page.locator('#search-syntax-hint')).toHaveCount(0)
  await input.fill('中华人民共和国')
  await page.getByRole('button',{name:'添加条件',exact:true}).click()
  await page.getByLabel('第 2 行全文关键词').fill('北京')
  await input.press('Enter')
  await expect(groups).toHaveCount(1)
  await expect(groups.first()).toHaveAttribute('data-row-id','6')
  await expect(groups.first().locator('.hit-pages button')).toHaveText(['p.1*','p.5*','p.6*'])
  await page.screenshot({ path: path.join(boundary, 'search-alpha11.png') })
  await writeFile(path.join(boundary, 'summary.json'), JSON.stringify({ version: host.version, realBackend: true,
    tableDocumentIds: [1, 2], confirmedDocumentIds: [1], invalidQueryPreservedSelection: true,
    hitCountSortPreservedSelection:true, continuousSectionPagesBeyondInitial:14, completeChineseTermPages:[3,5,6],
    dockedNavigationNoOverlap:true, oldTabKeptQuerySnapshot:true,compactAndPages:[1,5,6],conditionRowsMatchInline:true,syntaxHintRemoved:true }, null, 2))
  console.log(`Search synthetic evidence: ${boundary}`)
})

test('packaged H2 counts sort globally and locate long Markdown paragraphs without inventing pages',async()=>{
  test.setTimeout(120_000)
  const clear=page.getByRole('button',{name:'清空条件',exact:true});if(await clear.count())await clear.click()
  const input=page.getByLabel('全文检索式')
  await input.fill('交通');await input.press('Enter')
  const rows=page.locator('tbody tr')
  await expect(rows).toHaveCount(2)
  await expect(page.locator('tr[data-row-id="7"] .hit-total')).toHaveText('1')
  await expect(page.locator('tr[data-row-id="8"] .hit-total')).toHaveText('2')
  await expect(page.locator('tr[data-row-id="7"] .occurrence-total')).toHaveText('7')
  await expect(page.locator('tr[data-row-id="8"] .occurrence-total')).toHaveText('2')
  await page.getByRole('button',{name:'命中次数',exact:true}).click()
  await expect(rows.first()).toHaveAttribute('data-row-id','7')
  await page.locator('tr[data-row-id="7"] .title-cell').dblclick()
  const pane=page.locator('.reader-session:visible').last(),dock=pane.getByRole('region',{name:'文献命中导航',exact:true})
  await expect(dock).toContainText('7 次关键词出现')
  await expect(dock.getByLabel('章节与段落命中')).toHaveAttribute('data-total','4')
  await dock.getByRole('button',{name:/第四章命中段落$/}).click()
  await expect(pane.locator('.reader-text-context .cm-content')).toContainText('交通交通交通。')
  await dock.getByRole('button',{name:'下一处词次',exact:true}).click()
  await expect(dock.getByLabel('段内逐处定位')).toContainText('本段 2 / 3 次')
  await expect(pane.getByLabel('扫描页序号',{exact:true})).toHaveValue('1')
  await page.screenshot({path:path.join(boundary,'h2-long-markdown.png')})
  await input.fill('交通AND银行')
  await page.getByRole('combobox',{name:'全文匹配范围',exact:true}).click()
  await page.getByRole('option',{name:'同段落',exact:true}).click()
  await input.press('Enter')
  await expect(rows).toHaveCount(1)
  await expect(rows.first()).toHaveAttribute('data-row-id','7')
  await expect(rows.first().locator('.occurrence-total')).toHaveText('2')
  await expect(rows.first().locator('.hit-snippet')).toContainText('交通与银行同段')
  await rows.first().getByRole('button',{name:'打开扫描 1',exact:true}).click()
  await dock.getByRole('button',{name:'展开命中段落列表',exact:true}).click()
  await expect(dock.getByLabel('章节与段落命中')).toHaveAttribute('data-total','1')
  await expect(dock.getByLabel('章节与段落命中')).toContainText('第一章 › 第二节')
  expect(createHash('sha256').update(await readFile(path.join(library,'storage/originals/h2-native.md'))).digest('hex')).toBe(originalHash)
  await writeFile(path.join(boundary,'h2-summary.json'),JSON.stringify({version:sourceVersion,realBackend:true,physicalPages:{7:1,8:2},occurrenceCounts:{7:7,8:2},occurrenceOrder:[7,8],paragraphResultIds:[7],paragraphOccurrences:2,longMarkdownChapterLocated:true,adjacentOccurrencesNavigated:true,originalUnchanged:true},null,2))
  await page.screenshot({path:path.join(boundary,'h2-paragraph-scope.png')})
})

test('packaged compact navigation opens from double click and continuously exposes all sections',async()=>{
  test.setTimeout(120_000)
  const clear=page.getByRole('button',{name:'清空条件',exact:true});if(await clear.count())await clear.click()
  const input=page.getByLabel('全文检索式');await input.fill('延安');await input.press('Enter')
  const row=page.locator('tbody tr');await expect(row).toHaveCount(1)
  await expect(row.locator('.occurrence-total')).toHaveText('260')
  await row.locator('.title-cell').dblclick()
  await page.getByRole('button',{name:'展开阅览工作区',exact:true}).click()
  const pane=page.locator('.reader-session:visible').last(),dock=pane.getByRole('region',{name:'文献命中导航',exact:true})
  const list=dock.getByLabel('章节与段落命中')
  await expect(list).toHaveAttribute('data-loaded','260')
  await expect(list).toHaveAttribute('data-total','260')
  await expect(dock.getByRole('button',{name:'页码列表',exact:true})).toHaveCount(0)
  await expect(list.locator('footer')).toHaveCount(0)
  expect(await list.innerText()).not.toContain('扫描 1')
  expect(await list.locator('.hit-section-button').count()).toBeLessThan(60)
  const typography=await list.locator('.hit-section-button').first().evaluate(element=>({font:getComputedStyle(element).fontSize,line:getComputedStyle(element).lineHeight,weight:getComputedStyle(element).fontWeight}))
  expect(typography).toEqual({font:'12px',line:'18px',weight:'400'})
  await list.evaluate(element=>{element.scrollTop=element.scrollHeight})
  const last=list.locator('.hit-section-button').filter({hasText:'第259段'})
  await expect(last).toBeVisible();await last.click()
  await expect(pane.locator('.reader-text-context .reader-search-hit').last()).toBeInViewport()
  await expect(pane.getByLabel('扫描页序号',{exact:true})).toHaveValue('1')
  const color=await pane.locator('.reader-text-context .reader-search-hit').first().evaluate(element=>getComputedStyle(element).backgroundColor)
  await list.hover();await page.mouse.wheel(0,100_000)
  const boundaryState=await pane.evaluate(element=>({top:element.getBoundingClientRect().top,toolbar:element.querySelector('.reader-toolbar')!.getBoundingClientRect().top,scroll:(element as HTMLElement).scrollTop}))
  expect(boundaryState.scroll).toBe(0);expect(boundaryState.toolbar).toBeGreaterThanOrEqual(boundaryState.top-1)
  await dock.getByRole('button',{name:'隐藏检索导航',exact:true}).click()
  await expect(dock).toBeHidden()
  await pane.getByRole('button',{name:'显示检索导航',exact:true}).click()
  await expect(list).toHaveAttribute('data-loaded','260')
  await expect(list.locator('.hit-section-button').filter({hasText:'第259段'})).toBeVisible()
  await page.screenshot({path:path.join(boundary,'compact-navigation.png')})
  await writeFile(path.join(boundary,'compact-summary.json'),JSON.stringify({version:sourceVersion,realBackend:true,doubleClickNavigation:true,loadedSections:260,physicalPages:1,virtualized:true,noGroupPagination:true,pageListRemoved:true,typography,searchHighlightColor:color,boundary:boundaryState,hideRestoredList:true},null,2))
})
