import { chromium, expect, test, type Browser, type Page } from '@playwright/test'
import { spawn, spawnSync, type ChildProcess } from 'node:child_process'
import { access, mkdir, writeFile } from 'node:fs/promises'
import { createServer } from 'node:net'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { desktopAppArgs } from './desktop-import-helpers'

const root=path.resolve(fileURLToPath(new URL('../../',import.meta.url)))
const work=path.join(root,'.tmp','library-management-e2e-'+Date.now()+'-'+process.pid)
const executable=process.env.SK_ELECTRON_EXECUTABLE
const python=process.env.SK_TEST_PYTHON||process.env.SK_PYTHON||path.join(root,'.venv','Scripts','python.exe')
let browser:Browser|undefined, child:ChildProcess|undefined, page:Page|undefined
let locationLink = ''
let launchEnvironment: NodeJS.ProcessEnv

async function portNumber(){
  const server=createServer()
  await new Promise<void>(resolve=>server.listen(0,'127.0.0.1',resolve))
  const result=(server.address() as {port:number}).port
  await new Promise<void>(resolve=>server.close(()=>resolve()))
  return result
}

async function launch(name='合成验收库', restart=false){
  if(!executable)throw new Error('SK_ELECTRON_EXECUTABLE must name the complete test package')
  await access(executable)
  await mkdir(work,{recursive:true})
  const port=await portNumber()
  const environment:NodeJS.ProcessEnv={...process.env,SK_RUNTIME_DIR:path.join(work,'runtime'),
    SK_ZOTERO_BRIDGE_DIR:path.join(work,'synthetic-bridge'),SK_ELECTRON_USER_DATA:path.join(work,'profile-'+name),SK_ELECTRON_TEST:'1',SK_ELECTRON_DEMO:'0',
    SK_ELECTRON_TEST_ROOT:work,SK_ELECTRON_TEST_PORT:String(port),PYTHONUTF8:'1',
    NO_PROXY:'127.0.0.1,localhost',no_proxy:'127.0.0.1,localhost'}
  delete environment.ELECTRON_RUN_AS_NODE
  delete environment.SK_PYTHON
  delete environment.SK_STARTUP_LIBRARY
  const target=path.join(work,name)
  if (!restart) {
    const setup=spawnSync(python,['-B','-m','src.cli','init',target],{cwd:root,env:environment,encoding:'utf8',windowsHide:true})
    expect(setup.status,setup.stderr).toBe(0)
  }
  if (name === '排序恢复合成库' && !restart) {
    const seeded = spawnSync(python, ['-B','-X','utf8','-c',`
from pathlib import Path
import sys
from src import db
conn = db.connect(Path(sys.argv[1])/db.LIB_DB_NAME)
with conn:
    conn.execute("DROP INDEX idx_pages_eligible")
    for i in range(1, 104):
        conn.execute("INSERT INTO documents(id,title) VALUES(?,?)",(i,f'合成资料{i:03}'))
        for page in range(1, 1 + (3 if i==103 else 1)):
            conn.execute("INSERT INTO pages(document_id,page_no,ocr_status,ocr_text) VALUES(?,?,?,?)",
                         (i,page,'pending' if i%2 else 'done','　' if i==102 else '合成正文'))
conn.close()
`, target], {cwd:root,env:environment,encoding:'utf8',windowsHide:true})
    expect(seeded.status,seeded.stderr).toBe(0)
    await mkdir(environment.SK_ELECTRON_USER_DATA!, {recursive:true})
    await writeFile(path.join(environment.SK_ELECTRON_USER_DATA!,'workspace-layout.v1.json'),
      JSON.stringify({layout:null,preferences:{version:1,sortKey:'ocr',descending:true,pageSize:100}}))
  }
  if(name==='旧索引合成库'){
    const seeded=spawnSync(python,['-B','-X','utf8','-c',`
from pathlib import Path
import sys
from src import db, repo, editions
conn = db.connect(Path(sys.argv[1])/db.LIB_DB_NAME)
with conn:
    doc = repo.create_document(conn,"旧期刊")
    editions.new_manual(conn,doc,"采用版",[{"text":"本館旧报"}])
    conn.execute("UPDATE pages SET ocr_text_norm=ocr_text, ocr_text_seg=ocr_text")
    conn.execute("DROP INDEX idx_pages_meta")
    conn.execute("DROP INDEX idx_pages_legacy_seg")
conn.close()
`,target],{cwd:root,env:environment,encoding:'utf8',windowsHide:true})
    expect(seeded.status,seeded.stderr).toBe(0)
  }
  const args = [...desktopAppArgs(), '--library', target]
  if (name === '出处合成库') {
    const made = spawnSync(python, ['-B','-X','utf8','-c',`
from pathlib import Path
import sys
from src import db, repo, editions, reader, location_uri
conn=db.connect(Path(sys.argv[1])/db.LIB_DB_NAME)
with conn:
    doc=repo.create_document(conn,'合成出处')
    editions.new_manual(conn,doc,'采用版',[{'text':'第一页合成资料'},{'text':'第二页原文证据'}])
    identity=reader.identity(conn,doc)['pages'][1]
    print(location_uri.build_location_uri(dict(identity,docId=doc)))
conn.close()
`,target], { cwd:root, env:environment, encoding:'utf8', windowsHide:true })
    expect(made.status,made.stderr).toBe(0)
    locationLink = made.stdout.trim()
    expect(locationLink).toMatch(/^shiliao:loc\//)
    args.push('--locate', locationLink)
  }
  launchEnvironment = environment
  child=spawn(executable,args,{cwd:root,env:environment,windowsHide:true})
  for(let n=0;n<140;n++){
    if(child.exitCode!==null)throw new Error('Packaged app exited during startup')
    try{browser=await chromium.connectOverCDP('http://127.0.0.1:'+port,{timeout:900});break}
    catch{await new Promise(resolve=>setTimeout(resolve,100))}
  }
  if(!browser)throw new Error('Packaged app did not open the isolated test port')
  for(let n=0;n<140;n++){
    page=browser.contexts().flatMap(c=>c.pages()).find(p=>p.url().startsWith('app://renderer/index.html'))
    if(page)break
    await new Promise(resolve=>setTimeout(resolve,100))
  }
  if(!page)throw new Error('Packaged renderer did not start')
  await page.waitForLoadState('domcontentloaded')
  await expect(page.getByText('Electron 已连接',{exact:true})).toBeVisible({timeout:20000})
  await page.setViewportSize({width:1440,height:920})
  return page
}

test.afterEach(async({}, info)=>{
  if (page && !page.isClosed() && info.status !== info.expectedStatus) {
    await page.screenshot({path:info.outputPath('library-failure.png'),animations:'disabled'}).catch(()=>{})
  }
  await closeDesktop()
})

async function closeDesktop(){
  if(page&&!page.isClosed())await page.evaluate(()=>window.shiliao?.host.quitForTest?.()).catch(()=>{})
  if(child&&child.exitCode===null){
    const proc=child
    await Promise.race([new Promise<void>(resolve=>proc.once('exit',()=>resolve())),
      new Promise(resolve=>setTimeout(resolve,4000))])
    if(proc.exitCode===null)proc.kill()
  }
  await browser?.close().catch(()=>{})
  page=undefined;browser=undefined;child=undefined
}

test('restores adopted OCR, page and vector sorts on the first catalogue read after restart', async ({}, info) => {
  const name = '排序恢复合成库'
  let renderer = await launch(name)
  async function verify(label:string, first:number) {
    await expect(renderer.locator('tr[data-row-id]')).toHaveCount(100, {timeout:20000})
    await expect(renderer.getByTestId('catalogue-scroll')).toHaveAttribute('aria-busy','false')
    await expect(renderer.locator('th[aria-sort="descending"]')).toHaveText(label)
    await expect(renderer.locator('tr[data-row-id]').first()).toHaveAttribute('data-row-id', String(first))
    await expect(renderer.locator('.pagination')).toContainText('1–100 / 103 部')
    await expect(renderer.getByText(/请求超时|未能读取全目/)).toHaveCount(0)
  }
  await verify('OCR', 2)
  await renderer.screenshot({path:info.outputPath('restored-ocr.png'),animations:'disabled'})
  for (const [label, first] of [['页数',103], ['向量化',102]] as const) {
    const button = renderer.getByRole('button',{name:label,exact:true})
    await button.click()
    await expect(renderer.locator('th[aria-sort="ascending"]')).toHaveText(label)
    await button.click()
    await verify(label, first)
    await expect.poll(async () => (await renderer.evaluate(() => window.shiliao!.workspace.load())).values?.preferences)
      .toMatchObject({sortKey:label === '页数' ? 'pages' : 'vector',descending:true,pageSize:100})
    await closeDesktop()
    renderer = await launch(name, true)
    await verify(label, first)
  }
})

test('packaged app creates a topic, saves and searches a version, and verifies a snapshot',async({},info)=>{
  test.setTimeout(90000)
  const renderer=await launch()
  const capture=async(name:string)=>{
    await renderer.mouse.move(0,0)
    await renderer.evaluate(()=>document.fonts.ready.then(()=>undefined))
    const overflow=await renderer.evaluate(()=>Array.from(document.querySelectorAll(
      'html, .main-area, .library-management, [data-slot="card"], [role="alertdialog"], [role="dialog"]',
    )).filter(el=>el.scrollWidth>el.clientWidth+1).map(el=>el.className))
    expect(overflow).toEqual([])
    await renderer.screenshot({path:info.outputPath(name+'.png'),animations:'disabled'})
  }
  const initial=await renderer.evaluate(()=>window.shiliao!.libraries.snapshot())
  expect(initial.schema_version).toBe(19)
  await expect(renderer.getByRole('tab',{name:'向量检索'})).toBeVisible()
  await renderer.getByRole('button',{name:'新建条目',exact:true}).click()
  await renderer.getByRole('textbox',{name:'题名',exact:true}).fill('合成档案题录')
  await renderer.getByRole('textbox',{name:'档号',exact:true}).fill('0006')
  await capture('library-manual-entry')
  await renderer.getByRole('button',{name:'保存题录',exact:true}).click()
  await expect(renderer.getByRole('row').filter({hasText:'合成档案题录'})).toBeVisible()
  await renderer.getByRole('row').filter({hasText:'合成档案题录'}).dblclick()
  await renderer.getByLabel('正文',{exact:true}).fill('关税档案 关税档案')
  await capture('library-manual-draft')
  await renderer.getByRole('button',{name:'保存手录版',exact:true}).click()
  await expect(renderer.getByRole('textbox',{name:'版本正文'})).toHaveValue('关税档案 关税档案')
  await expect(renderer.getByText('手录正文已保存',{exact:true})).toBeVisible()
  await capture('library-manual-version')
  await renderer.keyboard.press('Escape')
  await expect(renderer.getByRole('dialog',{name:'合成档案题录'})).toBeHidden()
  const result=await renderer.evaluate(async()=>{
    const client=window.shiliao!, g=(await client.libraries.snapshot()).generation
    return client.catalogue.query(g,{keyword:'关税',keywordField:'fulltext',keywordOp:'contains',
      conditions:[],pubFrom:'',pubTo:'',isbn:'',docType:'',tag:'',timeFrom:'',timeTo:'',
      confirmedOnly:false,textSource:'manual'},null,0,50,'occurrences',true)
  })
  expect(result.rows[0].versionHits).toMatchObject([{hitPages:1,count:2}])
  await renderer.getByRole('button',{name:'库管理',exact:true}).click()
  await capture('library-native')
  await renderer.getByRole('tab',{name:'编目与导出',exact:true}).click()
  await expect(renderer.getByRole('button',{name:'著录字段',exact:true})).toBeVisible()
  await renderer.getByRole('tab',{name:'体检与备份',exact:true}).click()
  const deepCheck=renderer.getByRole('button',{name:'深度体检',exact:true})
  await deepCheck.click()
  const warning=renderer.getByRole('alert').filter({hasText:'发现需要核对的提醒'})
  await expect(warning.getByRole('listitem')).toHaveText(['没有完整库快照'])
  await renderer.getByRole('button',{name:'创建完整快照',exact:true}).click()
  await expect(renderer.getByText('快照已创建并验证',{exact:true})).toBeVisible()
  await deepCheck.click()
  await expect(renderer.getByText('体检通过',{exact:true})).toBeVisible()
  await expect(warning).toHaveCount(0)
  await renderer.getByRole('button',{name:'展开列表',exact:true}).click()
  await renderer.getByRole('button',{name:'验证',exact:true}).click()
  await expect(renderer.getByText('快照可恢复',{exact:true})).toBeVisible()
  await renderer.setViewportSize({width:800,height:768})
  await renderer.getByText('快照可恢复',{exact:true}).scrollIntoViewIfNeeded()
  await capture('library-native-snapshot-narrow')
  await renderer.getByRole('button',{name:'恢复',exact:true}).click()
  const restore=renderer.getByRole('alertdialog',{name:'从完整快照恢复',exact:true})
  await expect(restore).toContainText('.zip')
  await expect(restore.getByRole('button',{name:'核对影响'})).toBeDisabled()
  await capture('library-native-restore')
  await restore.getByRole('button',{name:'关闭'}).click()
  await expect(restore).toBeHidden()
  await renderer.getByRole('tab',{name:'迁移与归档',exact:true}).click()
  await renderer.getByRole('button',{name:'归档并删除资料库',exact:true}).click()
  const archive=renderer.getByRole('alertdialog',{name:'归档并删除资料库'})
  await expect(archive).toContainText('合成验收库')
  await expect(archive.getByRole('button',{name:'核对影响'})).toBeDisabled()
  await capture('library-native-archive')
  await renderer.keyboard.press('Escape')
  await expect(archive).toBeHidden()
  expect((await renderer.evaluate(()=>window.shiliao!.libraries.snapshot())).generation).toBe(initial.generation)
})

test('packaged legacy indexes can be inspected, supplemented and rebuilt on the same library',async({},info)=>{
  const renderer=await launch('旧索引合成库')
  const button=(name:string)=>renderer.getByRole('button',{name,exact:true})
  await button('库管理').click()
  await expect(renderer.getByText(/该库缺少大库索引/)).toBeVisible()
  await button('创建完整快照').click()
  await expect(renderer.getByText('快照已创建并验证',{exact:true})).toBeVisible()
  await button('检查索引').click()
  await expect(renderer.getByText('2 项',{exact:true})).toBeVisible()
  const dialog=renderer.getByRole('alertdialog')
  for(const command of ['补建大库索引','重建全文索引']){
    await button(command).click()
    await expect(dialog).toContainText('旧索引合成库')
    await dialog.getByRole('checkbox').click()
    await button('确认'+command).click()
    await expect(dialog).toBeHidden()
    await expect(renderer.getByText(command==='补建大库索引'?/已补建 2 项/:/全文索引已重建并校验/)).toBeVisible()
  }
  await expect(renderer.getByText(/大库索引齐全/)).toBeVisible()
  await button('校验全文索引').click()
  await expect(renderer.getByText('全文索引与分词内容一致。')).toBeVisible()
  await renderer.screenshot({path:info.outputPath('indexes-updated.png'),animations:'disabled'})
  expect((await renderer.evaluate(()=>window.shiliao!.libraries.snapshot())).warnings).toEqual([])
  await button('全目').click()
  await renderer.getByLabel('全文检索式').fill('本馆')
  await renderer.getByLabel('全文检索式').press('Enter')
  await expect(renderer.locator('.search-results-summary')).toContainText('1 部文献')
})

test('packaged catalogue fills missing data from a workbook and browses fonds without duplicates', async ({}, info) => {
  const renderer = await launch('批量编目合成库')
  const button = (name: string) => renderer.getByRole('button',{name, exact:true})
  const workbook = path.join(work, '合成目录.xlsx')
  const data = path.join(work, '清单.jsonl')
  const made = spawnSync(python, ['-X', 'utf8', '-B', '-c', `
from openpyxl import Workbook
import sys
book = Workbook()
book.active.append(["题名","档号","全宗","案卷","目录"])
book.active.append(["合成河道公文","005","水务档案","河运","日常"])
book.active.append(["两种名称","006","其他档案","卷二","目录一"])
book.save(sys.argv[1])
`, workbook], {cwd: root, windowsHide: true, encoding: 'utf8'})
  expect(made.status, made.stderr).toBe(0)
  await writeFile(data, '{"题名":"合成河道公文","档号":"005","全宗":"水务档案"}\n{"题名":"档名冲突","档号":"006","全宗":"其他档案"}\n')
  await renderer.evaluate(paths => window.shiliao!.host.registerPathsForTest!(paths,'file'), [workbook, data])
  await button('库管理').click()
  await button('估算备份空间').click()
  await expect(renderer.getByText(/按压缩前体积估算/)).toBeVisible()
  await renderer.getByRole('tab', {name:'编目与导出'}).click()
  await button('选择目录表').click()
  await button('比对并预览').click()
  await expect(button('冲突 1')).toBeVisible()
  await button('写入 1 条').click()
  await button('确认写入').click()
  await expect(renderer.getByText(/已写入 1 条题录/)).toBeVisible()
  await button('浏览档案目录').click()
  for (const name of [/全宗 · 水务档案/, /目录 · 日常/, /案卷 · 河运/, /005 · 合成河道公文/]) {
    await renderer.getByRole('button', {name}).click()
  }
  await expect(renderer.getByText('仅有题录，尚未登记原件。')).toBeVisible()
  await renderer.screenshot({ path: info.outputPath('catalogue-desktop.png'), animations:'disabled' })
})

test('entry time survives editing, filters by its own year and keeps the publication year', async () => {
  const renderer = await launch('时间筛选合成库')
  const button = (name:string) => renderer.getByRole('button',{name,exact:true})
  await button('新建条目').click()
  const dialog = renderer.getByRole('dialog')
  await dialog.getByLabel('题名',{exact:true}).fill('江南合成档案')
  await dialog.getByLabel('出版年',{exact:true}).fill('2009')
  await dialog.getByLabel('条目时间',{exact:true}).fill('1935-07-01')
  await button('保存题录').click()
  const row = renderer.locator('tr[data-row-id="1"]')
  await expect(row).toContainText('1935-07-01')
  await expect(row).toContainText('2009')
  await button('其他筛选').click()
  await renderer.getByLabel('条目时间起',{exact:true}).fill('1936')
  await button('检索').click()
  await expect(row).toHaveCount(0)
  await renderer.getByLabel('条目时间起',{exact:true}).fill('1935')
  await renderer.getByLabel('条目时间止',{exact:true}).fill('1935')
  await button('检索').click()
  await expect(row).toContainText('江南合成档案')
  await row.click({button:'right'})
  await renderer.getByRole('menuitem',{name:'编辑题录',exact:true}).click()
  await expect(dialog.getByLabel('条目时间',{exact:true})).toHaveValue('1935-07-01')
  await expect(dialog.getByLabel('出版年',{exact:true})).toHaveValue('2009')
  await renderer.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await renderer.getByRole('tab',{name:'向量检索'}).click()
  const inherited = renderer.getByRole('button',{name:'条目时间：1935–1935'})
  await expect(inherited).toBeVisible()
  await inherited.click()
  await expect(inherited).toHaveCount(0)
  await renderer.getByRole('tab',{name:'普通检索'}).click()
  await expect(renderer.getByLabel('条目时间起',{exact:true})).toHaveValue('1935')
  await expect(renderer.getByLabel('条目时间止',{exact:true})).toHaveValue('1935')
})

test('desktop location opens once at startup and on a second invocation outside catalogue', async () => {
  const renderer = await launch('出处合成库')
  const tabs = renderer.locator('.reader-dock-title').filter({hasText:'合成出处'})
  const body = renderer.locator('.reader-session:visible .cm-content')
  await expect(body).toContainText('第二页原文证据')
  await expect(tabs).toHaveCount(1)
  await renderer.getByRole('button',{name:'库管理',exact:true}).click()
  await expect(renderer.getByRole('tab',{name:'体检与备份'})).toBeVisible()
  const wake = spawn(executable!, [...desktopAppArgs(), '--locate', locationLink], {
    cwd:root, env:launchEnvironment, windowsHide:true,
  })
  const code = await new Promise<number|null>((resolve,reject) => {
    wake.once('error',reject)
    wake.once('exit',resolve)
  })
  expect(code).toBe(0)
  await expect(renderer.getByLabel('全文检索式')).toBeVisible()
  await expect(renderer.getByRole('dialog', {name:'定位出处'})).toHaveCount(0)
  await expect(body).toContainText('第二页原文证据')
  await expect(tabs).toHaveCount(2)
  await renderer.getByRole('button',{name:'设置',exact:true}).click()
  await renderer.getByRole('button',{name:'全目',exact:true}).click()
  await expect(tabs).toHaveCount(2)
  expect(await renderer.evaluate(()=>window.shiliao!.host.consumePendingLocate!())).toBeNull()
  const open = renderer.getByRole('button',{name:'定位出处',exact:true})
  await open.click()
  const dialog = renderer.getByRole('dialog',{name:'定位出处'})
  const input = dialog.getByLabel('出处链接')
  const target = JSON.parse(Buffer.from(locationLink.split('/')[1]!, 'base64url').toString('utf8'))
  const uri = (changes: Record<string,unknown>) =>
    'shiliao:loc/' + Buffer.from(JSON.stringify({...target, ...changes})).toString('base64url')
  for (const [link, message] of [
    [uri({libraryUuid:'another-library'}), '属于其他资料库'],
    [uri({ranges:[{start:20,end:-1}]}), '原文范围无效'],
  ] as const) {
    await input.fill(link)
    await dialog.getByRole('button',{name:'打开并定位'}).click()
    await expect(dialog.getByRole('alert')).toContainText(message)
    await expect(tabs).toHaveCount(2)
  }
  await input.fill(locationLink)
  await dialog.getByRole('button',{name:'打开并定位'}).click()
  await expect(dialog).toHaveCount(0)
  await expect(tabs).toHaveCount(3)
  await expect(body).toContainText('第二页原文证据')
})
