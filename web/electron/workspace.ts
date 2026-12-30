import { constants, promises as fs } from 'node:fs'
import path from 'node:path'
import { validateWorkspaceV2 } from '../src/domain/dockviewState'

const MAX_BYTES = 2 * 1024 * 1024

export class WorkspaceStore {
  private readonly file: string
  private readonly modernFile: string
  private writes: Promise<void> = Promise.resolve()
  private pumping = false
  private lastError: unknown
  private pending: { file: string; encoded: string; waiters: Array<{ resolve: (result: { saved: boolean }) => void; reject: (error: unknown) => void }> } | undefined
  constructor(private readonly root: string, private readonly legacyFile?: string) {
    this.file = path.join(root, 'workspace-layout.v1.json')
    this.modernFile = path.join(root, 'workspace-layout.v2.json')
  }

  async load(): Promise<{ values: unknown | null; warning: string }> {
    await this.flush()
    let modernWarning = ''
    try {
      const raw = await fs.readFile(this.modernFile, 'utf8')
      if (Buffer.byteLength(raw, 'utf8') > MAX_BYTES) throw new Error('工作区状态超过 2 MiB')
      const values = JSON.parse(raw)
      values.layout = validateWorkspaceV2(values?.layout)
      return { values, warning: '' }
    } catch (error: any) {
      if (error?.code !== 'ENOENT') {
        try { await fs.rename(this.modernFile, `${this.modernFile}.invalid-${Date.now()}`) } catch { /* keep the original if quarantine fails */ }
        modernWarning = '新版工作区无法读取，已保留文件并尝试恢复原布局。'
      }
    }
    try {
      const raw = await fs.readFile(this.file, 'utf8')
      if (Buffer.byteLength(raw, 'utf8') > MAX_BYTES) throw new Error('工作区状态超过 2 MiB')
      const values = JSON.parse(raw)
      if (!values || typeof values !== 'object') throw new Error('工作区状态不是对象')
      return { values, warning: modernWarning }
    } catch (error: any) {
      if (error?.code === 'ENOENT') { const legacy = await this.loadLegacy(); return { ...legacy, warning: [modernWarning, legacy.warning].filter(Boolean).join(' ') } }
      const backup = `${this.file}.invalid-${Date.now()}`
      try { await fs.rename(this.file, backup) } catch { /* preserve best effort */ }
      return { values: null, warning: `工作区状态无效，已保留原文件：${String(error?.message || error)}` }
    }
  }

  async relocateLibrary(oldPath:string,newPath:string,uuid?:string){
    const result=await this.load()
    if(!result.values)return
    const old=path.resolve(oldPath).toLowerCase()
    const replace=(value:unknown):void=>{
      if(!value || typeof value!=='object')return
      const item=value as Record<string,unknown>
      if(typeof item.libraryPath==='string' && path.resolve(item.libraryPath).toLowerCase()===old
        &&(typeof item.libraryUuid!=='string'||item.libraryUuid===uuid))item.libraryPath=newPath
      for(const entry of Object.values(item))if(entry && typeof entry==='object')replace(entry)
    }
    replace(result.values)
    await this.save(result.values)
  }
  private async loadLegacy(): Promise<{ values: unknown | null; warning: string }> {
    if (!this.legacyFile) return { values: null, warning: '' }
    try {
      const preferences = JSON.parse(await fs.readFile(this.legacyFile, 'utf8'))
      return { values: { layout: null, preferences }, warning: '已读取旧版界面偏好，保存后完成迁移。' }
    } catch (error: any) {
      if (error?.code === 'ENOENT') return { values: null, warning: '' }
      return { values: null, warning: `旧版界面偏好无法迁移，原文件未修改：${String(error?.message || error)}` }
    }
  }

  async save(values: unknown): Promise<{ saved: boolean }> {
    const layout = (values as { layout?: { version?: number; engine?: string; sessionTabs?: unknown; dockview?: unknown } } | null)?.layout
    const modern = layout?.version === 2
    const normalized = modern ? { ...values as object, layout: validateWorkspaceV2(layout) } : values
    const encoded = JSON.stringify(normalized, null, 2)
    if (Buffer.byteLength(encoded, 'utf8') > MAX_BYTES) throw new Error('工作区状态超过 2 MiB')
    return new Promise((resolve, reject) => {
      const waiters = this.pending?.waiters ?? []
      waiters.push({ resolve, reject })
      this.pending = { file: modern ? this.modernFile : this.file, encoded, waiters }
      if (!this.pumping) { this.pumping = true; this.writes = this.drain() }
    })
  }

  private async drain(): Promise<void> {
    try {
      while (this.pending) {
        const next = this.pending
        this.pending = undefined
        try {
          await fs.mkdir(this.root, { recursive: true })
          if (next.file === this.modernFile) {
            try { await fs.copyFile(this.file, path.join(this.root, 'workspace-layout.v1.before-dockview.json'), constants.COPYFILE_EXCL) }
            catch (error: any) { if (!['ENOENT', 'EEXIST'].includes(error?.code)) throw error }
          }
          const partial = `${next.file}.partial`
          await fs.writeFile(partial, next.encoded, 'utf8')
          await fs.rename(partial, next.file)
          this.lastError = undefined
          next.waiters.forEach(waiter => waiter.resolve({ saved: true }))
        } catch (error) {
          this.lastError = error
          next.waiters.forEach(waiter => waiter.reject(error))
        }
      }
    } finally { this.pumping = false }
  }

  async flush(): Promise<void> {
    do { await this.writes } while (this.pumping || this.pending)
    if (this.lastError) throw this.lastError
  }
}
