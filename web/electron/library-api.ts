import { dialog, type BrowserWindow } from 'electron'
import { promises as fs } from 'node:fs'
import path from 'node:path'
import crypto from 'node:crypto'
import type { PathGrant, LibrarySnapshot,RecentLibrary } from './contracts'
import type { SidecarClient } from './sidecar'

type Granted=PathGrant&{path:string}
export class LibraryApi {
  private grants=new Map<string,Granted>()
  private testSelections=new Map<PathGrant['kind'],PathGrant[]>()
  private recentEntries=new Map<string,string>()
  private recentWrites:Promise<void>=Promise.resolve()
  private recentWarningGeneration = ''
  constructor(
    private readonly root: string,
    private readonly window: () => BrowserWindow | null,
    private readonly client: () => SidecarClient | null,
    private readonly opened: () => void = () => {},
  ) {}
  private async grant(input:string,kind:PathGrant['kind']):Promise<PathGrant>{
    const real=await fs.realpath(input);const stat=await fs.stat(real)
    if(kind==='file'||kind==='model-config'?!stat.isFile():!stat.isDirectory())throw new Error('所选路径类型不正确。')
    const value={id:crypto.randomUUID(),name:path.basename(real),displayPath:real,kind,path:real}
    this.grants.set(value.id,value);while(this.grants.size>51_024)this.grants.delete(this.grants.keys().next().value!)
    const {path:_path,...publicGrant}=value;return publicGrant
  }
  private get(id:unknown,kinds:PathGrant['kind'][]):Granted{
    if(typeof id!=='string'||!this.grants.has(id))throw new Error('路径授权无效，请重新选择。')
    const value=this.grants.get(id)!;if(!kinds.includes(value.kind))throw new Error('路径授权用途不正确。');return value
  }
  call<T>(method: string, params: Record<string, unknown> = {}): Promise<T> {
    const client = this.client()
    if (!client) throw new Error('Python 后端未连接。')
    // Two sequential TLS probes (API and upload), including route discovery and DNS.
    const timeoutMs = method === 'task.batch' ? 180_000 : method === 'services.check-mineru-direct' ? 30_000 : 20_000
    return client.call<T>(method, params, timeoutMs)
  }
  async chooseLibrary(mode:unknown){
    if(!['create','open'].includes(String(mode)))throw new Error('库选择方式无效。')
    const kind=mode==='create'?'parent':'library';const queued=this.testSelections.get(kind);if(process.env.SK_ELECTRON_TEST==='1'&&queued?.length){this.testSelections.delete(kind);return queued[0]}
    const owner=this.window();if(!owner)throw new Error('窗口不可用。')
    const result=await dialog.showOpenDialog(owner,{title:mode==='create'?'选择新资料库的父目录':'打开已有资料库',properties:['openDirectory']})
    return result.canceled?null:this.grant(result.filePaths[0],mode==='create'?'parent':'library')
  }
  async chooseSources(mode:unknown){
    if(!['files','directory'].includes(String(mode)))throw new Error('资料选择方式无效。')
    const kind=mode==='files'?'file':'source-directory';const queued=this.testSelections.get(kind);if(process.env.SK_ELECTRON_TEST==='1'&&queued?.length){this.testSelections.delete(kind);return queued}
    const owner=this.window();if(!owner)throw new Error('窗口不可用。')
    const result=await dialog.showOpenDialog(owner,{title:'选择保留原件并复制入库的资料',properties:mode==='files'?['openFile','multiSelections']:['openDirectory'],filters:mode==='files'?[{name:'史料文件',extensions:['pdf','png','jpg','jpeg','tif','tiff','txt','md','docx']},{name:'所有文件',extensions:['*']}]:undefined})
    const grants:PathGrant[]=[];if(!result.canceled)for(const item of result.filePaths)grants.push(await this.grant(item,mode==='files'?'file':'source-directory'))
    return grants
  }
  async open(id: unknown) {
    const grant = this.get(id, ['library'])
    const library = await this.call<LibrarySnapshot>('library.open', { path: grant.path })
    return this.acceptOpened(library, grant.path)
  }
  async chooseTables(generation: string) {
    const owner = this.window()
    if (!owner) throw new Error('桌面窗口不可用。')
    const queued = this.testSelections.get('file')
    let paths: string[]
    if (process.env.SK_ELECTRON_TEST === '1' && queued?.length) {
      this.testSelections.delete('file')
      paths = queued.map(item => this.get(item.id, ['file']).path)
    } else {
      const choice = await dialog.showOpenDialog(owner, {
        title: '选择一份或两份目录表', properties: ['openFile', 'multiSelections'],
        filters: [{ name: '目录表与题录', extensions: ['xlsx','csv','tsv','json','jsonl','md','markdown','yaml','yml'] }],
      })
      if (choice.canceled || !choice.filePaths.length) return null
      paths = choice.filePaths
    }
    if (paths.length > 2) throw new Error('一次最多选择两份目录表。')
    return this.call('catalogue.admin', { generation, operation: 'table-select', args: { paths } })
  }

