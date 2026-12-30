import{chromium,expect,test,type Browser,type Page}from'@playwright/test'
import path from'node:path';import{spawn,spawnSync,type ChildProcess}from'node:child_process';import{mkdir,readFile,writeFile,readdir}from'node:fs/promises';import{fileURLToPath}from'node:url'
import{createServer}from'node:http'
import { desktopExecutable, desktopAppArgs, expandImportSettings, selectImportValue } from './desktop-import-helpers'
import type { ImportAssignment, ImportPlan, TaskSnapshot } from '../electron/contracts'
const web=fileURLToPath(new URL('../',import.meta.url)),root=path.resolve(web,'..'),boundary=path.join(root,'.tmp',`web2-${Date.now()}`),exe=desktopExecutable();let browser:Browser|undefined,child:ChildProcess|undefined,page:Page
async function launch(name: string, cpu = false) {
  const user = path.join(boundary, name + '-settings')
  await mkdir(user, {recursive:true})
  const probe = createServer()
  await new Promise<void>(resolve => probe.listen(0,'127.0.0.1',resolve))
  const port = (probe.address() as {port:number}).port
  await new Promise<void>((resolve,reject) => probe.close(error => error ? reject(error) : resolve()))
  child = spawn(exe, desktopAppArgs(), { cwd:web, windowsHide:true, env: {
    ...process.env, SK_ELECTRON_DEMO:'0', SK_ELECTRON_USER_DATA:user, SK_RUNTIME_DIR:path.join(user,'runtime'),
    SK_ZOTERO_BRIDGE_DIR:path.join(user,'synthetic-bridge'), SK_ELECTRON_TEST:'1', SK_ELECTRON_TEST_ROOT:boundary,
    SK_ELECTRON_TEST_PORT:String(port), ...(cpu?cpuEnv():{}),
  }})
  for (let i=0; i<120; i++) {
    if (child.exitCode !== null) throw new Error('Electron exited before connecting')
    try { browser = await chromium.connectOverCDP('http://127.0.0.1:' + port); break }
    catch { await new Promise(resolve => setTimeout(resolve,100)) }
  }
  if (!browser) throw new Error('Electron launch failed')
  for (let i=0; i<120; i++) {
    const renderer = browser.contexts()[0].pages().find(value=>value.url().startsWith('app://renderer/index.html'))
    if (renderer) {
      page = renderer
      await page.waitForLoadState('domcontentloaded')
      await expect(page.getByText('Electron 已连接')).toBeVisible()
      return page
    }
    await new Promise(resolve=>setTimeout(resolve,100))
  }
  throw new Error('Electron renderer missing')
}
async function stop() {
  const running = child
  if (page && !page.isClosed()) await page.evaluate(()=>window.shiliao?.host.quitForTest?.()).catch(()=>{})
  await browser?.close().catch(()=>{})
  browser = undefined
  if (running && running.exitCode === null) {
    await Promise.race([new Promise<void>(resolve=>running.once('exit',()=>resolve())),
      new Promise(resolve=>setTimeout(resolve,3000))])
    if (running.exitCode === null) running.kill()
  }
  child = undefined
}
async function create(name:string){await page.evaluate(async(boundary)=>window.shiliao!.host.registerPathsForTest!([boundary],'parent'),boundary);await page.getByRole('button',{name:'新建资料库',exact:true}).click();await page.getByLabel('资料库名称').fill(name);await page.getByRole('button',{name:'创建并打开',exact:true}).click();await expect(page.getByRole('heading',{name:'全目',exact:true})).toBeVisible();await page.getByRole('button',{name:'文献管理',exact:true}).click();return path.join(boundary,name)}
async function authorizeImport(){await expect(page.locator('.import-business-settings .remote-consent input')).toHaveCount(0)}
async function doneImport(){await expect.poll(async()=>{const p=await page.evaluate(()=>window.shiliao!.tasks.snapshot());return p.kind==='ingest'&&['done','partial','cancelled','failed'].includes(p.state)?p.state:'active'},{timeout:90_000}).toBe('done')}
async function preflight(paths:string[],kind:'file'|'source-directory'='file'){await page.evaluate(async({paths,kind})=>window.shiliao!.host.registerPathsForTest!(paths,kind),{paths,kind});await page.getByRole('button',{name:kind==='file'?'选择文件…':'选择目录…',exact:true}).click();await page.getByRole('button',{name:/^(开始|刷新)预检$/}).click();await expect(page.locator('.import-plan table')).toBeVisible();await expect(page.locator('.import-estimate-summary')).not.toContainText('—')}
async function nativeDrop(files:string[]){const cdp=await page.context().newCDPSession(page),box=(await page.locator('.document-import-list .source-picker').boundingBox())!,drop={x:box.x+box.width/2,y:box.y+box.height/2,data:{items:[],files,dragOperationsMask:1}};try{await cdp.send('Input.dispatchDragEvent',{type:'dragEnter',...drop});await cdp.send('Input.dispatchDragEvent',{type:'dragOver',...drop});await cdp.send('Input.dispatchDragEvent',{type:'drop',...drop})}finally{await cdp.detach()}}

// Current desktop submits directly. Retain the separate plan/estimate/start
// contract tests via the same constrained preload API used by older clients.
async function compatiblePlan(paths: string[], directory = false): Promise<ImportPlan> {
  const task = await page.evaluate(async ({paths, directory}) => {
    const { host, libraries, imports } = window.shiliao!
    const grants = await host.registerPathsForTest!(paths, directory ? 'source-directory' : 'file')
    const { generation } = await libraries.snapshot()
    return imports.preflight(grants.map(row => row.id), generation, undefined, directory ? 'single_doc' : 'by_file')
  }, {paths, directory})
  const completed = await completedTask(task)
  return completed.result!.plan
}

