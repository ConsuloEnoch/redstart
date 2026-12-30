import { chromium, expect, test, type Browser, type Page } from '@playwright/test'
import { spawn, spawnSync, type ChildProcess } from 'node:child_process'
import { createServer, type IncomingMessage } from 'node:http'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { desktopExecutable, desktopAppArgs, documentTask,expandImportSettings,expectImportValue,importSource,selectImportValue,setImportToggle } from './desktop-import-helpers'

const root=path.resolve(fileURLToPath(new URL('../../',import.meta.url)))
const boundary=path.join(root,'.tmp',`task-recovery-${Date.now()}-${process.pid}`)
const runtime=path.join(boundary,'runtime'),userData=path.join(boundary,'settings')
const library=path.join(boundary,'任务恢复合成库'),database=path.join(library,'library.sqlite3')
const executable=desktopExecutable('out-document-import-compact')
const python=path.join(root,'.venv/Scripts/python.exe')
let browser:Browser|undefined,child:ChildProcess|undefined,page:Page|undefined
function py(source:string,...args:string[]){const p=spawnSync(python,['-X','utf8','-c',source,...args],{cwd:root,windowsHide:true,encoding:'utf8',env:{...process.env,SK_RUNTIME_DIR:runtime}});if(p.status!==0)throw new Error(p.stderr||String(p.error));return p.stdout.trim()}
async function launch(reopen=false){
 await mkdir(boundary,{recursive:true})
 const args=desktopAppArgs()
 if(reopen)args.push('--library',library)
 child=spawn(executable,args,{cwd:path.join(root,'web'),windowsHide:true,env:{...process.env,SK_ELECTRON_DEMO:'0',SK_ELECTRON_USER_DATA:userData,SK_RUNTIME_DIR:runtime,SK_ELECTRON_TEST:'1',SK_ELECTRON_TEST_ROOT:boundary,SK_ELECTRON_TEST_PORT:'9353',NO_PROXY:'127.0.0.1,localhost',no_proxy:'127.0.0.1,localhost'}})
 for(let n=0;n<240;n++){try{browser=await chromium.connectOverCDP('http://127.0.0.1:9353');break}catch{await new Promise(r=>setTimeout(r,100))}}
 if(!browser)throw new Error('Recovery desktop did not start')
 for(let n=0;n<120;n++){page=browser.contexts()[0]?.pages().find(p=>p.url().startsWith('app://renderer/index.html'));if(page)break;await new Promise(r=>setTimeout(r,100))}
 if(!page)throw new Error('Recovery renderer missing')
 await expect(page.getByText('Electron 已连接')).toBeVisible();return page
}
async function stop(){await page?.evaluate(()=>window.shiliao!.host.quitForTest!()).catch(()=>{});await browser?.close().catch(()=>{});browser=undefined;page=undefined;await new Promise(r=>setTimeout(r,400));child?.kill();child=undefined}
function multipart(request:IncomingMessage,body:Buffer){
 const match=/boundary=(?:"([^"]+)"|([^;\s]+))/.exec(request.headers['content-type']||'');if(!match)throw new Error('Missing multipart')
 const delimiter=Buffer.from('--'+(match[1]||match[2])),fields:Record<string,Buffer>={};let offset=body.indexOf(delimiter)
 while(offset>=0){const start=offset+delimiter.length,next=body.indexOf(delimiter,start);if(next<0)break;const end=body.indexOf('\r\n\r\n',start);if(end>=0&&end<next){const name=/\bname="([^"]+)"/.exec(body.subarray(start,end).toString('latin1'))?.[1];if(name)fields[name]=body.subarray(end+4,next-2)}offset=next}return fields
}
async function submit(renderer:Page,label:string,count=40){
 const file=path.join(boundary,`${label}.pdf`)
 py("import pymupdf,sys;d=pymupdf.open();[d.new_page(width=240,height=100).insert_text((10,35),sys.argv[2]+' physical '+str(n)) for n in range(1,int(sys.argv[3])+1)];d.save(sys.argv[1]);d.close()",file,label,String(count))
 await importSource(renderer,file)
 const task=(await renderer.evaluate(()=>window.shiliao!.tasks.list!())).rows.find(row=>row.kind==='ingest'&&row.title===label)
 if(!task?.task_id||!task.job_id)throw new Error('Accepted task not found: '+label)
 return {taskId:task.task_id,jobId:task.job_id}
}
test.afterEach(async({},info)=>{if(page&&info.status!==info.expectedStatus)await info.attach('恢复任务验收失败画面',{body:await page.screenshot({fullPage:true}),contentType:'image/png'}).catch(()=>{});await stop()})

