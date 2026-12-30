import { chromium, expect, test, type Browser, type Page } from '@playwright/test'
import { spawn, spawnSync, type ChildProcess } from 'node:child_process'
import { createServer, type IncomingMessage } from 'node:http'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { desktopExecutable, desktopAppArgs, importSource,selectImportValue } from './desktop-import-helpers'

const root=path.resolve(fileURLToPath(new URL('../../',import.meta.url)))
const boundary=path.join(root,'.tmp',`cloud-concurrency-${Date.now()}-${process.pid}`)
const runtime=path.join(boundary,'runtime'),userData=path.join(boundary,'settings')
const executable=desktopExecutable('out-document-import')
const python=path.join(root,'.venv/Scripts/python.exe')
let browser:Browser|undefined,child:ChildProcess|undefined,page:Page|undefined
function py(source:string,...args:string[]){const p=spawnSync(python,['-X','utf8','-c',source,...args],{cwd:root,windowsHide:true,encoding:'utf8',env:{...process.env,SK_RUNTIME_DIR:runtime}});if(p.status!==0)throw new Error(p.stderr||String(p.error));return p.stdout.trim()}
async function launch(){
 await mkdir(boundary,{recursive:true})
 child=spawn(executable,desktopAppArgs(),{cwd:path.join(root,'web'),windowsHide:true,env:{...process.env,SK_ELECTRON_DEMO:'0',SK_ELECTRON_USER_DATA:userData,SK_RUNTIME_DIR:runtime,SK_ELECTRON_TEST:'1',SK_ELECTRON_TEST_ROOT:boundary,SK_ELECTRON_TEST_PORT:'9351',NO_PROXY:'127.0.0.1,localhost',no_proxy:'127.0.0.1,localhost'}})
 for(let n=0;n<240;n++){try{browser=await chromium.connectOverCDP('http://127.0.0.1:9351');break}catch{await new Promise(r=>setTimeout(r,100))}}
 if(!browser)throw new Error('Parallel desktop did not start')
 for(let n=0;n<120;n++){page=browser.contexts()[0]?.pages().find(p=>p.url().startsWith('app://renderer/index.html'));if(page)break;await new Promise(r=>setTimeout(r,100))}
 if(!page)throw new Error('Parallel renderer missing')
 await expect(page.getByText('Electron 已连接')).toBeVisible();return page
}
async function stop(){await page?.evaluate(()=>window.shiliao!.host.quitForTest!()).catch(()=>{});await browser?.close().catch(()=>{});browser=undefined;page=undefined;await new Promise(r=>setTimeout(r,300));child?.kill();child=undefined}
function multipart(request:IncomingMessage,body:Buffer){
 const match=/boundary=(?:"([^"]+)"|([^;\s]+))/.exec(request.headers['content-type']||'');if(!match)throw new Error('Missing multipart')
 const delimiter=Buffer.from('--'+(match[1]||match[2])),fields:Record<string,Buffer>={};let offset=body.indexOf(delimiter)
 while(offset>=0){const start=offset+delimiter.length,next=body.indexOf(delimiter,start);if(next<0)break;const end=body.indexOf('\r\n\r\n',start);if(end>=0&&end<next){const name=/\bname="([^"]+)"/.exec(body.subarray(start,end).toString('latin1'))?.[1];if(name)fields[name]=body.subarray(end+4,next-2)}offset=next}return fields
}
async function submit(renderer:Page,label:string,count:number){
 const file=path.join(boundary,`${label}.pdf`)
 py("import pymupdf,sys;d=pymupdf.open();[d.new_page(width=240,height=100).insert_text((10,35),sys.argv[2]+' physical '+str(n)) for n in range(1,int(sys.argv[3])+1)];d.save(sys.argv[1]);d.close()",file,label,String(count))
 await importSource(renderer,file)
 await expect.poll(async()=>{
  const rows=(await renderer.evaluate(()=>window.shiliao!.tasks.list!())).rows
  return rows.some(row=>row.kind==='ingest'&&row.title===label)
 }).toBe(true)
 const rows=(await renderer.evaluate(()=>window.shiliao!.tasks.list!())).rows
 const task=rows.find(row=>row.kind==='ingest'&&row.title===label)
 if(!task?.task_id)throw new Error('Accepted task not found: '+label)
 return {file,taskId:task.task_id}
}
test.afterEach(async({},info)=>{if(page&&info.status!==info.expectedStatus)await info.attach('并发验收失败画面',{body:await page.screenshot({fullPage:true}),contentType:'image/png'}).catch(()=>{});await stop()})