async function completedTask(task: TaskSnapshot) {
  const snapshot = () => page.evaluate(id => window.shiliao!.tasks.snapshot(id), task.task_id!)
  await expect.poll(async () => (await snapshot()).state, { timeout: 30000 }).toBe('done')
  return snapshot()
}

async function startPlan(plan: ImportPlan, assignments: ImportAssignment[], engine: 'store' | 'text' = 'text') {
  return completedTask(await page.evaluate(({plan, assignments, engine}) =>
    window.shiliao!.imports.start(plan.id, plan.generation, assignments, engine),
  {plan, assignments, engine}))
}

async function importFiles(paths: string[]) {
  await page.evaluate(values => window.shiliao!.host.registerPathsForTest!(values, 'file'), paths)
  await page.getByRole('button', { name: '导入文件', exact: true }).click()
  await expect(page.getByText('已加入 ' + paths.length + ' 篇', { exact: false })).toBeVisible({ timeout: 30000 })
  await expect.poll(() => page.evaluate(async () =>
    (await window.shiliao!.tasks.list!()).rows.filter(row => row.kind === 'ingest' && row.state === 'done').length
  ), {timeout: 60000}).toBe(paths.length)
}

const python=path.join(root,'.venv','Scripts','python.exe')

test('R3 source-only import, row actions, genuine metadata and confirmed recoverable deletion',async()=>{
 test.setTimeout(120_000);await launch('r3-actions');const library=await create('R3全目功能合成库')
 await page.getByLabel('是否进行OCR',{exact:true}).uncheck()
 const source=path.join(boundary,'R3合成.pdf');const made=spawnSync(python,['-c',"import pymupdf,sys;d=pymupdf.open();[d.new_page().insert_text((30,40),'Synthetic '+str(n)) for n in range(3)];d.save(sys.argv[1]);d.close()",source],{windowsHide:true,encoding:'utf8'});expect(made.status,made.stderr).toBe(0);const original=await readFile(source)
 const plan=await compatiblePlan([source])
 let dialogs=0
 page.on('dialog',()=>dialogs++)
 const receipt=await startPlan(plan,plan.units.map(({id,title})=>({id,title})), 'store')
 expect(receipt.result?.files_in).toBe(1)
 expect(dialogs).toBe(0)
 expect((await page.evaluate(()=>window.shiliao!.libraries.snapshot())).counts.pending_ocr_pages).toBe(3)
 await page.getByRole('button',{name:'全目',exact:true}).click()
 await page.locator('tr[data-row-id="1"]').click({button:'right'})
 const menu = page.getByRole('menu',{name:'文献操作'})
 for (const name of ['OCR 处理','正文版本与原件','编辑题录','修改元数据','引用 / Zotero','删除','查看源文件','打开阅览'])
   await expect(menu.getByRole('menuitem', {name, exact:true})).toBeVisible()
 await page.getByRole('menuitem',{name:'修改元数据',exact:true}).click();await page.getByLabel('元数据题名',{exact:true}).fill('R3已修改题名');await page.getByLabel('元数据责任者',{exact:true}).fill('合成作者');await page.getByRole('button',{name:'保存元数据',exact:true}).click();await expect.poll(async()=>({open:await page.getByRole('dialog',{name:'修改元数据',exact:true}).count(),error:await page.locator('.catalogue-action-dialog [role=alert]').allTextContents()})).toEqual({open:0,error:[]});await expect(page.locator('tr[data-row-id="1"]')).toContainText('R3已修改题名')
 await page.locator('tr[data-row-id="1"]').click({button:'right'})
 await page.getByRole('menuitem',{name:'查看源文件',exact:true}).click()
 const resource = await page.evaluate(async () => {
   const { generation } = await window.shiliao!.libraries.snapshot()
   return (await window.shiliao!.catalogue.sources!(generation,[1],0)).rows[0]!.url
 })
 expect(resource).toMatch(/^app:\/\/renderer\/source-resource\//)
 expect(await page.evaluate(async(url)=>{const response=await fetch(url!);return{status:response.status,type:response.headers.get('content-type'),size:(await response.arrayBuffer()).byteLength}},resource)).toEqual({status:200,type:'application/pdf',size:original.byteLength})
 await page.getByRole('button',{name:'打开原件',exact:true}).click()
 await page.getByLabel('关闭条目操作').click()
 await expect(page.locator('.reader-pdf-kernel canvas').first()).toBeVisible()
 await page.screenshot({path:path.join(boundary,'r3-source-metadata.png')})
 await page.locator('tr[data-row-id="1"] [role="checkbox"]').check();await page.getByLabel('批量操作').getByRole('button',{name:'删除',exact:true}).click();await expect(page.getByRole('button',{name:'确认删除库记录',exact:true})).toBeDisabled();await page.getByRole('checkbox',{name:/已核对上述固定目标/}).check();await page.getByRole('button',{name:'确认删除库记录',exact:true}).click();await expect(page.locator('tr[data-row-id="1"]')).toHaveCount(0)
 const check=spawnSync(python,['-c',"import sqlite3,sys,pathlib;root=pathlib.Path(sys.argv[1]);snap=next((root/'backups').glob('before-confirmed-delete-*.sqlite3'));c=sqlite3.connect(snap);assert c.execute('SELECT title FROM documents').fetchone()[0]=='R3已修改题名';c.close();assert any((root/'storage').rglob('*.pdf'))",library],{windowsHide:true,encoding:'utf8'});expect(check.status,check.stderr).toBe(0);expect(await readFile(source)).toEqual(original)
})

test('legacy profiles migrate to paused services and authorised TOML imports retain compatibility',async()=>{
 const user=path.join(boundary,'legacy-toml-settings'),runtime=path.join(user,'runtime');await mkdir(runtime,{recursive:true})
 const common={python,device:'cpu',timeout:120,dim:512,max_tokens:512,batch_size:16,concurrency:1,chunk_pages:50,chunk_mb:100,render_dpi:300}
 const old={id:'legacy-gui',name:'旧 GUI 配置',workers:1,local_instances:1,vectorize:false,vision:{...common,adapter:'ppocr',model:'ppocr',cache_dir:path.join(root,'.paddlex-cache')},embedding:{...common,adapter:'fastembed',model:'BAAI/bge-small-zh-v1.5',cache_dir:path.join(root,'.embed-cache')}}
 const original=JSON.stringify([old]);await writeFile(path.join(runtime,'processing-profiles.v1.json'),original,'utf8')
 await launch('legacy-toml');await create('旧配置迁移验收')
 const listed=await page.evaluate(()=>window.shiliao!.modelServices!.list())
 const migrated=listed.services.filter(service=>(service.legacy as {profile_id?:string}|undefined)?.profile_id==='legacy-gui')
 expect(migrated).toHaveLength(2);expect(migrated.every(service=>service.paused===true&&service.read_only===true&&!service.enabled)).toBe(true)
 await page.getByRole('button',{name:'设置',exact:true}).click();await expect(page.getByRole('heading',{name:'设置',exact:true})).toBeVisible()
 await expect(page.locator('.service-feedback [role="alert"]')).toHaveCount(0)
 await expect(page.getByRole('button',{name:'导入配置',exact:true})).toHaveCount(0);await expect(page.getByRole('dialog')).toHaveCount(0)
 const config=path.join(boundary,'local-ready.toml'),originalToml=await readFile(path.join(root,'tests','fixtures','model-profiles','model-config-local-ready.toml'),'utf8');await writeFile(config,originalToml,'utf8')
 await page.evaluate(async(config)=>window.shiliao!.host.registerPathsForTest!([config],'model-config'),config)
 const compatibilityImport=await page.evaluate(()=>window.shiliao!.modelServices!.importConfig());expect(compatibilityImport?.services).toHaveLength(2)
 await page.getByRole('button',{name:'刷新',exact:true}).click()
 const imported=await page.evaluate(()=>window.shiliao!.modelServices!.list())
 const ready=imported.services.filter(service=>(service.legacy as {profile_id?:string}|undefined)?.profile_id==='local-ready')
 expect(ready).toHaveLength(2);expect(ready.every(service=>service.paused===true&&service.read_only===true&&!service.enabled)).toBe(true)
 const paused=ready.find(service=>service.type==='ocr')!,editPaused=page.getByRole('button',{name:'编辑 '+paused.model,exact:true})
 await editPaused.click();const dialog=page.getByRole('dialog',{name:'查看模型',exact:true});await expect(dialog).toBeVisible()
 expect(await dialog.getByRole('combobox').evaluateAll(fields=>fields.slice(0,3).map(field=>field.getAttribute('aria-label')))).toEqual(['模型类型','模型平台','模型名称'])
 await expect(dialog.getByLabel('模型名称',{exact:true})).toHaveValue(paused.model);await expect(dialog.getByLabel('模型名称',{exact:true})).toBeDisabled()
 await expect(dialog.getByLabel('服务提供商',{exact:true})).toHaveJSProperty('readOnly',true)
 for(const label of ['服务模型','服务模型名称','服务实际模型','模型预设','接口协议'])await expect(dialog.getByLabel(label,{exact:true})).toHaveCount(0)
 await expect(dialog).toContainText('已暂停')
 await expect(page.locator('.service-catalogue thead th')).toHaveText(['模型','模型类型','服务商','状态','操作'])
 await expect(page.locator('.service-catalogue tbody tr')).toHaveCount(4);await expect(page.locator('.service-catalogue tbody td:nth-child(4)')).toHaveText(['已暂停','已暂停','已暂停','已暂停'])
 await expect(page.locator('.service-catalogue tbody')).not.toContainText('旧 GUI 配置');expect(migrated.every(service=>service.name.startsWith('旧 GUI 配置'))).toBe(true)
 expect(await readFile(path.join(runtime,'processing-profiles.v1.json'),'utf8')).toBe(original)
 expect(await readFile(path.join(runtime,'processing-profiles.v1.json.bak'),'utf8')).toBe(original)
 expect(await readFile(config,'utf8')).toBe(originalToml)
 await dialog.getByRole('button', { name: '高级连接信息', exact: true }).click();await expect(dialog).toContainText('models');await expect(dialog).toContainText('services')
 await page.screenshot({path:path.join(boundary,'legacy-toml-import.png')})
 await dialog.getByRole('button',{name:'关闭',exact:true}).click();await expect(page.getByRole('dialog')).toHaveCount(0);await expect(editPaused).toBeFocused()
})

test.skip('archived cloud and Ollama protocol matrix before the cloud-only UI',async()=>{
 test.setTimeout(120_000);const calls:Array<{url:string;body:any}>=[]
 const server=createServer(async(req,res)=>{let text='';for await(const chunk of req)text+=chunk;const body=JSON.parse(text);calls.push({url:req.url!,body});const data=req.url?.endsWith('/api/show')?{capabilities:['vision','embedding']}:req.url?.endsWith('/api/chat')?{message:{content:'模拟协议的完整合成正文'}}:req.url?.endsWith('/chat/completions')?{choices:[{message:{content:'模拟协议的完整合成正文'}}]}:req.url?.endsWith('/api/embed')?{embeddings:body.input.map(()=>[1,2,3])}:{data:body.input.map((_:unknown,index:number)=>({index,embedding:[1,2,3]}))};res.setHeader('Content-Type','application/json');res.end(JSON.stringify(data))})
 await new Promise<void>(resolve=>server.listen(0,'127.0.0.1',resolve));const address=server.address() as {port:number}
 try{for(const kind of ['cloud','ollama']){
  await launch('models-'+kind);const library=await create('模型协议验收'+kind);await page.getByRole('button',{name:'导入设置',exact:true}).click();await page.getByLabel('vision部署位置',{exact:true}).selectOption(kind==='ollama'?'local':'cloud');await page.getByLabel('vision适配器',{exact:true}).selectOption(kind==='ollama'?'ollama-vision':'openai-vision');await page.getByLabel('vision模型',{exact:true}).fill('synthetic-vision');await page.getByLabel('vision服务地址',{exact:true}).fill(`http://127.0.0.1:${address.port}${kind==='cloud'?'/v1':''}`);await page.getByLabel('embedding部署位置',{exact:true}).selectOption(kind==='ollama'?'local':'cloud');await page.getByLabel('embedding适配器',{exact:true}).selectOption(kind==='ollama'?'ollama-embed':'openai-embed');await page.getByLabel('embedding模型',{exact:true}).fill('synthetic-embedding');await page.getByLabel('embedding服务地址',{exact:true}).fill(`http://127.0.0.1:${address.port}${kind==='cloud'?'/v1':''}`);await page.getByLabel('向量维度',{exact:true}).fill('3');await page.getByLabel('模型输入上限（tokens）',{exact:true}).fill('64');await page.getByRole('checkbox',{name:'正文成功入库后向量化（默认关闭）'}).check();await page.getByRole('button',{name:'保存并使用',exact:true}).click();await expect(page.getByRole('dialog',{name:'导入设置'})).toHaveCount(0)
  const source=path.join(boundary,`${kind}合成.pdf`);const created=spawnSync(python,['-X','utf8','-c',"import pymupdf,sys; d=pymupdf.open(); [d.new_page().insert_text((20,40),'Synthetic page '+str(i)) for i in range(2)]; d.save(sys.argv[1]); d.close()",source],{cwd:root,encoding:'utf8',windowsHide:true});expect(created.status,created.stderr).toBe(0);const original=await readFile(source);await preflight([source]);await expect(page.locator('.import-summary')).toContainText('待校准');page.on('dialog',dialog=>dialog.accept());await authorizeImport();await authorizeImport();await page.getByRole('button',{name:'确认导入 1 部',exact:true}).click();await doneImport();expect(await readFile(source)).toEqual(original)
  const checked=spawnSync(python,['-X','utf8','-c',"import sqlite3,json,sys; c=sqlite3.connect(sys.argv[1]); print(json.dumps({'pages':c.execute('SELECT ocr_status,ocr_conf FROM pages').fetchall(),'vectors':c.execute('SELECT model,dim,length(vec),text_len FROM page_vectors').fetchall(),'job':c.execute('SELECT status,params FROM jobs ORDER BY id DESC LIMIT 1').fetchone()})); c.close()",path.join(library,'library.sqlite3')],{encoding:'utf8',windowsHide:true});expect(checked.status,checked.stderr).toBe(0);const result=JSON.parse(checked.stdout);expect(result.pages).toEqual([['done',null],['done',null]]);expect(result.vectors).toHaveLength(2);expect(result.vectors[0][0]).toContain('space-v2:');expect(result.vectors[0][1]).toBe(3);expect(result.job[0]).toBe('done');expect(result.job[1]).not.toContain('api_key');await page.screenshot({path:path.join(boundary,`models-${kind}-import.png`)});await stop()
 }}finally{await new Promise<void>(resolve=>server.close(()=>resolve()))}
 expect(calls.some(call=>call.url==='/v1/chat/completions')).toBe(true);expect(calls.some(call=>call.url==='/api/chat')).toBe(true);expect(calls.filter(call=>call.url==='/api/embed').every(call=>call.body.truncate===false)).toBe(true)
})
test.skip('archived local CLI environment and weights GUI acceptance',async()=>{
 test.skip(process.env.SK_ELECTRON_CPU_E2E!=='1','显式启用本地实际 OCR');test.setTimeout(120_000);await launch('models-local',true);const library=await create('本地模型验收');await page.getByRole('button',{name:'导入设置',exact:true}).click();await page.getByLabel('当前处理方式',{exact:true}).selectOption('profile');await page.getByLabel('视觉设备',{exact:true}).selectOption('cpu');await expect(page.getByLabel('visionPython环境',{exact:true})).toHaveValue(python);await page.getByRole('checkbox',{name:'正文成功入库后向量化（默认关闭）'}).check();await page.getByLabel('向量设备',{exact:true}).selectOption('cpu');await page.screenshot({path:path.join(boundary,'models-local-settings.png')});await page.getByRole('button',{name:'保存并使用',exact:true}).click();const source=path.join(boundary,'本地合成.png');const generated=spawnSync(python,['-X','utf8','-c',"import pymupdf,sys; d=pymupdf.open(); p=d.new_page(width=700,height=220); p.insert_text((30,100),'史料庫模型實際驗收',fontname='china-t',fontsize=36); p.get_pixmap(dpi=160).save(sys.argv[1]); d.close()",source],{cwd:root,encoding:'utf8',windowsHide:true});expect(generated.status,generated.stderr).toBe(0);await preflight([source]);page.on('dialog',dialog=>dialog.accept());await authorizeImport();await authorizeImport();await page.getByRole('button',{name:'确认导入 1 部',exact:true}).click();await doneImport();const data=spawnSync(python,['-X','utf8','-c',"import sqlite3,json,sys; c=sqlite3.connect(sys.argv[1]); print(json.dumps(c.execute('SELECT ocr_text,ocr_engine FROM pages').fetchone(),ensure_ascii=False)); c.close()",path.join(library,'library.sqlite3')],{encoding:'utf8',windowsHide:true});expect(data.status,data.stderr).toBe(0);const row=JSON.parse(data.stdout);expect(row[0]).toContain('史料');expect(row[1]).toContain('cpu');const checkedVector=spawnSync(python,['-c',"import sqlite3,numpy as np,sys; c=sqlite3.connect(sys.argv[1]); v=c.execute('SELECT dim,vec FROM page_vectors').fetchone(); assert v[0]==512 and abs(np.linalg.norm(np.frombuffer(v[1],dtype=np.float32))-1)<1e-5; c.close()",path.join(library,'library.sqlite3')],{windowsHide:true,encoding:'utf8'});expect(checkedVector.status,checkedVector.stderr).toBe(0);await expect(page.locator('.panel-tab').filter({hasText:'任务'})).toHaveCount(0)
})
test('external disk files use the narrow drop API and estimates follow grouping and selection',async()=>{
  await launch('external-drop');await create('拖放验收库')
  const files=[path.join(boundary,'拖入甲.txt'),path.join(boundary,'拖入乙.txt')]
  for(const file of files)await writeFile(file,`${path.basename(file)}：完全合成正文\f第二页`,'utf8')
  const plan = await compatiblePlan(files)
  const rows = plan.units.map(({id,title})=>({id,title}))
  const estimate = (assignments: ImportAssignment[]) => page.evaluate(({plan, assignments}) =>
    window.shiliao!.imports.estimate(plan.id,plan.generation,assignments,'text'), {plan, assignments})
  expect(await estimate(rows)).toMatchObject({files:2,documents:2,pages:4,calibrated:false})
  expect(await estimate(rows.map(row=>({...row,title:rows[0]!.title})))).toMatchObject({files:2,documents:1,pages:4})
  expect(await estimate(rows.slice(0,1))).toMatchObject({files:1,documents:1,pages:2,calibrated:false})
  await page.getByRole('checkbox',{ name:'提交前估算 OCR 用量' }).check()
  await nativeDrop(files)
  const preview = page.getByRole('dialog',{name:'核对导入用量'})
  await expect(preview).toContainText('可导入 2 篇')
  await expect(page.locator('.document-import-list .source-picker')).toHaveCount(1)
  await expect(page.locator('.import-upload-zone')).toHaveCount(0)
  await page.screenshot({path:path.join(boundary,'r2-layout-feedback-summary.png')})
  await preview.getByRole('button',{name:'取消导入'}).click()
  expect((await page.evaluate(()=>window.shiliao!.libraries.snapshot())).counts.documents).toBe(0)

  expect(await page.evaluate(async()=>{try{await window.shiliao!.imports.drop([new File(['not a disk file'],'fake.txt')]);return false}catch{return true}})).toBe(true)
  await page.screenshot({path:path.join(boundary,'r2-layout-feedback-import.png')})
  const chosen = await compatiblePlan(files.slice(0,1))
  expect((await startPlan(chosen,chosen.units.map(({id,title})=>({id,title})))).result?.files_in).toBe(1)
  for (const file of files) expect(await readFile(file,'utf8')).toContain('完全合成正文')
})
test.skip('archived local GPU concurrency acceptance',async()=>{
 test.skip(process.env.SK_ELECTRON_GPU_E2E!=='1','显式启用现有 RTX 4060 实测');test.setTimeout(180_000);await launch('models-gpu',true);const library=await create('GPU并发取消验收');await page.getByRole('button',{name:'导入设置',exact:true}).click();await page.getByLabel('当前处理方式',{exact:true}).selectOption('profile');await page.getByLabel('视觉设备',{exact:true}).selectOption('gpu');await page.getByLabel('请求并发',{exact:true}).fill('2');await page.getByRole('button',{name:'保存并使用',exact:true}).click();await expect(page.getByRole('dialog',{name:'导入设置'})).toHaveCount(0)
 const source=path.join(boundary,'GPU合成30页.pdf');const created=spawnSync(python,['-X','utf8','-c',"import pymupdf,sys; d=pymupdf.open(); [d.new_page(width=650,height=240).insert_text((30,110),'史料庫合成並發驗收第'+str(i)+'頁',fontname='china-t',fontsize=30) for i in range(30)]; d.save(sys.argv[1]); d.close()",source],{cwd:root,encoding:'utf8',windowsHide:true});expect(created.status,created.stderr).toBe(0);await preflight([source]);page.on('dialog',dialog=>dialog.accept());await authorizeImport();await authorizeImport();await page.getByRole('button',{name:'确认导入 1 部',exact:true}).click();await expect.poll(async()=>{const task=await page.evaluate(()=>window.shiliao!.tasks.snapshot());return task.completed},{timeout:120_000,intervals:[100]}).toBeGreaterThan(0);await page.evaluate(()=>window.shiliao!.tasks.cancel());await expect(page.locator('.task-progress-percent').last()).toHaveText('已取消',{timeout:60_000})
 const data=spawnSync(python,['-X','utf8','-c',"import sqlite3,json,sys; c=sqlite3.connect(sys.argv[1]); print(json.dumps(c.execute('SELECT ocr_status,ocr_engine,COUNT(*) FROM pages GROUP BY ocr_status,ocr_engine').fetchall()));c.close()",path.join(library,'library.sqlite3')],{encoding:'utf8',windowsHide:true});expect(data.status,data.stderr).toBe(0);const rows=JSON.parse(data.stdout);expect(rows.reduce((sum:number,row:any[])=>sum+row[2],0)).toBe(30);expect(rows.some((row:any[])=>row[0]==='failed')).toBe(false);expect(rows.some((row:any[])=>row[0]==='done'&&row[1].includes('gpu'))).toBe(true);await page.screenshot({path:path.join(boundary,'models-gpu-cancel.png')})
})
test('external directory drop preserves grouping and keeps its source files',async()=>{
  await launch('directory-drop');await create('目录拖放验收库');const folder=path.join(boundary,'拖放图录');await mkdir(folder);await writeFile(path.join(folder,'甲.txt'),'合成卷甲','utf8');await writeFile(path.join(folder,'乙.md'),'合成卷乙','utf8');
  await selectImportValue(page, '目录拆篇方式', 'single_doc')
  await page.getByRole('checkbox',{name:'提交前估算 OCR 用量'}).check()
  await nativeDrop([folder])
  const preview = page.getByRole('dialog',{name:'核对导入用量'})
  await expect(preview).toContainText('可导入 1 篇')
  await preview.getByRole('button',{name:'提交所列文献'}).click()
  await expect.poll(()=>page.evaluate(async()=> (await window.shiliao!.libraries.snapshot()).counts))
    .toMatchObject({documents:1,files:2,pages:2})
  await page.getByRole('button',{name:'全目',exact:true}).click()
  await expect(page.locator('tbody tr .title-cell strong')).toHaveText('拖放图录')
  expect(await readFile(path.join(folder,'甲.txt'),'utf8')).toBe('合成卷甲')
  expect(await readFile(path.join(folder,'乙.md'),'utf8')).toBe('合成卷乙')
})
test('R2 welcome, unavailable recent record and independent real history use the formal UI',async()=>{
  const user=path.join(boundary,'layout-settings'),missing=path.join(boundary,'missing-library');await mkdir(user,{recursive:true});await writeFile(path.join(user,'recent-libraries.v1.json'),JSON.stringify([missing]),'utf8');await launch('layout');await expect(page.locator('.welcome-action-card')).toHaveCount(2);await expect(page.getByText('路径已失效或不可访问',{exact:true})).toBeVisible();await page.screenshot({path:path.join(boundary,'r2-layout-welcome.png')});await page.getByLabel('选择资料库',{exact:true}).click();const menu=await page.getByRole('menu').boundingBox(),selector=await page.locator('.library-picker').boundingBox();expect(Math.abs(menu!.width-selector!.width)).toBeLessThanOrEqual(2);await page.screenshot({path:path.join(boundary,'r2-layout-menu.png')});await page.keyboard.press('Escape');await page.getByLabel('移除最近记录 missing-library',{exact:true}).click();await expect(page.locator('.recent-library-row')).toHaveCount(0);await expect.poll(async()=>JSON.parse(await readFile(path.join(user,'recent-libraries.v1.json'),'utf8'))).toEqual([])
  const library=await create('布局验收库'),source=path.join(boundary,'布局合成原文.txt');await writeFile(source,'布局验证使用合成正文','utf8');await importFiles([source]);await page.getByRole('button',{name:'任务历史',exact:true}).click();await expect(page.locator('.task-history-view')).toContainText('已完成');await expect(page.locator('.document-import')).toHaveCount(0);await page.getByRole('button',{name:'查看详情',exact:true}).click();await expect(page.getByRole('dialog',{name:'历史作业详情'})).toContainText('已完成');await page.getByLabel('关闭历史详情').click();await page.screenshot({path:path.join(boundary,'r2-layout-history.png')});await page.getByRole('button',{name:'导入文献',exact:true}).click();await expect(page.locator('.task-history-view')).toHaveCount(0);await expect(page.locator('.source-picker')).toBeVisible();await page.getByRole('button',{name:'设置',exact:true}).click();await expect(page.getByRole('heading',{name:'设置',exact:true})).toBeVisible();await expect(page.locator('.model-services')).toBeVisible();await page.getByRole('button',{name:'文献管理',exact:true}).click();await expandImportSettings(page,'ocr');await expect(page.getByLabel('解析模型',{exact:true})).toBeVisible();expect((await page.evaluate(()=>window.shiliao!.libraries.snapshot())).path).toBe(library)
})
test('real catalogue retains Web 1 search, timeline, selection, column controls and reading tabs',async()=>{
  test.setTimeout(120_000);await launch('catalogue');const library=await create('统一全目验收库'),sources:string[]=[]
  for(let i=1;i<=55;i++){const source=path.join(boundary,`真实文献${String(i).padStart(2,'0')}.txt`);await writeFile(source,i===1?'鐵路交通首個命中\f铁路第二頁\f教育材料\f鐵路末頁':`教育资料第 ${i} 部`,'utf8');sources.push(source)}
  await importFiles(sources)
  const populated=spawnSync(python,['-X','utf8','-c',"import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); ids=[r[0] for r in c.execute('SELECT id FROM documents ORDER BY id')]; [(c.execute('UPDATE documents SET author=?,publisher=?,pub_place=?,pub_year=?,doc_type=? WHERE id=?',('数据库责任者','数据库出版社','南京',str(1930+i%3) if i<54 else None,'自定义档案',id))) for i,id in enumerate(ids)]; c.execute(\"INSERT INTO tags(name) VALUES('真实标签')\"); c.execute('INSERT INTO document_tags(document_id,tag_id) VALUES(?,1)',(ids[0],)); c.execute(\"INSERT INTO page_labels(document_id,scan_page_no,book_page_label) VALUES(?,1,'甲一')\",(ids[0],)); c.commit(); c.close()",path.join(library,'library.sqlite3')],{encoding:'utf8',windowsHide:true});expect(populated.status,populated.stderr).toBe(0)
  await page.getByRole('button',{name:'全目',exact:true}).click();await expect(page.locator('.pagination')).toContainText('55 部');await expect(page.locator('.web1-table')).toContainText('数据库出版社');await expect(page.locator('.year-bar[data-year="1930"]')).toBeVisible();await expect(page.getByLabel('列与宽度设置')).toBeVisible();await expect(page.locator('.preview-toggle')).toBeVisible()
  await page.locator('tbody tr [role="checkbox"]').first().check();await page.getByRole('button',{name:'下一页',exact:true}).click();await expect(page.locator('tr[data-row-id="51"]')).toBeVisible();await page.locator('tr[data-row-id="51"] [role="checkbox"]').check();await expect(page.getByLabel('批量操作')).toContainText('已选 2 部');await page.getByRole('button',{name:'选择全部结果（55 部）',exact:true}).click();await expect(page.getByLabel('批量操作')).toContainText('已选 55 部');await page.getByRole('button',{name:'引用',exact:true}).click();await expect(page.getByRole('dialog',{name:'Zotero 书目关联与 Word 引文'})).toContainText('已选 55 部文献');await page.getByRole('dialog',{name:'Zotero 书目关联与 Word 引文'}).getByRole('button',{name:'关闭',exact:true}).click()
  await page.getByLabel('全文检索式').fill('铁路');await page.getByRole('button',{name:'检索',exact:true}).click();await expect(page.locator('.search-results-summary')).toContainText('3 个命中页');expect(await page.getByLabel('选择当前页').isChecked()).toBe(false);await expect(page.locator('.hit-pages button')).toHaveCount(3);await expect(page.locator('.hit-snippet mark').first()).toHaveText('鐵路')
  await page.screenshot({path:path.join(boundary,'web2-unified-search.png')})
  await page.locator('.hit-pages button').first().click()
  const reader = page.locator('.reader-session:visible')
  await expect(reader.locator('.cm-content')).toContainText('鐵路交通首個命中')
  await expect(reader.locator('.reader-search-hit').first()).toHaveText('鐵路')
  const hits = page.getByRole('region',{name:'文献命中导航'})
  await expect(hits).toContainText('本书 3 个命中页')
  await hits.getByRole('button',{name:'展开命中段落列表'}).click()
  await expect(hits.locator('.hit-section-button')).toHaveCount(3)
  await hits.getByRole('button',{name:/定位扫描 2未分章命中段落/}).click()
  await expect(reader.getByLabel('扫描页序号')).toHaveValue('2')
  await page.locator('tbody tr .title-cell strong').first().dblclick()
  await expect(page.locator('.reader-dock-title').filter({hasText:'真实文献01'})).toHaveCount(2)
  await expect(reader.getByLabel('扫描页序号')).toHaveValue('1')
  await expect(reader.locator('.cm-content')).toContainText('鐵路交通首個命中')
  await page.screenshot({path:path.join(boundary,'web2-unified-reader.png')})
  await stop()
  await launch('catalogue')
  await page.locator('button.recent-library').filter({hasText:'统一全目验收库'}).click()
  await expect(page.locator('.reader-dock-title').filter({hasText:'真实文献01'})).toHaveCount(2)
  await expect(page.locator('.reader-session:visible .cm-content')).toContainText('鐵路交通首個命中')
})
function cpuEnv(){const result=spawnSync(python,['-X','utf8','-c',"from src.models import status; print(status()['cache'])"],{cwd:root,encoding:'utf8',windowsHide:true});if(result.status!==0)throw new Error(result.stderr);return{SK_REPOSITORY_ROOT:root,SK_OCR_WORKER:`"${python}" -X utf8 -m src.ocr.worker --device cpu`,PADDLE_PDX_CACHE_HOME:result.stdout.trim()}}
test.skip('archived optional local CPU worker acceptance',async()=>{
  test.skip(process.env.SK_ELECTRON_CPU_E2E!=='1','显式启用真实 CPU 门禁；默认测试不下载/加载模型');test.setTimeout(120_000)
  await launch('cpu',true);const library=await create('CPU中文验收库'),source=path.join(boundary,'合成CPU.png')
  const generated=spawnSync(python,['-X','utf8','-c',"import pymupdf,sys; doc=pymupdf.open(); page=doc.new_page(width=700,height=220); page.insert_text((35,100),'民國二十五年史料驗收',fontname='china-t',fontsize=34); page.get_pixmap(dpi=200).save(sys.argv[1]); doc.close()",source],{cwd:root,encoding:'utf8',windowsHide:true});expect(generated.status,generated.stderr).toBe(0)
  const original=await readFile(source);await preflight([source]);await page.getByRole('button',{name:'导入设置',exact:true}).click();await page.getByLabel('当前处理方式',{exact:true}).selectOption('cpu');await page.getByRole('button',{name:'完成',exact:true}).click();page.on('dialog',dialog=>dialog.accept());await authorizeImport();await page.getByRole('button',{name:'确认导入 1 部'}).click();await doneImport()
  expect(await readFile(source)).toEqual(original);const checked=spawnSync(python,['-X','utf8','-c',"import sqlite3,sys,json; from pathlib import Path; c=sqlite3.connect(Path(sys.argv[1]).as_uri()+'?mode=ro',uri=True); print(json.dumps(c.execute('SELECT ocr_text,ocr_engine,ocr_status FROM pages').fetchone(),ensure_ascii=False)); c.close()",path.join(library,'library.sqlite3')],{encoding:'utf8',windowsHide:true});expect(checked.status,checked.stderr).toBe(0);const row=JSON.parse(checked.stdout);expect(row[0]).toContain('史料');expect(row[1]).toContain('cpu');expect(row[2]).toBe('done');await page.screenshot({path:path.join(boundary,'web2-cpu.png')})
})
test.beforeAll(async()=>await mkdir(boundary,{recursive:true}));test.afterEach(stop)
test('Web 2 starts without an implicit library and refuses raw filesystem paths',async()=>{await launch('welcome');await expect(page.locator('.library-welcome')).toBeVisible();const info:any=await page.evaluate(()=>window.shiliao!.host.diagnostics());expect(info.real_library_access).toBe(false);expect(info.ocr_loaded).toBe(false);expect(await page.evaluate(()=>Object.keys(window.shiliao!).sort())).toEqual(['catalogue','cataloguing','host','imports','libraries','maintenance','modelServices','models','nativeViews','reader','tasks','vector','windowMenu','workspace','zotero']);expect(await page.evaluate(async()=>{try{await window.shiliao!.libraries.open('D:/synthetic-library');return false}catch{return true}})).toBe(true);expect(await page.evaluate(()=>typeof process)).toBe('undefined')})
test('Chinese library, scoped TXT import, real history, duplicate cleanup and source preservation',async()=>{await launch('import');const library=await create('中文验收资料库');const source=path.join(boundary,'中文 原文.txt'),unselected=path.join(library,'consume','CLI未选择.txt');await writeFile(source,'合成第一逻辑页\f合成第二逻辑页','utf8');await writeFile(unselected,'CLI 留存资料','utf8');
  const plan = await compatiblePlan([source])
  expect(plan.units[0]!.title).toBe('中文 原文')
  const receipt = await startPlan(plan,[{id:plan.units[0]!.id,title:'验收文献'}])
  expect(receipt.result?.files_in).toBe(1)
  expect(await readFile(source,'utf8')).toBe('合成第一逻辑页\f合成第二逻辑页')
  expect(await readFile(unselected,'utf8')).toBe('CLI 留存资料')
  await expect(page.locator('.document-import pre')).toHaveCount(0)
  const repeated = await compatiblePlan([source])
  expect(repeated.duplicate).toBe(1)
  const again = await startPlan(repeated,repeated.units.map(({id,title})=>({id,title})))
  expect(again.result?.skip_dup).toBe(1)
  const snapshot=await page.evaluate(()=>window.shiliao!.libraries.snapshot());expect(snapshot.counts).toMatchObject({documents:1,files:1,pages:2});expect((await readdir(path.join(library,'consume'))).filter(name=>name.startsWith('gui-'))).toHaveLength(0);await page.getByRole('button',{name:'全目',exact:true}).click();await expect(page.locator('.web1-table')).toContainText('验收文献');await page.screenshot({path:path.join(boundary,'web2-catalogue.png')});await stop();await launch('import');await expect(page.locator('.library-welcome')).toBeVisible();await page.locator('button.recent-library').filter({hasText:'中文验收资料库'}).click();await expect(page.locator('.web1-table')).toContainText('验收文献')})
test('preflight skips unsupported units, and rejects stale generation after explicit reopen',async()=>{await launch('scope');const library=await create('归并测试库'),folder=path.join(boundary,'合成图录');await mkdir(folder);await writeFile(path.join(folder,'卷一.txt'),'合成卷一','utf8');await writeFile(path.join(folder,'卷二.md'),'合成卷二','utf8');
  const plan = await compatiblePlan([folder],true)
  expect(plan).toMatchObject({files:2,total_units:1})
  const reason = await page.evaluate(async ({library,plan}) => {
    const [grant] = await window.shiliao!.host.registerPathsForTest!([library],'library')
    await window.shiliao!.libraries.open(grant!.id)
    try {
      await window.shiliao!.imports.start(plan.id,plan.generation,[{id:plan.units[0]!.id,title:'图录'}],'text')
      return ''
    } catch(error) { return String(error) }
  },{ library, plan })
  expect(reason).toMatch(/改变|变化|失效|已切换/)
  const unsupported=path.join(boundary,'不支持.xyz')
  await writeFile(unsupported,'unsupported')
  await page.evaluate(file=>window.shiliao!.host.registerPathsForTest!([file],'file'),unsupported)
  await page.getByRole('button',{name:'导入文件',exact:true}).click()
  const error = page.getByRole('dialog')
  await expect(error).toContainText('不支持')
  await expect(error.getByRole('button',{name:'提交所列文献'})).toHaveCount(0)
  expect((await page.evaluate(()=>window.shiliao!.libraries.snapshot())).counts.documents).toBe(0)
})
