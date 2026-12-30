import { EventEmitter } from 'node:events'
import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { createInterface } from 'node:readline'
import { existsSync } from 'node:fs'
import path from 'node:path'
import crypto from 'node:crypto'
import { PROTOCOL_VERSION, type TaskSnapshot } from './contracts'

type Pending = { resolve: (value: unknown) => void; reject: (error: Error) => void; timer: NodeJS.Timeout; cleanup: () => void }
type ReadOptions = { requestId?: string; signal?: AbortSignal }

export class SidecarClient extends EventEmitter {
  private child: ChildProcessWithoutNullStreams | null = null
  private pending = new Map<string, Pending>()
  private intentional = false

  constructor(private readonly repository: string, private readonly packagedExecutable?: string) { super() }

  private pythonCommand(): { command: string; args: string[] } {
    if (this.packagedExecutable) return { command: this.packagedExecutable, args: [] }
    const explicit = process.env.SK_PYTHON?.trim()
    const venv = path.join(this.repository, '.venv', 'Scripts', 'python.exe')
    const command = explicit || (existsSync(venv) ? venv : '')
    if (!command) throw new Error('未找到 Python sidecar；请设置 SK_PYTHON 或创建 .venv。')
    return { command, args: ['-X', 'utf8', '-m', 'gui.electron_sidecar'] }
  }

  async start(): Promise<void> {
    if (this.child) return
    this.intentional = false
    const { command, args } = this.pythonCommand()
    const localPython=process.env.SK_MODEL_PYTHON||(existsSync(path.join(this.repository,'.venv','Scripts','python.exe'))?path.join(this.repository,'.venv','Scripts','python.exe'):!this.packagedExecutable?command:'')
    const child = spawn(command, args, { cwd: this.repository, windowsHide: true,
      env: { ...process.env, PYTHONUTF8: '1',SK_REPOSITORY_ROOT:this.repository,SK_MODEL_PYTHON:localPython,...(this.packagedExecutable?{SK_OCR_MODE:'external'}:{}) }, stdio: ['pipe', 'pipe', 'pipe'] })
    this.child = child
    child.stderr.on('data', (chunk) => this.emit('log', String(chunk)))
    createInterface({ input: child.stdout }).on('line', (line) => this.acceptLine(line))
    child.once('exit', (code, signal) => {
      this.child = null
      for (const pending of this.pending.values()) { clearTimeout(pending.timer); pending.cleanup(); pending.reject(new Error('Python sidecar 已退出。')) }
      this.pending.clear(); this.emit('exit', { code, signal, intentional: this.intentional })
    })
    child.once('error', (error) => this.emit('error', error))
    await this.call('host.hello', {}, 8_000)
  }

  private acceptLine(line: string): void {
    if (Buffer.byteLength(line, 'utf8') > 4 * 1024 * 1024) { this.emit('protocolError', new Error('sidecar 帧超过 4 MiB')); return }
    let message: any
    try { message = JSON.parse(line) } catch { this.emit('protocolError', new Error('sidecar 返回无效 JSON')); return }
    if (message?.v !== PROTOCOL_VERSION) { this.emit('protocolError', new Error('sidecar 协议版本不兼容')); return }
    if (typeof message.event === 'string') { this.emit(message.event, message.payload); return }
    const pending = this.pending.get(message.id)
    if (!pending) return
    clearTimeout(pending.timer); pending.cleanup(); this.pending.delete(message.id)
    if (message.ok) pending.resolve(message.result)
    else pending.reject(Object.assign(new Error(message.error?.message || 'sidecar 请求失败'), { code: message.error?.code, retryable: Boolean(message.error?.retryable), details: message.error?.details }))
  }

  call<T>(method: string, params: Record<string, unknown> = {}, timeoutMs = 5_000, options: ReadOptions = {}): Promise<T> {
    if (!this.child?.stdin.writable) return Promise.reject(new Error('Python sidecar 未连接。'))
    const reading = method === 'reader.page' || method === 'catalogue.page' || method === 'reader.analysis'
      || method === 'catalogue.query' || method === 'vector.status' || method === 'catalogue.preview-embed'
    const vectoring = method === 'vector.search' || method === 'vector.maintenance'
    const zoteroWriting = method === 'zotero.commit-create' || method === 'zotero.commit-update'
    const cancellable = reading || vectoring || zoteroWriting
    if (options.signal && !cancellable) return Promise.reject(new Error('只有正文读取、全目查询、向量检索和 Zotero 书目写入支持请求取消。'))
    if (options.signal?.aborted) return Promise.reject(Object.assign(new Error(vectoring ? '向量检索已取消。' : '读取已取消。'), { name: 'AbortError', code: 'cancelled' }))
    const id = crypto.randomUUID()
    const requestId = cancellable ? String(options.requestId ?? params.request_id ?? id) : ''
    if (cancellable && !/^[A-Za-z0-9_.:-]{1,128}$/.test(requestId)) return Promise.reject(new Error('请求 ID 无效。'))
    const wireParams = cancellable ? { ...params, request_id: requestId } : params
    return new Promise<T>((resolve, reject) => {
      const cleanup = () => options.signal?.removeEventListener('abort', abort)
      const cancelMethod = zoteroWriting ? 'zotero.cancel' : vectoring ? 'vector.cancel' : 'reader.cancel'
      const cancelBackend = () => { if (cancellable && this.child?.stdin.writable) void this.call(cancelMethod, { request_id: requestId }, 2_000).catch(() => {}) }
      const abort = () => {
        if (!this.pending.delete(id)) return
        clearTimeout(timer); cleanup(); cancelBackend()
        reject(Object.assign(new Error(vectoring ? '向量检索已取消。' : '读取已取消。'), { name: 'AbortError', code: 'cancelled' }))
      }
      const timer = setTimeout(() => {
        this.pending.delete(id); cleanup(); cancelBackend()
        reject(Object.assign(new Error(`sidecar 请求超时：${method}`), { code: 'timeout' }))
      }, timeoutMs)
      this.pending.set(id, { resolve: resolve as (value: unknown) => void, reject, timer, cleanup })
      options.signal?.addEventListener('abort', abort, { once: true })
      this.child!.stdin.write(JSON.stringify({ v: PROTOCOL_VERSION, id, method, params: wireParams }) + '\n', 'utf8')
    })
  }

  callCancellable<T>(method: 'reader.page' | 'catalogue.page' | 'reader.analysis' | 'catalogue.query' | 'vector.search' | 'vector.maintenance' | 'zotero.commit-create' | 'zotero.commit-update', params: Record<string, unknown>, options: ReadOptions = {}, timeoutMs = 20_000): Promise<T> {
    return this.call<T>(method, params, timeoutMs, options)
  }

  taskStart = () => this.call<TaskSnapshot>('task.start')
  taskSnapshot = () => this.call<TaskSnapshot>('task.snapshot')
  taskCancel = () => this.call<TaskSnapshot>('task.cancel')

  async shutdown(): Promise<void> {
    if (!this.child) return
    this.intentional = true
    try { while(this.child){const result:any=await this.call('host.shutdown',{},20_000);if(result.stopped!==false)break;await new Promise(resolve=>setTimeout(resolve,500))} } catch { /* process may already be gone */ }
    const child = this.child
    if (child) { child.stdin.end(); setTimeout(() => child.kill(), 2_000).unref() }
  }
}
