import { promises as fs } from 'node:fs'
import path from 'node:path'
import type { TaskConcurrencyPreference } from './contracts'

export function concurrencyPreference(value:unknown):TaskConcurrencyPreference {
  if(!value||typeof value!=='object'||Array.isArray(value))throw new Error('任务并发设置无效。')
  const record=value as Record<string,unknown>
  if(record.mode==='auto'&&Object.keys(record).every(key=>key==='mode'))return {mode:'auto'}
  if(record.mode==='manual'&&Object.keys(record).every(key=>['mode','limit'].includes(key))&&typeof record.limit==='number'&&Number.isInteger(record.limit)&&record.limit>=1&&record.limit<=4)return {mode:'manual',limit:record.limit}
  throw new Error('任务并发数必须为自动或 1–4。')
}

// A separate user preference survives library switches, workspace saves and
// sidecar restarts. Only the narrow concurrency DTO is persisted here.
export class TaskSettingsStore {
  private readonly file:string
  private writes:Promise<void>=Promise.resolve()
  constructor(private readonly root:string){this.file=path.join(root,'task-settings.v1.json')}
  async load():Promise<TaskConcurrencyPreference>{
    await this.flush()
    try{
      const stat=await fs.stat(this.file)
      if(stat.size>4096)throw new Error('设置文件过大')
      return concurrencyPreference(JSON.parse(await fs.readFile(this.file,'utf8')))
    }catch(error:any){
      if(error?.code!=='ENOENT')try{await fs.rename(this.file,`${this.file}.invalid-${Date.now()}`)}catch{/* preserve original on access failure */}
      return {mode:'auto'}
    }
  }
  async save(value:TaskConcurrencyPreference):Promise<void>{
    const encoded=JSON.stringify(concurrencyPreference(value))+'\n'
    this.writes=this.writes.catch(()=>{}).then(async()=>{
      await fs.mkdir(this.root,{recursive:true})
      const partial=this.file+'.partial'
      await fs.writeFile(partial,encoded,'utf8')
      await fs.rename(partial,this.file)
    })
    await this.writes
  }
  async flush():Promise<void>{await this.writes}
}