  // The sidecar has already switched sessions. A preference write must not
  // leave the renderer or original-file grants pointing at the previous one.
  private async acceptOpened(library: LibrarySnapshot, selected?: string) {
    this.opened()
    try {
      await this.applyMaintenance(library.path !== selected ? selected : undefined, library.path ?? selected)
    } catch {
      this.recentWarningGeneration = library.generation
    }
    return this.withRecentWarning(library)
  }

  private withRecentWarning(library: LibrarySnapshot) {
    if (this.recentWarningGeneration !== library.generation) return library
    return { ...library, warnings: [...library.warnings, '资料库已打开，但未能保存最近使用记录。'] }
  }

  async snapshot() {
    return this.withRecentWarning(await this.call<LibrarySnapshot>('library.snapshot'))
  }
  async importModelConfig(method='models.import'){
    const owner=this.window();if(!owner)throw new Error('窗口不可用。')
    const queued=this.testSelections.get('model-config');let grant
    if(process.env.SK_ELECTRON_TEST==='1'&&queued?.length){this.testSelections.delete('model-config');grant=queued[0]}
    else {const result=await dialog.showOpenDialog(owner,{title:'选择本地模型配置 TOML',properties:['openFile'],filters:[{name:'模型配置',extensions:['toml']}]});if(result.canceled)return null;grant=await this.grant(result.filePaths[0],'model-config')}
    return this.call(method,{path:this.get(grant.id,['model-config']).path})
  }
  async dropSources(paths:unknown){
    if(!Array.isArray(paths)||!paths.length||paths.length>50_000||paths.some(value=>typeof value!=='string'||value.length>32768||!path.isAbsolute(value)||value.includes('\0')))throw new Error('拖放来源无效或超过 50000 项。')
    const grants:PathGrant[]=[]
    for(const input of [...new Set<string>(paths)]){
      const real=await fs.realpath(input),stat=await fs.stat(real)
      if(!stat.isFile()&&!stat.isDirectory())throw new Error('只能拖入普通文件或目录。')
      grants.push(await this.grant(real,stat.isDirectory()?'source-directory':'file'))
    }
    return grants
  }
  async create(parentId: unknown, name: unknown) {
    if (typeof name !== 'string') throw new Error('库名称无效。')
    const grant = this.get(parentId, ['parent'])
    const library = await this.call<LibrarySnapshot>('library.create', { parent: grant.path, name })
    return this.acceptOpened(library)
  }
  async openStartup(input:string){const grant=await this.grant(input,'library');return this.open(grant.id)}
  async preflight(ids:unknown,generation:unknown,reusePlanId?:unknown,folderMode?:unknown,measureOcr?:unknown){
    if(!Array.isArray(ids)||!ids.length||ids.length>50_000||typeof generation!=='string')throw new Error('预检参数无效或超过 50000 项。')
    if(folderMode!==undefined&&!['by_subfolder','by_file','single_doc'].includes(String(folderMode)))throw new Error('目录拆篇方式无效。')
    const sources=ids.map((id)=>{const item=this.get(id,['file','source-directory']);return{path:item.path,kind:item.kind==='file'?'file':'directory',...(folderMode ? {grant_id:id} : {})}})
    if(reusePlanId!==undefined&&(typeof reusePlanId!=='string'||!/^[a-f0-9]{32}$/.test(reusePlanId)))throw new Error('原预检编号无效。')
    if(measureOcr !== undefined && typeof measureOcr !== 'boolean')throw new Error('用量估算选项无效。')
    const common = {generation,...(reusePlanId ? {reuse_plan_id:reusePlanId} : {}),...(folderMode ? {folder_mode:folderMode} : {}),...(measureOcr ? {measure_ocr:true} : {})}
    if (sources.length <= 128 && Buffer.byteLength(JSON.stringify(sources)) < 2_000_000) {
      return this.call('import.preflight',{...common,sources})
    }
    const key = crypto.randomUUID().replaceAll('-', '')
    let offset = 0
    while (offset < sources.length) {
      let part = sources.slice(offset, offset + 512)
      while (Buffer.byteLength(JSON.stringify(part)) > 2_000_000) part = part.slice(0, Math.ceil(part.length / 2))
      await this.call('import.source-window', {generation,key,offset,sources:part})
      offset += part.length
    }
    return this.call('import.preflight',{...common,source_key:key,source_count:sources.length})
  }
  async applyMaintenance(oldPath:string|undefined,newPath:string|undefined){
    if(!oldPath&&!newPath)return
    await this.changeRecent(values=>{
      const paths=values.filter(item=>![oldPath,newPath].some(used=>used&&item.toLowerCase()===used.toLowerCase()))
      return (newPath?[newPath,...paths]:paths).slice(0,15)
    })
  }
  private async readRecent():Promise<string[]>{try{const values=JSON.parse(await fs.readFile(path.join(this.root,'recent-libraries.v1.json'),'utf8'));return Array.isArray(values)?values.filter(item=>typeof item==='string'&&item.length>0).slice(0,15):[]}catch{return[]}}
  private async changeRecent(update:(values:string[])=>string[]):Promise<void>{
    this.recentWrites=this.recentWrites.catch(()=>{}).then(async()=>{const values=update(await this.readRecent());const file=path.join(this.root,'recent-libraries.v1.json');await fs.mkdir(this.root,{recursive:true});await fs.writeFile(file+'.partial',JSON.stringify(values,null,2),'utf8');await fs.rename(file+'.partial',file)})
    await this.recentWrites
  }
  async recent(){
    await this.recentWrites;const result:RecentLibrary[]=[]
    for(const input of await this.readRecent()){
      let item:RecentLibrary
      try{item={...await this.grant(input,'library'),available:true}}
      catch{item={id:crypto.randomUUID(),name:path.basename(input)||input,displayPath:input,kind:'library',available:false,unavailableReason:'路径已失效或不可访问'}}
      this.recentEntries.set(item.id,input);result.push(item)
    }
    while(this.recentEntries.size>512)this.recentEntries.delete(this.recentEntries.keys().next().value!)
    return result
  }
  async forgetRecent(id:unknown){
    if(typeof id!=='string'||!this.recentEntries.has(id))throw new Error('最近记录引用已失效，请刷新。')
    const input=this.recentEntries.get(id)!;await this.changeRecent(values=>values.filter(value=>value.toLowerCase()!==input.toLowerCase()));this.recentEntries.delete(id);return{removed:true}
  }
  async registerForTest(paths:unknown,kind:PathGrant['kind']){
    const boundary=process.env.SK_ELECTRON_TEST_ROOT
    if(process.env.SK_ELECTRON_TEST!=='1'||!boundary||!Array.isArray(paths)||!['parent','library','file','source-directory','model-config'].includes(kind))throw new Error('测试路径授权不可用。')
    const root=await fs.realpath(boundary);const result:PathGrant[]=[]
    for(const input of paths){if(typeof input!=='string')throw new Error('测试路径无效。');const real=await fs.realpath(input);const relative=path.relative(root,real);if(relative.startsWith('..')||path.isAbsolute(relative))throw new Error('测试路径越界。');result.push(await this.grant(real,kind))}
    this.testSelections.set(kind,result);return result
  }
}