test('persistent task cards retry only the original missing scope, dismiss safely, and remember manual concurrency',async({},info)=>{
 test.setTimeout(180_000);await mkdir(boundary,{recursive:true})
 const jobs=new Map<string,{texts:string[];fail:boolean}>(),posts:Array<{label:string;pages:number[]}>=[],failures:string[]=[]
 const failSecond=new Set(['SourceA','SourceC']);let base='',counter=0,lostUnknown=false
 const server=createServer(async(req,res)=>{try{
  const parts:Buffer[]=[];for await(const p of req)parts.push(Buffer.from(p));const body=Buffer.concat(parts)
  const json=(value:unknown)=>{res.writeHead(200,{'Content-Type':'application/json'});res.end(JSON.stringify(value))}
  if(req.method==='POST'&&req.url==='/api/v2/ocr/jobs'){
   const fields=multipart(req,body),id='job-'+(++counter),uploaded=path.join(boundary,`fragment-${counter}.pdf`);await writeFile(uploaded,fields.file!)
   const texts=JSON.parse(py("import pymupdf,json,sys;d=pymupdf.open(sys.argv[1]);print(json.dumps([p.get_text().strip() for p in d]));d.close()",uploaded)) as string[]
   const label=texts[0]!.split(' physical ')[0]!,pages=texts.map(text=>Number(text.split(' physical ')[1]))
   posts.push({label,pages});jobs.set(id,{texts,fail:pages[0]!>=22&&failSecond.has(label)})
   if(label==='SourceD'&&!lostUnknown){lostUnknown=true;req.socket.destroy();return}
   json({code:0,data:{jobId:id}})
  }else if(req.method==='GET'&&req.url?.startsWith('/api/v2/ocr/jobs/batch/')){
   json({code:0,data:{extractResult:[]}})
  }else if(req.method==='GET'&&/^\/api\/v2\/ocr\/jobs\/job-\d+$/.test(req.url!)){
   const id=req.url!.split('/').at(-1)!,job=jobs.get(id)!
   json(job.fail?{code:11003,msg:'OCR parsing failed',data:{state:'failed'}}:{code:0,data:{state:'done',resultUrl:{jsonUrl:base+'/result/'+id}}})
  }else if(req.url?.startsWith('/result/')){
   const job=jobs.get(req.url.split('/').at(-1)!)!;res.writeHead(200,{'Content-Type':'application/x-ndjson'});res.end(JSON.stringify({result:{layoutParsingResults:job.texts.map(text=>({markdown:{text}}))}})+'\n')
  }else throw new Error('Unexpected local route: '+req.url)
 }catch(error){failures.push(String(error));res.writeHead(500);res.end('synthetic fixture error')}})
 await new Promise<void>(resolve=>server.listen(0,'127.0.0.1',resolve));base=`http://127.0.0.1:${(server.address() as {port:number}).port}`
 try{
  let renderer=await launch()
  const service=await renderer.evaluate(base_url=>window.shiliao!.modelServices!.save({schema_version:3,id:'recovery-paddle',name:'recovery-paddle',type:'ocr',provider:'paddleocr',protocol:'paddleocr-api',model:'PaddleOCR-VL-1.6',base_url,enabled:true},'synthetic-recovery-key'),base)
  await renderer.evaluate(p=>window.shiliao!.host.registerPathsForTest!([p],'parent'),boundary)
  await renderer.getByRole('button',{name:'新建资料库',exact:true}).click();await renderer.getByLabel('资料库名称',{exact:true}).fill('任务恢复合成库');await renderer.getByRole('button',{name:'创建并打开',exact:true}).click()
  await renderer.getByRole('button',{name:'文献管理',exact:true}).click()
  await expect(renderer.getByRole('button',{name:'按当前业务设置处理未完成页'})).toHaveCount(0)
  await selectImportValue(renderer,'任务并发数','2')
  await expect.poll(()=>renderer.evaluate(()=>window.shiliao!.tasks.concurrency!().then(value=>value.configured_limit))).toBe(2)
  await selectImportValue(renderer,'解析模型',service.id)
  await selectImportValue(renderer,'处理范围','custom');await renderer.getByLabel('原文件页码',{exact:true}).fill('2-39')
  const first=await submit(renderer,'SourceA')
  await expect.poll(async()=>(await renderer.evaluate(id=>window.shiliao!.tasks.snapshot(id),first.taskId)).state,{timeout:30_000}).toBe('partial')
  await expect(documentTask(renderer,'SourceA').getByRole('button',{name:'查看诊断',exact:true})).toBeVisible()
  await expect(documentTask(renderer,'SourceA').getByRole('progressbar')).toBeVisible()
  await expect(documentTask(renderer,'SourceA').getByRole('button')).toHaveCount(2)
  expect(posts).toHaveLength(2)
  await renderer.locator('.document-task-list').screenshot({path:path.join(boundary,'persistent-problem-task.png')})
  await stop();renderer=await launch(true);await renderer.getByRole('button',{name:'文献管理',exact:true}).click()
  await expectImportValue(renderer,'任务并发数','2')
  await expect(documentTask(renderer,'SourceA').getByRole('button',{name:'查看诊断',exact:true})).toBeVisible()
  expect(posts).toHaveLength(2)
  failSecond.delete('SourceA')
  await documentTask(renderer,'SourceA').getByRole('button',{name:'查看诊断',exact:true}).click()
  const dialog=renderer.getByRole('dialog',{name:'重新处理文献任务',exact:true})
  await expect(dialog.getByLabel('沿用原任务的模型与业务设置')).toBeChecked()
  await dialog.screenshot({path:path.join(boundary,'task-retry-original-scope.png')})
  await dialog.getByRole('button',{name:'确认重新处理',exact:true}).click()
  await expect.poll(async()=>{const rows=(await renderer.evaluate(()=>window.shiliao!.tasks.list!())).rows;return rows.find(row=>row.job_id!==first.jobId&&row.kind==='ingest')?.state},{timeout:30_000}).toBe('done')
  expect(posts).toHaveLength(3);expect(posts[2]!.pages).toEqual(Array.from({length:18},(_,n)=>n+22))
  const texts=JSON.parse(py("import sqlite3,json,sys;c=sqlite3.connect(sys.argv[1]);print(json.dumps([list(r) for r in c.execute('SELECT page_no,ocr_status,ocr_text FROM pages ORDER BY page_no')]));c.close()",database)) as Array<[number,string,string|null]>
  expect(texts).toHaveLength(40)
  for(const [number,status,text] of texts){if(number>=2&&number<=39){expect(status).toBe('done');expect(text).toBe('SourceA physical '+number)}else expect(status).not.toBe('done')}
  await expect(documentTask(renderer,'SourceA')).toHaveCount(0)
  const cancelled=await submit(renderer,'SourceC')
  await expect.poll(async()=>(await renderer.evaluate(id=>window.shiliao!.tasks.snapshot(id),cancelled.taskId)).state,{timeout:30_000}).toBe('partial')
  await documentTask(renderer,'SourceC').getByRole('button',{name:'移除提醒',exact:true}).click()
  await expect(documentTask(renderer,'SourceC')).toHaveCount(0)
  await selectImportValue(renderer,'任务并发数','1')
  await expect.poll(()=>renderer.evaluate(()=>window.shiliao!.tasks.concurrency!().then(value=>value.configured_limit))).toBe(1)
  const count=posts.length
  await stop();renderer=await launch(true);await renderer.getByRole('button',{name:'文献管理',exact:true}).click()
  await expectImportValue(renderer,'任务并发数','1')
  await expect(documentTask(renderer,'SourceC')).toHaveCount(0)
  const generation=(await renderer.evaluate(()=>window.shiliao!.libraries.snapshot())).generation
  const history=await renderer.evaluate(g=>window.shiliao!.imports.history(g),generation)
  expect(history.rows.some(row=>row.id===cancelled.jobId)).toBe(true)
  expect(posts).toHaveLength(count);expect(failures).toEqual([])
  expect(JSON.parse(await readFile(path.join(userData,'task-settings.v1.json'),'utf8'))).toEqual({mode:'manual',limit:1})
  await selectImportValue(renderer,'任务并发数','auto')
  await expect.poll(()=>renderer.evaluate(()=>window.shiliao!.tasks.concurrency!().then(value=>value.mode))).toBe('auto')
  await expandImportSettings(renderer,'ocr')
  await renderer.getByLabel('原文件页码',{exact:true}).fill('2-19')
  const ambiguous=await submit(renderer,'SourceD',20)
  await expect.poll(async()=>(await renderer.evaluate(id=>window.shiliao!.tasks.snapshot(id),ambiguous.taskId)).state,{timeout:30_000}).toBe('partial')
  await expect(documentTask(renderer,'SourceD').getByRole('button',{name:'查看诊断',exact:true})).toBeVisible()
  const beforeRecovery=posts.length
  await renderer.getByRole('button',{name:'管理批次',exact:true}).click()
  const batches=renderer.getByRole('dialog',{name:'管理任务批次'})
  await batches.getByRole('button',{name:'仅重试失败项',exact:true}).click()
  await renderer.getByRole('alertdialog').getByRole('button',{name:'确认仅重试失败项'}).click()
  await expect(batches.getByRole('status')).toContainText('1 篇远端结果未明')
  await batches.screenshot({path:path.join(boundary,'batch-unknown.png')})
  await batches.getByRole('button',{name:'关闭',exact:true}).click()
  expect(posts).toHaveLength(beforeRecovery)
  expect((await renderer.evaluate(g=>window.shiliao!.imports.pending!(g),generation)).rows[0]?.job_id).toBe(ambiguous.jobId)
  await documentTask(renderer,'SourceD').getByRole('button',{name:'查看诊断',exact:true}).click()
  const unknownDialog=renderer.getByRole('dialog',{name:'重新处理文献任务',exact:true})
  await expect(unknownDialog.getByLabel('重新提交状态不明的分片',{exact:true})).not.toBeChecked()
  await unknownDialog.getByRole('button',{name:'确认重新处理',exact:true}).click()
  await expect.poll(async()=>(await renderer.evaluate(g=>window.shiliao!.imports.pending!(g),generation)).rows[0]?.job_id).toBeGreaterThan(ambiguous.jobId)
  const safeRetry=(await renderer.evaluate(g=>window.shiliao!.imports.pending!(g),generation)).rows[0]!
  expect(safeRetry.unknown_requests).toBe(1);expect(posts).toHaveLength(beforeRecovery)
  await documentTask(renderer,'SourceD').getByRole('button',{name:'查看诊断',exact:true}).click()
  await setImportToggle(renderer,'重新提交状态不明的分片',true)
  await unknownDialog.screenshot({path:path.join(boundary,'task-unknown-new-attempt.png')})
  await unknownDialog.getByRole('button',{name:'确认重新处理',exact:true}).click()
  await expect.poll(async()=>{const rows=(await renderer.evaluate(()=>window.shiliao!.tasks.list!())).rows;return rows.find(row=>row.job_id!>safeRetry.job_id&&row.kind==='ingest')?.state},{timeout:30_000}).toBe('done')
  expect(posts).toHaveLength(beforeRecovery+1)
  expect(posts.at(-1)!.pages).toEqual(Array.from({length:18},(_,n)=>n+2))
  const attempts=JSON.parse(py("import sqlite3,json,sys;c=sqlite3.connect(sys.argv[1]);print(json.dumps([r[0] for r in c.execute(\"SELECT state FROM parse_requests WHERE source_sha256=(SELECT content_hash FROM files WHERE document_id=(SELECT id FROM documents WHERE title='SourceD')) ORDER BY id\")]));c.close()",database)) as string[]
  expect(attempts.sort()).toEqual(['done','unknown'])
  expect(failures).toEqual([])
  await info.attach('合成失败片续传与范围证据',{body:JSON.stringify({posts,historyJobs:history.rows.length}),contentType:'application/json'})
 }finally{server.closeAllConnections();await new Promise<void>(resolve=>server.close(()=>resolve()))}
})