test('automatic task scheduling, shared fragment concurrency, pause release and pending cancellation',async({},info)=>{
 test.setTimeout(180_000);await mkdir(boundary,{recursive:true})
 const released=new Set<string>(),jobs=new Map<string,{label:string;texts:string[];batch:string;done:boolean}>(),failures:string[]=[]
 let base='',inflight=0,peak=0,counter=0
 const server=createServer(async(req,res)=>{try{
  const parts:Buffer[]=[];for await(const p of req)parts.push(Buffer.from(p));const body=Buffer.concat(parts)
  const json=(value:unknown)=>{res.writeHead(200,{'Content-Type':'application/json'});res.end(JSON.stringify(value))}
  if(req.method==='POST'&&req.url==='/api/v2/ocr/jobs'){
   const fields=multipart(req,body),ordinal=++counter,uploaded=path.join(boundary,`fragment-${ordinal}.pdf`);await writeFile(uploaded,fields.file!)
   const texts=JSON.parse(py("import pymupdf,json,sys;d=pymupdf.open(sys.argv[1]);print(json.dumps([p.get_text().strip() for p in d]));d.close()",uploaded)) as string[]
   const label=texts[0]!.split(' physical ')[0]!,id='job-'+ordinal,batch=fields.batchId!.toString()
   expect([...jobs.values()].some(job=>job.batch===batch)).toBe(false)
   jobs.set(id,{label,texts,batch,done:false});peak=Math.max(peak,++inflight)
   json({code:0,data:{jobId:id}})
  }else if(req.method==='GET'&&/^\/api\/v2\/ocr\/jobs\/job-\d+$/.test(req.url!)){
   const id=req.url!.split('/').at(-1)!,job=jobs.get(id)!
   json({code:0,data:{state:released.has(job.label)?'done':'running',resultUrl:{jsonUrl:base+'/result/'+id}}})
  }else if(req.url?.startsWith('/result/')){
   const job=jobs.get(req.url.split('/').at(-1)!)!;if(!job.done){job.done=true;inflight--}
   res.writeHead(200,{'Content-Type':'application/x-ndjson'});res.end(JSON.stringify({result:{layoutParsingResults:job.texts.map(text=>({markdown:{text}}))}})+'\n')
  }else throw new Error('Unexpected local route: '+req.url)
 }catch(error){failures.push(String(error));res.writeHead(500);res.end('synthetic fixture error')}})
 await new Promise<void>(resolve=>server.listen(0,'127.0.0.1',resolve));base=`http://127.0.0.1:${(server.address() as {port:number}).port}`
 try{
  const renderer=await launch()
  const service=await renderer.evaluate(base_url=>window.shiliao!.modelServices!.save({schema_version:3,id:'parallel-paddle',name:'parallel-paddle',type:'ocr',provider:'paddleocr',protocol:'paddleocr-api',model:'PaddleOCR-VL-1.6',base_url,enabled:true},'synthetic-parallel-key'),base)
  await renderer.evaluate(p=>window.shiliao!.host.registerPathsForTest!([p],'parent'),boundary)
  await renderer.getByRole('button',{name:'新建资料库',exact:true}).click()
  await renderer.getByLabel('资料库名称',{exact:true}).fill('自动并发合成库')
  await renderer.getByRole('button',{name:'创建并打开',exact:true}).click()
  await renderer.getByRole('button',{name:'文献管理',exact:true}).click()
  await selectImportValue(renderer,'解析模型',service.id)
  const first=await submit(renderer,'SourceA',100)
  await expect.poll(()=>jobs.size,{timeout:20_000}).toBeGreaterThanOrEqual(2)
  expect(peak).toBeGreaterThanOrEqual(2);expect(peak).toBeLessThanOrEqual(4)
  const second=await submit(renderer,'SourceB',40)
  await expect.poll(async()=>{const list=await renderer.evaluate(()=>window.shiliao!.tasks.list!());return list.running_count||0}).toBeGreaterThanOrEqual(2)
  await expect(renderer.getByRole('combobox',{name:'任务并发数',exact:true})).toBeVisible()
  await expect(renderer.locator(`[data-task-id="${first.taskId}"]`)).toBeVisible()
  await expect(renderer.locator(`[data-task-id="${second.taskId}"]`)).toBeVisible()
  await renderer.locator('.document-task-list').screenshot({path:path.join(boundary,'automatic-multiple-running.png')})
  await renderer.evaluate(id=>window.shiliao!.tasks.pause!(id),first.taskId)
  released.add('SourceA');released.add('SourceB')
  await expect.poll(async()=>(await renderer.evaluate(id=>window.shiliao!.tasks.snapshot(id),first.taskId)).state,{timeout:20_000}).toBe('paused')
  await expect.poll(async()=>(await renderer.evaluate(id=>window.shiliao!.tasks.snapshot(id),second.taskId)).state,{timeout:30_000}).toBe('done')
  await renderer.screenshot({path:path.join(boundary,'automatic-task-concurrency.png'),fullPage:true})
  await renderer.evaluate(()=>window.shiliao!.host.closeForTest!())
  await expect.poll(()=>renderer.evaluate(()=>window.shiliao!.host.diagnostics().then((v:any)=>v.windowVisible))).toBe(false)
  const wake=spawn(executable,desktopAppArgs(),{cwd:path.join(root,'web'),windowsHide:true,env:{...process.env,SK_ELECTRON_USER_DATA:userData}})
  await new Promise<void>((resolve,reject)=>{wake.on('error',reject);wake.on('exit',code=>code===0?resolve():reject(new Error('Wake failed')))})
  await expect.poll(()=>renderer.evaluate(()=>window.shiliao!.host.diagnostics().then((v:any)=>v.windowVisible))).toBe(true)
  await renderer.evaluate(id=>window.shiliao!.tasks.resume!(id),first.taskId)
  await expect.poll(async()=>(await renderer.evaluate(id=>window.shiliao!.tasks.snapshot(id),first.taskId)).state,{timeout:40_000}).toBe('done')
  const inspected=JSON.parse(py("import sqlite3,json,sys;c=sqlite3.connect(sys.argv[1]);c.row_factory=sqlite3.Row;print(json.dumps({'pages':[dict(r) for r in c.execute('SELECT d.title,p.page_no,p.ocr_status,p.ocr_text FROM pages p JOIN documents d ON d.id=p.document_id ORDER BY d.title,p.page_no')],'requests':[json.loads(r[0]) for r in c.execute('SELECT source_pages_json FROM parse_requests')]}));c.close()",path.join(boundary,'自动并发合成库/library.sqlite3')))
  expect(inspected.pages).toHaveLength(140);expect(inspected.requests).toHaveLength(7)
  for(const p of inspected.pages)expect(p).toMatchObject({ocr_status:'done',ocr_text:p.title+' physical '+p.page_no})
  const capacity=(await renderer.evaluate(()=>window.shiliao!.tasks.list!())).concurrency_limit||1
  expect(capacity).toBeGreaterThanOrEqual(2);expect(capacity).toBeLessThanOrEqual(4)
  const blocked:Array<{file:string;taskId:string}>=[]
  for(let n=0;n<capacity;n++)blocked.push(await submit(renderer,'Held'+n,1))
  const pending=await submit(renderer,'QueuedCancel',1),unchanged=await readFile(pending.file)
  await expect.poll(async()=>(await renderer.evaluate(id=>window.shiliao!.tasks.snapshot(id),pending.taskId)).state).toBe('pending')
  await renderer.evaluate(id=>window.shiliao!.tasks.cancel(id),pending.taskId)
  expect(await readFile(pending.file)).toEqual(unchanged)
  for(let n=0;n<capacity;n++)released.add('Held'+n)
  await expect.poll(async()=>(await renderer.evaluate(()=>window.shiliao!.tasks.snapshot())).active_count,{timeout:40_000}).toBe(0)
  expect(jobs.size).toBe(7+capacity);expect(peak).toBeLessThanOrEqual(4);expect(failures).toEqual([])
  await writeFile(path.join(boundary,'concurrency-evidence.json'),JSON.stringify({peak,capacity,requests:inspected.requests}))
  await info.attach('合成分片并发与原页映射',{body:JSON.stringify({peak,capacity,requests:inspected.requests}),contentType:'application/json'})
 }finally{for(const job of jobs.values())released.add(job.label);server.closeAllConnections();await new Promise<void>(r=>server.close(()=>r()))}
})
