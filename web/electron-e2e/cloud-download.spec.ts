import { chromium,expect,test,type Browser,type Page } from '@playwright/test'
import { spawn,spawnSync,type ChildProcess } from 'node:child_process'
import { createServer } from 'node:http'
import { mkdir,readFile,writeFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { desktopExecutable, desktopAppArgs, selectImportValue } from './desktop-import-helpers'

const root=path.resolve(fileURLToPath(new URL('../../',import.meta.url)))
const boundary=path.join(root,'.tmp',`cloud-download-${Date.now()}-${process.pid}`)
const runtime=path.join(boundary,'runtime'),userData=path.join(boundary,'settings'),python=path.join(root,'.venv/Scripts/python.exe')
const executable=desktopExecutable('out-document-import-compact')
let browser:Browser|undefined,child:ChildProcess|undefined,page:Page|undefined
function py(source:string,...args:string[]){const p=spawnSync(python,['-X','utf8','-c',source,...args],{cwd:root,windowsHide:true,encoding:'utf8',env:{...process.env,SK_RUNTIME_DIR:runtime}});if(p.status!==0)throw new Error(p.stderr||String(p.error));return p.stdout.trim()}
async function launch(){
 await mkdir(boundary,{recursive:true});child=spawn(executable,desktopAppArgs(),{cwd:path.join(root,'web'),windowsHide:true,env:{...process.env,SK_ELECTRON_DEMO:'0',SK_ELECTRON_USER_DATA:userData,SK_RUNTIME_DIR:runtime,SK_ELECTRON_TEST:'1',SK_ELECTRON_TEST_ROOT:boundary,SK_ELECTRON_TEST_PORT:'9355',NO_PROXY:'127.0.0.1,localhost',no_proxy:'127.0.0.1,localhost'}})
 for(let n=0;n<240;n++){try{browser=await chromium.connectOverCDP('http://127.0.0.1:9355');break}catch{await new Promise(r=>setTimeout(r,100))}}
 if(!browser)throw new Error('Download desktop did not start')
 for(let n=0;n<120;n++){page=browser.contexts()[0]?.pages().find(p=>p.url().startsWith('app://renderer/index.html'));if(page)break;await new Promise(r=>setTimeout(r,100))}
 if(!page)throw new Error('Download renderer missing');await expect(page.getByText('Electron 已连接')).toBeVisible();return page
}
async function stop(){await page?.evaluate(()=>window.shiliao!.host.quitForTest!()).catch(()=>{});await browser?.close().catch(()=>{});browser=undefined;page=undefined;await new Promise(r=>setTimeout(r,300));child?.kill();child=undefined}
test.afterEach(async({},info)=>{if(page&&info.status!==info.expectedStatus)await info.attach('下载验收失败画面',{body:await page.screenshot({fullPage:true}),contentType:'image/png'}).catch(()=>{});await stop()})

test('compact task reports slow ZIP phase and cancellation releases known-ID recovery without reposting',async({},info)=>{
 test.setTimeout(120_000);await mkdir(boundary,{recursive:true})
 const directory=path.join(boundary,'Combined sources')
 await mkdir(directory)
 const sources=['SourceA','SourceB'].map(label=>path.join(directory,label+'.pdf'))
 sources.forEach((source,n)=>py("import pymupdf,sys;d=pymupdf.open();[d.new_page(width=240,height=100).insert_text((10,35),sys.argv[2]+' physical '+str(n)) for n in range(1,int(sys.argv[3])+1)];d.save(sys.argv[1]);d.close()",source,n?'SourceB':'SourceA',n?'4':'1'))
 const jobs=new Map<string,{dataId:string;texts:string[];label:string;zip:Buffer;downloads:number}>(),errors:string[]=[]
 let base='',posts=0,puts=0,slowBytes=0,release=false
 const timers=new Set<ReturnType<typeof setInterval>>()
 const server=createServer(async(req,res)=>{try{
  const chunks:Buffer[]=[];for await(const part of req)chunks.push(Buffer.from(part));const body=Buffer.concat(chunks)
  const json=(value:unknown)=>{res.writeHead(200,{'Content-Type':'application/json'});res.end(JSON.stringify(value))}
  if(req.method==='POST'&&req.url==='/api/v4/file-urls/batch'){
   const payload=JSON.parse(body.toString()),id='batch-'+(++posts)
   jobs.set(id,{dataId:payload.files[0].data_id,texts:[],label:'',zip:Buffer.alloc(0),downloads:0})
   json({code:0,data:{batch_id:id,file_urls:[base+'/upload/'+id]}})
  }else if(req.method==='PUT'&&req.url?.startsWith('/upload/')){
   puts++;const id=req.url.split('/').at(-1)!,job=jobs.get(id)!,file=path.join(boundary,id+'.pdf');await writeFile(file,body)
   job.texts=JSON.parse(py("import pymupdf,json,sys;d=pymupdf.open(sys.argv[1]);print(json.dumps([p.get_text().strip() for p in d]));d.close()",file));job.label=job.texts[0]!.split(' physical ')[0]!
   const zip=path.join(boundary,id+'.zip');py("import json,zipfile,sys;v={'pdf_info':[{'page_idx':i,'para_blocks':[{'type':'text','text':text}]} for i,text in enumerate(json.loads(sys.argv[2]))],'padding':'x'*200000};z=zipfile.ZipFile(sys.argv[1],'w',compression=zipfile.ZIP_STORED);z.writestr('synthetic_middle.json',json.dumps(v));z.close()",zip,JSON.stringify(job.texts));job.zip=await readFile(zip);res.writeHead(200);res.end()
  }else if(req.method==='GET'&&req.url?.startsWith('/api/v4/extract-results/batch/')){
   const id=req.url.split('/').at(-1)!,job=jobs.get(id)!
   json({code:0,data:{extract_result:[{data_id:job.dataId,state:job.texts.length?'done':'waiting-file',full_zip_url:base+'/zip/'+id}]}})
  }else if(req.method==='GET'&&req.url?.startsWith('/zip/')){
   const id=req.url.split('/').at(-1)!,job=jobs.get(id)!;job.downloads++
   res.writeHead(200,{'Content-Type':'application/zip','Content-Length':job.zip.length})
   if(job.label!=='SourceB'||job.downloads>1||release){res.end(job.zip);return}
   let offset=0
   const timer=setInterval(()=>{
    if(release){res.end(job.zip.subarray(offset));clearInterval(timer);timers.delete(timer);return}
    const next=Math.min(offset+1024,job.zip.length);res.write(job.zip.subarray(offset,next));slowBytes+=next-offset;offset=next
   },100)
   timers.add(timer);res.on('close',()=>{clearInterval(timer);timers.delete(timer)})
  }else throw new Error('Unexpected local route: '+req.url)
 }catch(error){errors.push(String(error));res.writeHead(500);res.end('synthetic fixture error')}})
 await new Promise<void>(r=>server.listen(0,'127.0.0.1',r));base=`http://127.0.0.1:${(server.address() as {port:number}).port}`
 try{
  const renderer=await launch()
  const model=await renderer.evaluate(base_url=>window.shiliao!.modelServices!.save({schema_version:3,id:'slow-mineru',name:'slow-mineru',type:'ocr',provider:'mineru',protocol:'mineru-api',model:'vlm',base_url,enabled:true},'synthetic-download-key'),base)
  await renderer.evaluate(p=>window.shiliao!.host.registerPathsForTest!([p],'parent'),boundary)
  await renderer.getByRole('button',{name:'新建资料库',exact:true}).click();await renderer.getByLabel('资料库名称',{exact:true}).fill('下载续传合成库');await renderer.getByRole('button',{name:'创建并打开',exact:true}).click();await renderer.getByRole('button',{name:'文献管理',exact:true}).click()
  await selectImportValue(renderer,'任务并发数','2');await selectImportValue(renderer,'解析模型',model.id)
  await selectImportValue(renderer,'目录拆篇方式','single_doc')
  await renderer.evaluate(folder=>window.shiliao!.host.registerPathsForTest!([folder],'source-directory'),directory)
  await renderer.getByRole('button',{name:'导入目录',exact:true}).click()
  await expect.poll(async()=>(await renderer.evaluate(()=>window.shiliao!.tasks.list!())).rows.filter(row=>row.kind==='ingest').length).toBe(1)
  const first=(await renderer.evaluate(()=>window.shiliao!.tasks.list!())).rows.find(row=>row.kind==='ingest')!
  await expect.poll(()=>slowBytes,{timeout:20_000}).toBeGreaterThan(1024)
  const firstCard=renderer.locator(`[data-task-id="${first.task_id}"]`)
  await expect(firstCard.getByLabel('文献任务阶段',{exact:true})).toHaveText('下载 OCR 结果')
  await expect(firstCard.getByRole('progressbar')).toHaveAttribute('aria-valuetext','下载 OCR 结果，进度未确定')
  await expect(firstCard.getByRole('progressbar')).not.toHaveAttribute('aria-valuenow')
  let detail=await renderer.evaluate(id=>window.shiliao!.tasks.snapshot(id),first.task_id!)
  const ready=detail.files!.find(file=>file.name==='SourceA.pdf')!,blocked=detail.files!.find(file=>file.name==='SourceB.pdf')!
  expect(ready).toMatchObject({state:'done',phase:'ocr_complete',completed:1,total:1})
  expect(blocked).toMatchObject({state:'running',phase:'parser_download',completed:0,total:4})
  await expect(firstCard.getByRole('button',{name:'查看原件与阶段明细',exact:true})).toHaveCount(0)
  await expect(firstCard).not.toContainText(ready.name)
  expect([detail.message,blocked.message].join(' ')).toMatch(/正在下载 ZIP 结果：[1-9][0-9.]* KB/)
  const generation=(await renderer.evaluate(()=>window.shiliao!.libraries.snapshot())).generation
  const config=(await renderer.evaluate(g=>window.shiliao!.imports.defaults!(g),generation)).config
  const submitted=await renderer.evaluate(({generation,id,config,model})=>window.shiliao!.catalogue.submitProcess!(generation,[id],'ocr',{ingestion:config,service_revisions:{[model.id]:model.revision},remote_confirmed:true},crypto.randomUUID().replace(/-/g,'')),{generation,id:blocked.document_id!,config,model})
  expect(submitted.accepted_count).toBe(1)
  const second=submitted.tasks[0]!
  await expect.poll(async()=>(await renderer.evaluate(id=>window.shiliao!.tasks.snapshot(id),second.task_id!)).phase).toBe('resource_wait')
  await renderer.locator('.document-task-list').screenshot({path:path.join(boundary,'slow-download-visible.png')})
  const started=Date.now();await firstCard.getByRole('button',{name:'取消文献 Combined sources',exact:true}).click()
  await expect.poll(()=>[...jobs.values()].find(job=>job.label==='SourceB')?.downloads,{timeout:4_000}).toBe(2)
  expect(Date.now()-started).toBeLessThan(4_000);expect(slowBytes).toBeLessThan(65536)
  await expect.poll(async()=>(await renderer.evaluate(id=>window.shiliao!.tasks.snapshot(id),second.task_id!)).state,{timeout:20_000}).toBe('done')
  expect(posts).toBe(2);expect(puts).toBe(2);expect(errors).toEqual([])
  detail=await renderer.evaluate(id=>window.shiliao!.tasks.snapshot(id),second.task_id!)
  expect(detail.files!.find(file=>file.file_id===blocked.file_id)).toMatchObject({completed:4,total:4,failed:0,state:'done'})
  const pages=JSON.parse(py("import sqlite3,json,sys;c=sqlite3.connect(sys.argv[1]);print(json.dumps([list(r) for r in c.execute('SELECT d.title,p.page_no,p.ocr_status,p.ocr_text FROM pages p JOIN documents d ON d.id=p.document_id ORDER BY d.title,p.page_no')]));c.close()",path.join(boundary,'下载续传合成库/library.sqlite3'))) as Array<[string,number,string,string]>
  expect(pages).toHaveLength(5)
  expect(pages.map(([title,number,status])=>[title,number,status])).toEqual([1,2,3,4,5].map(number=>['Combined sources',number,'done']))
  expect(pages.map(([, , ,text])=>text)).toEqual(['SourceA physical 1',...Array.from({length:4},(_,index)=>`SourceB physical ${index+1}`)])
  await info.attach('低速下载取消与同源恢复',{body:JSON.stringify({posts,puts,slowBytes,downloads:[...jobs.values()].map(job=>({source:job.label,downloads:job.downloads}))}),contentType:'application/json'})
 }finally{release=true;for(const timer of timers)clearInterval(timer);server.closeAllConnections();await new Promise<void>(r=>server.close(()=>r()))}
})
