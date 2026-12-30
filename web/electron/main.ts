import { app, BrowserWindow, dialog, clipboard, ipcMain, Menu, net, protocol, session, Tray } from 'electron'
import path from 'node:path'
import crypto from 'node:crypto'
import { pathToFileURL } from 'node:url'
import { promises as fs } from 'node:fs'
import type { ReadStream } from 'node:fs'
import { appendFileSync, mkdirSync, existsSync } from 'node:fs'
import { SidecarClient } from './sidecar'
import { NativeViewCoordinator } from './native-views'
import { installWindowShortcuts, observeFullScreen, runWindowMenu } from './window-menu'
import { WorkspaceStore } from './workspace'
import { TaskSettingsStore, concurrencyPreference } from './task-settings'
import { LibraryApi } from './library-api'
import { directRows, documentIds, largeSelection, receipt, runAdmission, submitLarge } from './admission'
import type { LibrarySnapshot, HostBootstrap, NativeViewRect, TaskSnapshot, WindowMenuAction } from './contracts'
import { READER_OPERATIONS } from './reader-contracts'
import { SourceGrantCache, sourceResponse } from './source-resource'

declare const MAIN_WINDOW_VITE_DEV_SERVER_URL: string | undefined
declare const MAIN_WINDOW_VITE_NAME: string
// Electron 44 运行时提供此诊断方法，公开声明未包含；不用常量伪造安全状态。
type DiagnosticWebContents=Electron.WebContents&{getLastWebPreferences?:()=>Electron.WebPreferences}

protocol.registerSchemesAsPrivileged([{ scheme: 'app', privileges: {
  standard: true, secure: true, supportFetchAPI: true, corsEnabled: false } }])
// Electron 40+ no longer cooperates with Playwright's _electron launcher on
// Windows. A fixed loopback CDP port is enabled only by the test harness.
if(process.env.SK_ELECTRON_TEST==='1'&&process.env.SK_ELECTRON_TEST_PORT)app.commandLine.appendSwitch('remote-debugging-port',process.env.SK_ELECTRON_TEST_PORT)
if(process.argv.includes('--demo'))process.env.SK_ELECTRON_DEMO='1'

const checkoutCandidate=path.resolve(path.dirname(app.getPath('exe')),'../../..')
const repository = process.env.SK_REPOSITORY_ROOT || (app.isPackaged ? existsSync(path.join(checkoutCandidate,'src','model_worker.py'))&&existsSync(path.join(checkoutCandidate,'.venv','Scripts','python.exe'))?checkoutCandidate:process.resourcesPath : path.resolve(process.cwd(), '..'))
const localRoot = process.env.SK_ELECTRON_USER_DATA || (process.env.LOCALAPPDATA ? path.join(process.env.LOCALAPPDATA, 'ShiliaoKB', 'electron') : path.join(app.getPath('userData'), 'electron'))
app.setPath('userData', localRoot)
mkdirSync(localRoot,{recursive:true})
const hostLog=path.join(localRoot,'electron-host.log')
function log(message:string):void{try{appendFileSync(hostLog,`${new Date().toISOString()} ${message}\n`,'utf8')}catch{/* diagnostics must not crash host */}}
log('module loaded')

let mainWindow: BrowserWindow | null = null
let tray: Tray | null = null
let nativeViews: NativeViewCoordinator | null = null
let sidecar: SidecarClient | null = null
let sidecarHello: any = null
let hostError = ''
let task: TaskSnapshot = { task_id: null, state: 'idle', sequence: 0, completed: 0, total: 60, message: '尚未运行合成后台任务' }
let quitting = false
let shutdownStarted = false
const crashes: number[] = []
const libraries = new LibraryApi(localRoot, () => mainWindow, () => sidecar, () => {
  startupLibraryError = ''
  invalidateSources()
})
const sourceGrants=new SourceGrantCache()
let sourceEpoch = 0
let maintenanceStarting = false
let maintenanceTask: string|null = null
const finishedDuringAdmission = new Set<string>()
const maintenanceTerminal = new Set(['done', 'failed', 'partial', 'cancelled', 'interrupted'])
const sourceStreams = new Set<ReadStream>()
function invalidateSources() {
  sourceEpoch += 1
  sourceGrants.clear()
  for (const stream of sourceStreams) stream.destroy()
}
async function drainSources() {
  // Freeze in-flight reads before a filesystem change, but keep existing
  // grants if the operation is cancelled, rejected or only creates a copy.
  sourceEpoch += 1
  await Promise.all([...sourceStreams].map(stream=>new Promise<void>(resolve=>{
    if(stream.closed){resolve();return}
    stream.once('close',resolve)
    stream.destroy()
  })))
}
const maintenanceSelections=new Map<string,{kind:string;path:string}>()
function selectedMaintenance(id:unknown,kind:string) {
  const selection=typeof id==='string'?maintenanceSelections.get(id):undefined
  if(!selection || selection.kind!==kind)throw new Error('请通过应用的选择器选择维护文件或目录。')
  return selection.path
}
function maintenanceDestination(picked:unknown,name:unknown) {
  const parent=selectedMaintenance(picked,'parent')
  if(name===undefined || name==='')return parent
  if(typeof name!=='string' || name.trim()!==name || name.length>100 || /[<>:"/\\|?*\u0000-\u001f]/u.test(name)
    || name==='.' || name==='..' || name.endsWith('.') || /^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?$/i.test(name))
    throw new Error('请填写有效的新目录名。')
  return path.join(parent,name)
}
const taskSettings=new TaskSettingsStore(localRoot)
let concurrencyChanges:Promise<unknown>=Promise.resolve()
let startupLibraryError=''
const flushRequests = new Map<string, { resolve: () => void; reject: (error: Error) => void; timer: NodeJS.Timeout }>()
async function flushReaderWindow() {
  if (!mainWindow || mainWindow.webContents.isDestroyed() || mainWindow.webContents.isLoading()) return
  const id = crypto.randomUUID()
  await new Promise<void>((resolve, reject) => {
    const timer = setTimeout(() => { flushRequests.delete(id); reject(new Error('等待草稿保存超时，窗口保持打开。')) }, 15_000)
    flushRequests.set(id, { resolve, reject, timer })
    mainWindow!.webContents.send('reader:flush-request', id)
  })
}
function bootstrapData():HostBootstrap{return{mode:'electron',connected:Boolean(sidecar&&!hostError),renderer:'electron-chromium',version:sidecarHello?.app_version||__APP_VERSION__,trayReady:Boolean(tray),singleInstanceReady:true,protocol:sidecarHello?.protocol||1,error:hostError}}
function notifyHost(){mainWindow?.webContents.send('host:changed',bootstrapData())}
function stringParam(value:unknown){if(typeof value!=='string'||!value.length||value.length>1024)throw new Error('参数必须是有效字符串。');return value}
function offsetParam(value:unknown){if(value===undefined)return 0;if(typeof value!=='number'||!Number.isInteger(value)||value<0)throw new Error('分页参数无效。');return value}

const workspace = new WorkspaceStore(localRoot,
  process.env.SK_ELECTRON_TEST !== '1' && process.env.LOCALAPPDATA ? path.join(process.env.LOCALAPPDATA, 'ShiliaoKB', 'web-host', 'web-preferences.json') : undefined)

function csp(dev: boolean): string {
  return dev
    ? "default-src 'self' app: http://127.0.0.1:*; script-src 'self' 'unsafe-eval' app: http://127.0.0.1:*; worker-src 'self' app: blob:; style-src 'self' 'unsafe-inline' app: http://127.0.0.1:*; font-src 'self' app: blob: data: http://127.0.0.1:*; img-src 'self' data: app: blob:; connect-src 'self' app: http://127.0.0.1:* ws://127.0.0.1:*"
    : "default-src 'none'; script-src 'self' app: 'wasm-unsafe-eval'; worker-src 'self' app: blob:; style-src 'self' 'unsafe-inline' app:; font-src 'self' app: blob: data:; img-src 'self' data: app: blob:; connect-src 'self' app:; frame-src app:; object-src app:"
}

async function registerAppProtocol(): Promise<void> {
  protocol.handle('app', async (request) => {
    const url = new URL(request.url)
    if (url.hostname !== 'renderer') return new Response('Forbidden', { status: 403 })
    if(url.pathname.startsWith('/source-resource/')){
      if(maintenanceStarting||maintenanceTask)return new Response('资料库正在维护',{status:423})
      const epoch=sourceEpoch
      const grant=sourceGrants.get(url.pathname.slice('/source-resource/'.length));if(!grant)return new Response('Expired',{status:410})
      const real=await fs.realpath(grant.path)
      if (epoch !== sourceEpoch || maintenanceStarting || maintenanceTask) return new Response('Expired', { status: 410 })
      if(path.normalize(real).toLowerCase()!==path.normalize(grant.path).toLowerCase())return new Response('Forbidden',{status:403})
      return sourceResponse(real,grant.format,request,grant,stream=>{
        if(epoch!==sourceEpoch||maintenanceStarting||maintenanceTask)return false
        sourceStreams.add(stream)
        stream.once('close',()=>sourceStreams.delete(stream))
        return true
      })
    }
    let response: Response
    if (MAIN_WINDOW_VITE_DEV_SERVER_URL) {
      const target = new URL(`${url.pathname.slice(1)}${url.search}`, MAIN_WINDOW_VITE_DEV_SERVER_URL.endsWith('/') ? MAIN_WINDOW_VITE_DEV_SERVER_URL : `${MAIN_WINDOW_VITE_DEV_SERVER_URL}/`)
      response = await net.fetch(target.toString())
    } else {
      const root = path.resolve(__dirname, `../renderer/${MAIN_WINDOW_VITE_NAME}`)
      const target = path.resolve(root, url.pathname.slice(1) || 'index.html')
      if (target !== path.join(root, 'index.html') && !target.startsWith(`${root}${path.sep}`)) return new Response('Forbidden', { status: 403 })
      try { await fs.access(target) } catch { return new Response('Not found', { status: 404 }) }
      response = await net.fetch(pathToFileURL(target).toString())
    }
    const headers = new Headers(response.headers)
    headers.set('Content-Security-Policy', csp(Boolean(MAIN_WINDOW_VITE_DEV_SERVER_URL)))
    headers.set('X-Content-Type-Options', 'nosniff')
    return new Response(response.body, { status: response.status, headers })
  })
}

const productName = '水渠'
// Windows loads the multi-size ICO from disk, outside app.asar.
const appIconPath = app.isPackaged
  ? path.join(process.resourcesPath, 'shiliao.ico')
  : path.join(app.getAppPath(), 'public', 'shiliao.ico')

function refreshTray(): void {
  if (!tray) return
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: `显示${productName}`, click: () => showWindow() },
    { label: `任务：${task.state} · ${task.completed}/${task.total}`, enabled: false },
    { label: '停止任务', enabled: (task.active_count??(['running','stopping','pending'].includes(task.state)?1:0))>0, click: () => void sidecar?.taskCancel() },
    { type: 'separator' }, { label: '退出', click: () => { quitting = true; app.quit() } },
  ]))
}

function showWindow(): void { mainWindow?.show(); mainWindow?.restore(); mainWindow?.focus() }

function attachSidecar(client: SidecarClient): void {
  client.on('exit', invalidateSources)
  client.on('task.changed', (snapshot: TaskSnapshot) => publishTask(client, snapshot))
  client.on('log',(message:string)=>log(message.slice(0,4000)))
  client.on('error',(error:Error)=>{hostError=error.message;log(hostError);notifyHost()})
  client.on('exit', ({ intentional }) => { maintenanceTask=null; if(sidecar===client)sidecar=null;sidecarHello=null;if (intentional || quitting) return; hostError = 'Python 后端意外退出；正在恢复，写任务不会自动重放。';notifyHost(); const now = Date.now(); crashes.push(now); while (crashes.length && now - crashes[0] > 60_000) crashes.shift(); if (crashes.length <= 1) setTimeout(() => void startSidecar(), 1_000) })
  client.on('protocolError', (error: Error) => { hostError = error.message })
}

function publishTask(client: SidecarClient, snapshot: TaskSnapshot) {
  if (sidecar !== client) return
  if (snapshot.session_id !== task.session_id || snapshot.sequence >= task.sequence) task = snapshot
  if (snapshot.kind?.startsWith('library-') && maintenanceTerminal.has(snapshot.state)) {
    if (maintenanceStarting && snapshot.task_id) finishedDuringAdmission.add(snapshot.task_id)
    if (snapshot.task_id === maintenanceTask) maintenanceTask = null
    const result = snapshot.result
    const next = result?.library as LibrarySnapshot | undefined
    if (snapshot.state === 'done' && next) {
      startupLibraryError = ''
      invalidateSources()
      const old = typeof result?.oldPath === 'string' ? result.oldPath : undefined
      // Queue preference updates before the renderer requests the new list.
      // Do not delay this terminal event past a later task's sequence number.
      void libraries.applyMaintenance(old, next.path ?? undefined)
        .catch(() => log('库维护后的最近记录更新失败。'))
      if (old && next.path && snapshot.kind === 'library-migrate') {
        void workspace.relocateLibrary(old, next.path, next.libraryUuid ?? undefined)
          .catch(() => log('迁移后的工作区路径更新失败。'))
      }
    }
  }
  mainWindow?.webContents.send('task:changed', snapshot)
  refreshTray()
}

async function startSidecar(): Promise<void> {
  if (sidecar) return
  const executable = app.isPackaged && !process.env.SK_PYTHON ? path.join(process.resourcesPath, 'sidecar', 'shiliao-sidecar.exe') : undefined
  const client = new SidecarClient(repository, executable)
  sidecar = client; attachSidecar(client)
  try { log('sidecar starting');await client.start(); sidecarHello = await client.call('host.hello'); await client.call('task.set-concurrency',await taskSettings.load()); task = await client.taskSnapshot(); hostError = '';log('sidecar ready');refreshTray();notifyHost() }
  catch (error) { sidecar = null; hostError = error instanceof Error ? error.message : String(error);log(`sidecar failed: ${hostError}`) }
}

function assertSender(event: Electron.IpcMainInvokeEvent): void {
  if (!mainWindow || event.sender !== mainWindow.webContents || event.senderFrame!==mainWindow.webContents.mainFrame) throw new Error('拒绝未知 renderer 的 IPC。')
}

function registerIpc(): void {
  ipcMain.handle('window-menu:run', (event, action: WindowMenuAction) => {
    assertSender(event)
    if (!mainWindow || mainWindow.isDestroyed()) throw new Error('窗口不可用。')
    runWindowMenu(mainWindow, action)
  })
  ipcMain.handle('window-menu:is-full-screen', event => {
    assertSender(event)
    if (!mainWindow || mainWindow.isDestroyed()) throw new Error('窗口不可用。')
    return mainWindow.isFullScreen()
  })
  ipcMain.on('reader:flush-result', (event, id, error) => {
    if (event.sender !== mainWindow?.webContents || typeof id !== 'string') return
    const pending = flushRequests.get(id)
    if (!pending) return
    clearTimeout(pending.timer); flushRequests.delete(id)
    if (error) pending.reject(new Error(String(error).slice(0, 500)))
    else pending.resolve()
  })
  function idsParam(ids:unknown):number[]{if(!Array.isArray(ids)||!ids.length||ids.length>4096||ids.some(id=>!Number.isInteger(id)||id<1))throw new Error('文献目标无效');return ids}
  function submissionParam(value:unknown):string{if(typeof value!=='string'||!/^[a-f0-9]{32}$/.test(value))throw new Error('提交编号无效。');return value}
  function assignmentsParam(value:unknown){
    if(!Array.isArray(value)||value.length>4096||JSON.stringify(value).length>2_000_000)throw new Error('文献清单过大或无效。')
    for(const row of value){
      if(!row||typeof row!=='object'||Array.isArray(row)||Object.keys(row).some(key=>!['id','title','source_id','file_ids','group_id','body_source','metadata'].includes(key))||typeof row.id!=='string'||!row.id.length||row.id.length>128||typeof row.title!=='string'||row.title.length>500)throw new Error('文献清单无效。')
      for(const key of ['source_id','group_id'])if(row[key]!==undefined&&(typeof row[key]!=='string'||!row[key].length||row[key].length>128))throw new Error('文献归组无效。')
      if(row.file_ids!==undefined&&(!Array.isArray(row.file_ids)||row.file_ids.length>20000||row.file_ids.some((id:unknown)=>typeof id!=='string'||!id.length||id.length>128)))throw new Error('原件清单无效。')
      if(row.body_source!==undefined&&!['text','ocr'].includes(row.body_source))throw new Error('正文来源无效。')
    }
    return value
  }
  function processingParam(value:unknown){if(value!==undefined&&(!value||typeof value!=='object'||Array.isArray(value)||JSON.stringify(value).length>64000))throw new Error('业务设置无效。');return value}
  function engineParam(value:unknown){if(typeof value!=='string'||!['store','text','cpu','profile'].includes(value))throw new Error('导入引擎无效。');return value}
  ipcMain.handle('reader:request', async (event, operation, params, requestId) => {
    assertSender(event)
    if (!(READER_OPERATIONS as readonly string[]).includes(operation) || !params || typeof params !== 'object' || Array.isArray(params) || Buffer.byteLength(JSON.stringify(params)) > 3 * 1024 * 1024) throw new Error('阅读请求无效。')
    stringParam(params.generation)
    if (requestId !== undefined && (typeof requestId !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(requestId))) throw new Error('阅读请求标识无效。')
    const client = sidecar
    if (!client) throw new Error('Python 后端未连接。')
    const result: any = operation === 'page' || operation === 'hit-analysis'
      ? await client.callCancellable(operation === 'page' ? 'reader.page' : 'reader.analysis', params, { requestId }, operation === 'page' ? 20_000 : 120_000)
      : await libraries.call(`reader.${operation}`, params)
    if (/^(commit|restore|annotations-|outline-|labels-(set|apply)$)/.test(operation) && !operation.endsWith('list') && !result?.conflict) {
      mainWindow?.webContents.send('reader:changed', { generation: params.generation, docId: params.doc_id, pageId: params.page_id, kind: operation })
    }
    return result
  })
  ipcMain.handle('reader:cancel', (event, requestId) => {
    assertSender(event)
    if (typeof requestId !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(requestId)) throw new Error('阅读请求标识无效。')
    return libraries.call('reader.cancel', { request_id: requestId })
  })
  const vectorEnvelope = async <T>(work: () => Promise<T>) => {
    try { return { ok: true as const, result: await work() } }
    catch (error: any) {
      return {
        ok: false as const,
        error: {
          code: typeof error?.code === 'string' ? error.code : 'internal_error',
          message: error instanceof Error ? error.message : String(error),
          retryable: Boolean(error?.retryable),
          ...(error?.details && typeof error.details === 'object' ? { details: error.details } : {}),
        },
      }
    }
  }
  function scopeParam(scope: unknown): number[] | null {
    if (scope === null || scope === undefined) return null
    if (!Array.isArray(scope) || scope.length > 200000 || scope.some(id => !Number.isSafeInteger(id) || id < 1)) throw new Error('圈定范围无效。')
    return scope
  }
  function vectorFiltersParam(filters: unknown): Record<string, unknown> {
    if (filters === undefined || filters === null) return {}
    if (typeof filters !== 'object' || Array.isArray(filters) || JSON.stringify(filters).length > 16000) throw new Error('向量筛选参数无效。')
    return filters as Record<string, unknown>
  }
  ipcMain.handle('vector:status', (event, generation, filters, scope, progressive, cursor) => {
    assertSender(event)
    return vectorEnvelope(() => libraries.call('vector.status', {
      generation: stringParam(generation),
      filters: vectorFiltersParam(filters),
      scope: scopeParam(scope),
      ...(progressive === true ? { progressive, cursor: cursor == null ? null : stringParam(cursor) } : {}),
    }))
  })
  ipcMain.handle('vector:search', (event, request) => {
    assertSender(event)
    return vectorEnvelope(async () => {
      if (!request || typeof request !== 'object' || Array.isArray(request)) throw new Error('向量检索参数无效。')
      const generation = stringParam(request.generation)
      const requestId = request.requestId
      if (typeof requestId !== 'string' || !/^[A-Za-z0-9_.:-]{1,128}$/.test(requestId)) throw new Error('向量检索请求标识无效。')
      if (request.rankBy !== undefined && request.rankBy !== 'document' && request.rankBy !== 'passage') throw new Error('排名方式无效。')
      if (![10, 20, 50].includes(request.limit)) throw new Error('返回上限仅支持 10、20 或 50。')
      if (request.searchMode !== undefined && !['exact', 'fast'].includes(request.searchMode)) throw new Error('检索方式无效。')
      const client = sidecar
      if (!client) throw Object.assign(new Error('Python 后端未连接。'), { code: 'disconnected', retryable: true })
      // No remote options or draft text may travel with a cache read or a local rescan.
      if (request.rescanQueryId !== undefined || request.reuseQueryId !== undefined) {
        const rescan = request.rescanQueryId !== undefined
        const id = rescan ? request.rescanQueryId : request.reuseQueryId
        if (typeof id !== 'string' || !id.trim() || id.length > 128 ||
            (rescan && (request.reuseQueryId !== undefined || !request.searchMode))) {
          throw new Error('向量检索会话标识无效，请重新检索。')
        }
        return client.callCancellable('vector.search', {
          generation, limit: request.limit,
          ...(rescan ? { rescan_query_id: id, search_mode: request.searchMode }
            : { reuse_query_id: id, rank_by: request.rankBy ?? 'document' }),
        }, { requestId }, 45_000)
      }
      if (typeof request.query !== 'string' || request.query.length > 8000) throw new Error('查询文字格式无效。')
      const params: Record<string, unknown> = {
        generation,
        query: request.query,
        rank_by: request.rankBy ?? 'document',
        filters: vectorFiltersParam(request.filters),
        scope: scopeParam(request.scope),
        limit: request.limit,
      }
      if (request.rankBy === 'passage') {
        if (request.retrieval !== undefined && !['hybrid', 'vector'].includes(request.retrieval)) throw new Error('召回方式无效。')
        params.search_mode = request.searchMode ?? 'exact'
        params.retrieval = request.retrieval ?? 'vector'
        if (request.lexicalQuery !== undefined) {
          if (params.retrieval !== 'hybrid') throw new Error('仅混合检索可以指定关键词。')
          if (typeof request.lexicalQuery !== 'string' || request.lexicalQuery.length > 4000) throw new Error('全文关键词格式无效。')
          params.lexical_query = request.lexicalQuery
        }
        if (request.rerankServiceId !== undefined || request.allowRerank === true) {
          if (request.allowRerank !== true) throw new Error('尚未授权向重排服务发送查询与候选原文。')
          if (request.rerankLimit !== undefined && ![20, 50].includes(request.rerankLimit)) throw new Error('重排数量无效。')
          params.rerank_service_id = stringParam(request.rerankServiceId)
          params.rerank_revision = stringParam(request.rerankRevision)
          params.rerank_limit = request.rerankLimit ?? 20
          params.allow_rerank = true
        }
      }
      if (typeof request.expectedSpaceId === 'string') params.expected_space_id = request.expectedSpaceId
      if (typeof request.expectedServiceId === 'string') params.expected_service_id = request.expectedServiceId
      if (typeof request.expectedServiceRevision === 'string') params.expected_service_revision = request.expectedServiceRevision
      return await client.callCancellable('vector.search', params, { requestId }, 45_000)
    })
  })
  ipcMain.handle('vector:maintenance', (event, request) => {
    assertSender(event)
    return vectorEnvelope(async () => {
      const { generation, requestId, action, spaceId } = request ?? {}
      if (!['spaces', 'select', 'status', 'estimate', 'build', 'verify', 'remove'].includes(action) ||
          typeof requestId !== 'string' || !/^[A-Za-z0-9_.:-]{1,128}$/.test(requestId)) throw new Error('索引操作无效。')
      const client = sidecar
      if (!client) throw new Error('Python 后端未连接。')
      const params = {
        generation: stringParam(generation), action,
        ...(action === 'spaces' ? {} : { space_id: stringParam(spaceId) }),
      }
      return client.callCancellable('vector.maintenance', params, { requestId }, ['build', 'verify'].includes(action) ? 3_600_000 : 45_000)
    })
  })
  ipcMain.handle('vector:passages', (event, generation, queryId, target, offset = 0, limit = 5) => {
    assertSender(event)
    return vectorEnvelope(() => {
      const validTarget = typeof target === 'string'
        ? target.length <= 512 && target.trim().length > 0
        : Number.isSafeInteger(target) && target > 0
      if (!validTarget || !Number.isSafeInteger(limit) || limit < 1 || limit > 50) throw new Error('片段参数无效。')
      return libraries.call('vector.passages', {
        generation: stringParam(generation),
        query_id: stringParam(queryId),
        ...(typeof target === 'string' ? { group_id: target } : { doc_id: target }),
        offset: offsetParam(offset),
        limit,
      })
    })
  })
  ipcMain.handle('vector:cancel', (event, requestId) => {
    assertSender(event)
    if (typeof requestId !== 'string' || !/^[A-Za-z0-9_.:-]{1,128}$/.test(requestId)) throw new Error('向量检索请求标识无效。')
    return libraries.call('vector.cancel', { request_id: requestId })
  })
  function zoteroLibraryParam(value: unknown): Record<string, unknown> {
    if (value === undefined || value === null) return { type: 'user' }
    if (typeof value !== 'object' || Array.isArray(value)) throw new Error('Zotero 目标库参数无效。')
    const raw = value as Record<string, unknown>
    if (raw.type === 'user') return { type: 'user' }
    if (raw.type === 'group' && Number.isSafeInteger(raw.groupID) && (raw.groupID as number) >= 1) {
      return { type: 'group', groupID: raw.groupID }
    }
    throw new Error('Zotero 目标库参数无效。')
  }
  function zoteroObjectParam(value: unknown, maxBytes = 512_000): Record<string, unknown> | undefined {
    if (value === undefined || value === null) return undefined
    if (typeof value !== 'object' || Array.isArray(value) || Buffer.byteLength(JSON.stringify(value)) > maxBytes) {
      throw new Error('Zotero 参数对象无效或过大。')
    }
    return value as Record<string, unknown>
  }
  ipcMain.handle('zotero:status', event => {
    assertSender(event)
    return vectorEnvelope(() => libraries.call('zotero.status'))
  })
  ipcMain.handle('zotero:collections', (event, generation, library, instanceId) => {
    assertSender(event)
    return vectorEnvelope(() => libraries.call('zotero.collections', {
      generation: stringParam(generation), library: zoteroLibraryParam(library),
      instance_id: stringParam(instanceId),
    }))
  })
  ipcMain.handle('zotero:links', (event, generation, ids) => {
    assertSender(event)
    return vectorEnvelope(() => libraries.call('zotero.links', { generation: stringParam(generation), ids: idsParam(ids) }))
  })
  ipcMain.handle('zotero:search', (event, generation, docId, library, query, limit) => {
    assertSender(event)
    return vectorEnvelope(() => {
      idsParam([docId])
      if (query !== undefined && (typeof query !== 'string' || query.length > 500)) throw new Error('搜索词无效。')
      const params: Record<string, unknown> = {
        generation: stringParam(generation),
        doc_id: docId,
        library: zoteroLibraryParam(library),
      }
      if (query !== undefined) params.query = query
      if (limit !== undefined) {
        if (!Number.isSafeInteger(limit) || limit < 1 || limit > 100) throw new Error('搜索上限无效。')
        params.limit = limit
      }
      return libraries.call('zotero.search', params)
    })
  })
  ipcMain.handle('zotero:bind', (event, generation, docId, library, itemKey) => {
    assertSender(event)
    return vectorEnvelope(() => {
      idsParam([docId])
      return libraries.call('zotero.bind', {
        generation: stringParam(generation),
        doc_id: docId,
        library: zoteroLibraryParam(library),
        item_key: stringParam(itemKey),
      })
    })
  })
  ipcMain.handle('zotero:preview-create', (event, generation, ids, library, overrides, collection) => {
    assertSender(event)
    return vectorEnvelope(() => libraries.call('zotero.preview-create', {
      generation: stringParam(generation),
      ids: idsParam(ids),
      library: zoteroLibraryParam(library),
      overrides: zoteroObjectParam(overrides),
      collection: zoteroObjectParam(collection),
    }))
  })
  ipcMain.handle('zotero:commit-create', (event, generation, previewToken, overrides, requestId, selectedIds) => {
    assertSender(event)
    return vectorEnvelope(async () => {
      const client = sidecar
      if (!client) throw Object.assign(new Error('Python 后端未连接。'), { code: 'disconnected', retryable: true })
      const params: Record<string, unknown> = {
        generation: stringParam(generation),
        preview_token: stringParam(previewToken),
        overrides: zoteroObjectParam(overrides),
        ...(selectedIds === undefined ? {} : { selected_ids: idsParam(selectedIds) }),
      }
      if (requestId !== undefined) {
        if (typeof requestId !== 'string' || !/^[A-Za-z0-9_.:-]{1,128}$/.test(requestId)) throw new Error('请求标识无效。')
        return await client.callCancellable('zotero.commit-create', params, { requestId }, 120_000)
      }
      return await libraries.call('zotero.commit-create', params)
    })
  })
  ipcMain.handle('zotero:preview-update', (event, generation, ids) => {
    assertSender(event)
    return vectorEnvelope(() => libraries.call('zotero.preview-update', {
      generation: stringParam(generation),
      ids: idsParam(ids),
    }))
  })
  ipcMain.handle('zotero:commit-update', (event, generation, previewToken, selections, requestId) => {
    assertSender(event)
    return vectorEnvelope(async () => {
      const client = sidecar
      if (!client) throw Object.assign(new Error('Python 后端未连接。'), { code: 'disconnected', retryable: true })
      const params: Record<string, unknown> = {
        generation: stringParam(generation),
        preview_token: stringParam(previewToken),
        selections: zoteroObjectParam(selections) ?? {},
      }
      if (requestId !== undefined) {
        if (typeof requestId !== 'string' || !/^[A-Za-z0-9_.:-]{1,128}$/.test(requestId)) throw new Error('请求标识无效。')
        return await client.callCancellable('zotero.commit-update', params, { requestId }, 120_000)
      }
      return await libraries.call('zotero.commit-update', params)
    })
  })
  ipcMain.handle('zotero:reconcile', (event, generation, requestId) => {
    assertSender(event)
    return vectorEnvelope(() => libraries.call('zotero.reconcile', {
      generation: stringParam(generation),
      request_id: stringParam(requestId),
    }))
  })
  ipcMain.handle('zotero:open', (event, generation, docId) => {
    assertSender(event)
    return vectorEnvelope(() => {
      idsParam([docId])
      return libraries.call('zotero.open', { generation: stringParam(generation), doc_id: docId })
    })
  })
  ipcMain.handle('zotero:unlink', (event, generation, ids) => {
    assertSender(event)
    return vectorEnvelope(() => libraries.call('zotero.unlink', {
      generation: stringParam(generation),
      ids: idsParam(ids),
    }))
  })
  ipcMain.handle('zotero:word-prepare', (event, generation, ids, ttlSeconds) => {
    assertSender(event)
    return vectorEnvelope(() => {
      const params: Record<string, unknown> = { generation: stringParam(generation), ids: idsParam(ids) }
      if (ttlSeconds !== undefined) {
        if (!Number.isSafeInteger(ttlSeconds) || ttlSeconds < 30 || ttlSeconds > 3600) throw new Error('有效期须在 30–3600 秒之间。')
        params.ttl_seconds = ttlSeconds
      }
      return libraries.call('zotero.word-prepare', params)
    })
  })
  ipcMain.handle('zotero:word-status', (event, requestId) => {
    assertSender(event)
    return vectorEnvelope(() => libraries.call('zotero.word-status', { request_id: stringParam(requestId) }))
  })
  ipcMain.handle('zotero:word-revoke', (event, requestId) => {
    assertSender(event)
    return vectorEnvelope(() => libraries.call('zotero.word-revoke', { request_id: stringParam(requestId) }))
  })
  ipcMain.handle('zotero:export', (event, generation, ids, format) => {
    assertSender(event)
    return vectorEnvelope(() => {
      if (format !== 'bibtex' && format !== 'csl-json') throw new Error('导出格式无效。')
      return libraries.call('zotero.export', {
        generation: stringParam(generation),
        ids: idsParam(ids),
        format,
      })
    })
  })
  ipcMain.handle('zotero:cancel', (event, requestId) => {
    assertSender(event)
    if (typeof requestId !== 'string' || !/^[A-Za-z0-9_.:-]{1,128}$/.test(requestId)) throw new Error('Zotero 请求标识无效。')
    return libraries.call('zotero.cancel', { request_id: requestId })
  })
  ipcMain.handle('reader:copy-citation', async (event, params) => {
    assertSender(event)
    if (!params || typeof params !== 'object' || Array.isArray(params) || Buffer.byteLength(JSON.stringify(params)) > 64_000) throw new Error('出处目标无效。')
    stringParam(params.generation); idsParam([params.doc_id])
    const citation: any = await libraries.call('reader.citation', params)
    clipboard.writeText(citation.text)
    return { copied: true, text: citation.text }
  })
  ipcMain.handle('catalogue:sources', async (event, generation, ids, offset) => {
    assertSender(event)
    if (maintenanceStarting || maintenanceTask) throw new Error('资料库正在维护，请稍后重新选择原件。')
    const epoch = sourceEpoch
    const result: any = await libraries.call('catalogue.sources', { generation: stringParam(generation), ids: idsParam(ids), offset: offsetParam(offset) })
    if (epoch !== sourceEpoch) throw new Error('资料库已经改变，请重新选择原件。')
    const rows = []
    for (const row of result.rows) {
      const real = await fs.realpath(row.path), stat = await fs.stat(real)
      if (epoch !== sourceEpoch) throw new Error('资料库已经改变，请重新选择原件。')
      const token = sourceGrants.authorize({ path: real, generation: row.generation, format: row.format, size: stat.size, mtimeMs: stat.mtimeMs, digest: row.digest })
      const { path: privatePath, ...publicValue } = row
      rows.push({ ...publicValue, url: `app://renderer/source-resource/${token}` })
    }
    return { ...result, rows }
  })
  ipcMain.handle('cataloguing:tables', async (event, generation) => {
    assertSender(event)
    return libraries.chooseTables(stringParam(generation))
  })
  ipcMain.handle('cataloguing:request', (event, generation, operation, args) => {
    assertSender(event)
    const operations = ['fields','read','create','edit','field-save','field-preview','field-delete',
      'table-review','table-apply','table-page','archive-browse','archive-detail','archive-link','archive-levels',
      'edition-list','edition-pages','edition-read','edition-revisions','edition-upload','edition-manual',
      'edition-adopt','edition-collate','edition-edit','edition-split','edition-link','edition-mark','edition-unmark',
      'edition-ocr','edition-embed','edition-resume','edition-locate']
    if (!operations.includes(operation) || !args || typeof args !== 'object' || Array.isArray(args) ||
      'path' in args || 'destination' in args || JSON.stringify(args).length > 900000) throw new Error('编目请求无效')
    if (operation.startsWith('edition-')) {
      idsParam([args.id])
      stringParam(args.uuid)
    }
    return libraries.call('catalogue.admin', {generation:stringParam(generation), operation, args})
  })
  ipcMain.handle('cataloguing:attach', async (event, generation, id, uuid) => {
    assertSender(event)
    if (!mainWindow || !Number.isSafeInteger(id) || id < 1) throw new Error('文献身份无效')
    const targetGeneration = stringParam(generation), documentUuid = stringParam(uuid)
    const selection = await dialog.showOpenDialog(mainWindow, {
      title: '补入文献原件', properties: ['openFile'],
      filters: [{name:'史料原件',extensions:['pdf','png','jpg','jpeg','tif','tiff','md','txt','docx']}],
    })
    if (selection.canceled || !selection.filePaths.length) return null
    return libraries.call('catalogue.admin', {generation:targetGeneration, operation:'edition-attach',
      args:{id,uuid:documentUuid,path:selection.filePaths[0]}})
  })
  ipcMain.handle('cataloguing:export', async (event, generation, args) => {
    assertSender(event)
    if (!mainWindow || !args || typeof args !== 'object' || Array.isArray(args) ||
      !['all', 'filtered', 'selected'].includes(args.scope) || !Array.isArray(args.columns) || !args.columns.length ||
      args.columns.some((key: unknown) => typeof key !== 'string') || typeof args.raw !== 'boolean' ||
      !args.query || typeof args.query !== 'object' || Array.isArray(args.query) || JSON.stringify(args.query).length > 16000 ||
      typeof args.sort !== 'string' || typeof args.descending !== 'boolean' ||
      Buffer.byteLength(JSON.stringify(args)) > 4 * 1024 * 1024 - 65536) throw new Error('导出参数无效')
    const ids = scopeParam(args.ids)
    if (args.scope === 'selected' && !ids?.length) throw new Error('请先勾选文献。')
    const { scope, columns, raw, query, sort, descending } = args
    const epoch = stringParam(generation)
    const chosen = await dialog.showSaveDialog(mainWindow, {title:'导出文献目录', defaultPath:'文献目录.csv', filters:[{name:'CSV',extensions:['csv']}]})
    if (chosen.canceled || !chosen.filePath) return null
    let identity:number[]|null = null
    try {
      const stat = await fs.lstat(chosen.filePath, {bigint:true})
      if (!stat.isFile()) throw new Error('请选择普通文件')
      identity = [Number(stat.size),Number(stat.mtimeNs / 1000000n)]
    } catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error }
    return libraries.call('catalogue.admin', {generation:epoch,operation:'export',args:{scope,columns,raw,query,ids,sort,descending,destination:chosen.filePath,destinationIdentity:identity}})
  })
  ipcMain.handle('catalogue:metadata',(event,generation,id,fields)=>{assertSender(event);idsParam([id]);if(fields!==undefined&&(!fields||typeof fields!=='object'||JSON.stringify(fields).length>64000))throw new Error('元数据无效');return libraries.call('catalogue.metadata',{generation:stringParam(generation),doc_id:id,fields})})
  ipcMain.handle('catalogue:process',(event,generation,ids,kind,processing)=>{assertSender(event);if(!['ocr','embed'].includes(kind))throw new Error('动作无效');return libraries.call('catalogue.process',{generation:stringParam(generation),ids:idsParam(ids),kind,processing})})
  ipcMain.handle('catalogue:pending-ocr', (event, generation, ids) => {
    assertSender(event)
    if (!Array.isArray(ids) || ids.length > 512) throw new Error('待 OCR 核对每次最多 512 篇。')
    return libraries.call('catalogue.pending-ocr', { generation: stringParam(generation), ids: documentIds(ids) })
  })
  ipcMain.handle('catalogue:preview-ocr', (event, generation, ids, processing) => {
    assertSender(event)
    return libraries.call('catalogue.preview-ocr', {
      generation: stringParam(generation), ids: documentIds(ids), processing: processingParam(processing),
    })
  })
  ipcMain.handle('catalogue:preview-embed', (event, generation, ids, processing) => {
    assertSender(event)
    return libraries.call('catalogue.preview-embed', {
      generation: stringParam(generation), ids: idsParam(ids), processing: processingParam(processing),
    })
  })
  ipcMain.handle('catalogue:submit-process', (event, generation, ids, kind, processing, submissionId) => {
    assertSender(event)
    if (!['ocr','embed'].includes(kind)) throw new Error('未受理，动作无效。')
    const request = { generation:stringParam(generation), ids:kind==='ocr'?documentIds(ids):idsParam(ids),
      processing:processingParam(processing), submission_id:submissionParam(submissionId) }
    return kind === 'ocr' && largeSelection(ids)
      ? submitLarge(libraries, { ...request, action:'ocr' })
      : libraries.call('catalogue.submit-process', { ...request, kind })
  })
  ipcMain.handle('catalogue:delete-preview',(event,generation,ids)=>{assertSender(event);return libraries.call('catalogue.delete-preview',{generation:stringParam(generation),ids:idsParam(ids)})})
  ipcMain.handle('catalogue:delete-confirm',async(event,generation,token,confirmed)=>{assertSender(event);if(confirmed!==true)throw new Error('必须明确确认删除');const result=await libraries.call('catalogue.delete-confirm',{generation:stringParam(generation),token:stringParam(token),confirmed:true});invalidateSources();return result})
  ipcMain.handle('models:list',(event)=>{assertSender(event);return libraries.call('models.list')})
  ipcMain.handle('models:save',(event,profile,keys,expectedRevision,clearKeys=[])=>{assertSender(event);if(!profile||typeof profile!=='object'||JSON.stringify(profile).length>64000||!keys||typeof keys!=='object'||Object.entries(keys).some(([role,key])=>!['vision','embedding'].includes(role)||typeof key!=='string'||key.length>16000)||expectedRevision!==undefined&&(typeof expectedRevision!=='string'||expectedRevision.length>128)||!Array.isArray(clearKeys)||clearKeys.length>2||new Set(clearKeys).size!==clearKeys.length||clearKeys.some(role=>!['vision','embedding'].includes(role)||!!keys[role]))throw new Error('模型配置／密钥参数无效。');return libraries.call('models.save',{profile,keys,expected_revision:expectedRevision,clear_keys:clearKeys})})
  ipcMain.handle('models:import-config',(event)=>{assertSender(event);return libraries.importModelConfig()})
  ipcMain.handle('models:select',(event,generation,id)=>{assertSender(event);return libraries.call('models.select',{generation:stringParam(generation),profile_id:stringParam(id)})})
  ipcMain.handle('models:test',(event,id,role)=>{assertSender(event);if(!['vision','embedding'].includes(role))throw new Error('模型测试角色无效。');return libraries.call('models.test',{profile_id:stringParam(id),role})})
  ipcMain.handle('model-services:list',event=>{assertSender(event);return libraries.call('services.list')})
  ipcMain.handle('model-services:check-bailian-direct', (event, baseUrl: unknown) => {
    assertSender(event)
    if (typeof baseUrl !== 'string' || baseUrl.length > 4096) throw new Error('百炼直连地址无效。')
    return libraries.call('services.check-bailian-direct', { base_url: baseUrl })
  })
  ipcMain.handle('model-services:check-mineru-direct', (event, baseUrl: unknown) => {
    assertSender(event)
    if (typeof baseUrl !== 'string' || baseUrl.length > 4096) throw new Error('MinerU 直连地址无效。')
    return libraries.call('services.check-mineru-direct', { base_url: baseUrl })
  })
  ipcMain.handle('model-services:presets',event=>{assertSender(event);return libraries.call('services.presets')})
  ipcMain.handle('model-services:save',(event,service,apiKey='',expectedRevision,clearKey=false)=>{assertSender(event);if(!service||typeof service!=='object'||Array.isArray(service)||JSON.stringify(service).length>64000||typeof apiKey!=='string'||apiKey.length>16000||typeof clearKey!=='boolean'||clearKey&&!!apiKey||expectedRevision!==undefined&&(typeof expectedRevision!=='string'||expectedRevision.length>128))throw new Error('模型服务参数无效。');return libraries.call('services.save',{service,api_key:apiKey,expected_revision:expectedRevision,clear_key:clearKey})})
  ipcMain.handle('model-services:import',event=>{assertSender(event);return libraries.importModelConfig('services.import')})
  ipcMain.handle('model-services:archive',(event,id,expectedRevision)=>{assertSender(event);if(expectedRevision!==undefined&&(typeof expectedRevision!=='string'||expectedRevision.length>128))throw new Error('文件修订无效。');return libraries.call('services.archive',{id:stringParam(id),expected_revision:expectedRevision})})
  ipcMain.handle('model-services:test',(event,id)=>{assertSender(event);return libraries.call('services.test',{id:stringParam(id)})})
  ipcMain.handle('imports:defaults',(event,generation)=>{assertSender(event);return libraries.call('import.defaults',{generation:stringParam(generation)})})
  ipcMain.handle('host:bootstrap', async (event): Promise<HostBootstrap> => { assertSender(event); return bootstrapData() })
  ipcMain.handle('host:consume-locate', (event) => {
    assertSender(event)
    const uri = pendingLocateUri
    pendingLocateUri = null
    return uri
  })
  ipcMain.handle('host:diagnostics', async (event) => { assertSender(event); const domain:any=sidecar?await sidecar.call('diagnostics.snapshot'):{error:hostError,real_library_access:false};return{...domain,security:(mainWindow?.webContents as DiagnosticWebContents|undefined)?.getLastWebPreferences?.(),nativeViewCount:nativeViews?.count()||0,nativeViewUrls:nativeViews?.urls()||[],windowVisible:mainWindow?.isVisible()??false} })
  ipcMain.handle('host:ready', (event, details) => { assertSender(event); return { accepted: Boolean(details && typeof details === 'object') } })
  ipcMain.handle('task:start', async (event) => { assertSender(event); if (!sidecar) throw new Error(hostError || 'sidecar 未连接'); return sidecar.taskStart() })
  ipcMain.handle('task:snapshot', async (event,id?:unknown,offset?:unknown) => { assertSender(event); if (!sidecar) throw new Error(hostError || 'sidecar 未连接'); if(id!==undefined&&(typeof id!=='string'||!/^(?:[a-f0-9]{32}|job-[1-9][0-9]{0,14})$/.test(id)))throw new Error('任务 ID 无效。');return id?sidecar.call('task.snapshot',{task_id:id,offset:offsetParam(offset)}):sidecar.taskSnapshot() })
  ipcMain.handle('task:list',async(event)=>{assertSender(event);if(!sidecar)throw new Error('后端离线');return sidecar.call('task.list')})
  ipcMain.handle('task:documents',(event,generation,offset,query='',status='all',submissionId)=>{
    assertSender(event)
    if(typeof query!=='string'||query.length>500||!['all','pending','running','paused','attention'].includes(status))throw new Error('任务查询无效。')
    return libraries.call('task.documents',{generation:stringParam(generation),offset:offsetParam(offset),limit:50,query,status,...(submissionId===undefined?{}:{submission_id:submissionParam(submissionId)})})
  })
  ipcMain.handle('task:failures', (event, generation, submissionId, offset) => {
    assertSender(event)
    return libraries.call('task.failures', {
      generation: stringParam(generation), submission_id: submissionParam(submissionId), offset: offsetParam(offset),
    })
  })
  ipcMain.handle('task:batches',(event,generation,offset)=>{
    assertSender(event)
    return libraries.call('task.batches',{generation:stringParam(generation),offset:offsetParam(offset)})
  })
  ipcMain.handle('task:usage', (event, generation, offset) => {
    assertSender(event)
    return libraries.call('task.usage', { generation: stringParam(generation), offset: offsetParam(offset) })
  })
  ipcMain.handle('task:batch',(event,generation,submissionId,action,jobIds,confirmed)=>{
    assertSender(event)
    if(!['pause','resume','cancel','recover','retry_failed'].includes(action) || typeof confirmed!=='boolean')
      throw new Error('批次操作无效。')
    const request = {generation:stringParam(generation),submission_id:submissionParam(submissionId),action,confirmed}
    const ids = documentIds(jobIds)
    if (largeSelection(ids) && (action === 'recover' || action === 'retry_failed')) {
      return runAdmission(libraries,{...request,ids}).then(result => result.batch)
    }
    return libraries.call('task.batch',{...request,job_ids:ids})
  })
  ipcMain.handle('task:concurrency',async(event)=>{assertSender(event);if(!sidecar)throw new Error('后端离线');return sidecar.call('task.concurrency')})
  ipcMain.handle('task:set-concurrency',(event,value)=>{
    assertSender(event);const preference=concurrencyPreference(value)
    const changed=concurrencyChanges.catch(()=>{}).then(async()=>{
      const client=sidecar;if(!client)throw new Error('后端离线')
      const previous=await taskSettings.load(),result=await client.call('task.set-concurrency',preference)
      try{await taskSettings.save(preference)}catch{await client.call('task.set-concurrency',previous);throw new Error('任务并发偏好保存失败，请重试。')}
      return result
    })
    concurrencyChanges=changed;return changed
  })
  for(const action of ['cancel','pause','resume'])ipcMain.handle('task:'+action,async(event,id,fileId)=>{assertSender(event);if(!sidecar)throw new Error('后端离线');if(id!==undefined&&(typeof id!=='string'||!/^(?:[a-f0-9]{32}|job-[1-9][0-9]{0,14})$/.test(id)))throw new Error('任务引用无效');if(fileId!==undefined&&(typeof fileId!=='string'||!/^[a-f0-9]{32}$/.test(fileId)))throw new Error('原件任务引用无效');if(action!=='cancel'&&!id)throw new Error('必须指定任务');return sidecar.call('task.'+action,{task_id:id,file_id:fileId})})
  ipcMain.handle('workspace:load', (event) => { assertSender(event); return workspace.load() })
  ipcMain.handle('workspace:save', (event, values) => { assertSender(event); return workspace.save(values) })
  ipcMain.handle('native-views:bounds', (event, rects: NativeViewRect[]) => { assertSender(event); return { accepted: nativeViews?.update(rects) || 0 } })
  ipcMain.handle('maintenance:pick', async (event, kind:unknown) => {
    assertSender(event)
    if(!mainWindow || typeof kind!=='string' || !['snapshot','archive','parent','archive-output'].includes(kind))
      throw new Error('维护文件选择无效')
    let selected:string|undefined
    if(kind==='archive-output'){
      const result=await dialog.showSaveDialog(mainWindow,{title:'保存可撤销删除归档',defaultPath:'资料库.slarchive',filters:[{name:'本机归档',extensions:['slarchive']}]})
      if(!result.canceled)selected=result.filePath
    }else{
      const options:Electron.OpenDialogOptions=kind==='parent'?{title:'选择目标目录或新库的父目录',properties:['openDirectory']}:
        {title:kind==='archive'?'选择本机归档':'选择完整快照',properties:['openFile'],filters:[{name:'资料库备份',extensions:[kind==='archive'?'slarchive':'zip']}]}
      const result=await dialog.showOpenDialog(mainWindow,options)
      if(!result.canceled)selected=result.filePaths[0]
    }
    if(!selected)return null
    const id=crypto.randomUUID()
    maintenanceSelections.set(id,{kind,path:selected})
    while(maintenanceSelections.size>64)maintenanceSelections.delete(maintenanceSelections.keys().next().value!)
    return {id,displayPath:selected}
  })
  ipcMain.handle('maintenance:request', async (event,generation,operation,args) => {
    assertSender(event)
    const epoch=stringParam(generation)
    if(!args || typeof args!=='object' || Array.isArray(args) || !['list','doctor','backup','backup-space','verify','index-status','index-check','prepare-restore','prepare-lifecycle','confirm'].includes(operation))
      throw new Error('维护请求无效')
    let parameters:Record<string,unknown>={}
    if(operation==='list')parameters={offset:offsetParam(args.offset)}
    if(operation==='doctor')parameters={deep:args.deep===true}
    if(operation==='backup')parameters={note:typeof args.note==='string'?args.note.slice(0,500):null}
    if(operation==='verify'||operation==='prepare-restore'){
      parameters=args.snapshot?{snapshot:selectedMaintenance(args.snapshot,'snapshot')}:{relative:stringParam(args.relative)}
      if(operation==='prepare-restore')parameters.target=maintenanceDestination(args.parent,args.name)
    }
    if(operation==='prepare-lifecycle'){
      if(!['copy','migrate','delete','restore-archive'].includes(args.kind))throw new Error('维护操作无效')
      parameters={kind:args.kind,destination:args.kind==='delete'?selectedMaintenance(args.destination,'archive-output'):maintenanceDestination(args.parent,args.name)}
      if(args.kind==='restore-archive')parameters.archive=selectedMaintenance(args.archive,'archive')
    }
    if(operation!=='confirm')return libraries.call('library.maintenance',{generation:epoch,operation,args:parameters})
    if(args.confirmed!==true || maintenanceStarting || maintenanceTask)throw new Error('请明确确认操作，或等待维护完成。')
    maintenanceStarting=true
    try{
      await flushReaderWindow()
      await workspace.flush()
      await drainSources()
      const accepted=await libraries.call<TaskSnapshot>('library.maintenance',{generation:epoch,operation,args:{confirmed:true,token:stringParam(args.token)}})
      if (accepted.task_id && !maintenanceTerminal.has(accepted.state) && !finishedDuringAdmission.has(accepted.task_id)) {
        maintenanceTask = accepted.task_id
      }
      return accepted
    } finally {
      maintenanceStarting = false
      finishedDuringAdmission.clear()
    }
  })
  ipcMain.handle('libraries:choose',(event,mode)=>{assertSender(event);return libraries.chooseLibrary(mode)})
  ipcMain.handle('libraries:create',async(event,id,name)=>{assertSender(event);const result=await libraries.create(id,name);notifyHost();return result})
  ipcMain.handle('libraries:open',async(event,id)=>{assertSender(event);const result=await libraries.open(id);notifyHost();return result})
  ipcMain.handle('libraries:snapshot',async(event)=>{assertSender(event);const value=await libraries.snapshot();if(startupLibraryError)value.warnings.push(startupLibraryError);return value})
  ipcMain.handle('libraries:recent',(event)=>{assertSender(event);return libraries.recent()})
  ipcMain.handle('libraries:forget-recent',(event,id)=>{assertSender(event);return libraries.forgetRecent(id)})
  ipcMain.handle('libraries:upgrade',(event,generation)=>{assertSender(event);invalidateSources();return libraries.call('library.upgrade',{generation:stringParam(generation)})})
  ipcMain.handle('libraries:documents',(event,generation,offset)=>{assertSender(event);return libraries.call('library.documents',{generation:stringParam(generation),offset:offsetParam(offset)})})
  ipcMain.handle('catalogue:query', (event, generation, query, scope, offset, limit, sort, descending, progressive = false) => {
    assertSender(event)
    if (!query || typeof query !== 'object' || Array.isArray(query) || JSON.stringify(query).length > 16000 ||
        typeof descending !== 'boolean' || typeof sort !== 'string' || typeof progressive !== 'boolean' ||
        ![20, 50, 100].includes(limit) || scope !== null &&
          (!Array.isArray(scope) || scope.length > 200000 || scope.some(id => !Number.isSafeInteger(id) || id < 1))) {
      throw new Error('全目查询参数无效。')
    }
    return libraries.call('catalogue.query', { generation:stringParam(generation), query, scope,
      offset:offsetParam(offset), limit, sort, descending, sort_progress:progressive })
  })
  ipcMain.handle('catalogue:records',(event,generation,ids)=>{assertSender(event);if(!Array.isArray(ids)||ids.length>100||ids.some(id=>!Number.isSafeInteger(id)||id<1))throw new Error('文献清单无效。');return libraries.call('catalogue.records',{generation:stringParam(generation),ids})})
  ipcMain.handle('catalogue:page',(event,generation,docId,page,query,offset,version)=>{assertSender(event);if(!Number.isSafeInteger(docId)||docId<1||!Number.isSafeInteger(page)||page<1||!query||typeof query!=='object'||JSON.stringify(query).length>16000||version!==undefined&&(typeof version!=='string'||!(/^[a-f0-9]{64}$/).test(version)))throw new Error('阅览参数无效。');return libraries.call('catalogue.page',{generation:stringParam(generation),doc_id:docId,page,query,offset:offsetParam(offset),version})})
  ipcMain.handle('imports:choose',(event,mode)=>{assertSender(event);return libraries.chooseSources(mode)})
  ipcMain.handle('imports:drop',(event,paths)=>{assertSender(event);return libraries.dropSources(paths)})
  ipcMain.handle('imports:estimate',(event,id,generation,assignments,engine,processing)=>{assertSender(event);if(!Array.isArray(assignments)||assignments.length>4096||!['store','text','cpu','profile'].includes(engine)||assignments.some(item=>!item||typeof item.id!=='string'||typeof item.title!=='string'||item.title.length>500))throw new Error('估时参数无效。');return libraries.call('import.estimate',{plan_id:stringParam(id),generation:stringParam(generation),assignments,engine,processing})})
  ipcMain.handle('imports:preflight',(event,ids,generation,reusePlanId,folderMode,measureOcr)=>{assertSender(event);return libraries.preflight(ids,generation,reusePlanId,folderMode,measureOcr)})
  ipcMain.handle('imports:plan',(event,id,generation,offset)=>{assertSender(event);return libraries.call('import.plan',{plan_id:stringParam(id),generation:stringParam(generation),offset:offsetParam(offset)})})
  ipcMain.handle('imports:files',(event,id,generation,unitId,offset)=>{assertSender(event);return libraries.call('import.files',{plan_id:stringParam(id),generation:stringParam(generation),unit_id:stringParam(unitId),offset:offsetParam(offset)})})
  ipcMain.handle('imports:pdf-metadata',(event,id,generation,unitId,fileId)=>{assertSender(event);return libraries.call('import.pdf-metadata',{plan_id:stringParam(id),generation:stringParam(generation),unit_id:stringParam(unitId),file_id:fileId===undefined?null:stringParam(fileId)})})
  ipcMain.handle('imports:review',async (event,id,generation,assignments,engine,processing,offset=0)=>{
    assertSender(event)
    const request = { plan_id:stringParam(id), generation:stringParam(generation), engine:engineParam(engine),
      processing:processingParam(processing) }
    if (!largeSelection(assignments)) {
      return libraries.call('import.review',{...request,assignments:assignmentsParam(assignments),offset:offsetParam(offset),limit:50})
    }
    const result = await runAdmission(libraries,{...request,...directRows(assignments),action:'review'})
    return libraries.call('import.review-page',{plan_id:request.plan_id,generation:request.generation,
      revision:stringParam(result.review_revision),offset:offsetParam(offset)})
  })
  ipcMain.handle('imports:review-page',(event,id,generation,revision,offset)=>{
    assertSender(event)
    return libraries.call('import.review-page',{plan_id:stringParam(id),generation:stringParam(generation),
      revision:stringParam(revision),offset:offsetParam(offset)})
  })
  ipcMain.handle('imports:submit',(event,id,generation,revision,assignments,engine,processing,submissionId)=>{
    assertSender(event)
    const request = {plan_id:stringParam(id),generation:stringParam(generation),revision:stringParam(revision),
      engine:engineParam(engine),processing:processingParam(processing),submission_id:submissionParam(submissionId)}
    return largeSelection(assignments)
      ? submitLarge(libraries,{...request,...directRows(assignments),action:'submit'})
      : libraries.call('import.submit',{...request,assignments:assignmentsParam(assignments)})
  })
  ipcMain.handle('imports:submission',(event,generation,submissionId)=>{
    assertSender(event)
    return receipt(libraries,stringParam(generation),submissionParam(submissionId))
  })
  ipcMain.handle('imports:start',(event,id,generation,assignments,engine,processing)=>{assertSender(event);if(!Array.isArray(assignments)||assignments.length>4096||!['store','text','cpu','profile'].includes(engine)||assignments.some(item=>!item||typeof item.id!=='string'||typeof item.title!=='string'||item.title.length>500))throw new Error('导入参数无效。');return libraries.call('import.start',{plan_id:stringParam(id),generation:stringParam(generation),assignments,engine,processing})})
  ipcMain.handle('imports:resume',(event,generation,engine,processing)=>{assertSender(event);if(!['store','text','cpu','profile'].includes(engine))throw new Error('引擎无效。');return libraries.call('import.resume',{generation:stringParam(generation),engine,processing})})
  ipcMain.handle('imports:ocr-status',(event)=>{assertSender(event);return libraries.call('ocr.status')})
  ipcMain.handle('imports:history',(event,generation,offset,archived=false)=>{
    assertSender(event)
    if (typeof archived !== 'boolean') throw new Error('任务历史范围无效。')
    return libraries.call('job.history',{generation:stringParam(generation),offset:offsetParam(offset),archived})
  })
  ipcMain.handle('imports:archive-job',(event,generation,id,restore,confirm)=>{
    assertSender(event)
    if (!Number.isSafeInteger(id) || id < 1 || typeof restore !== 'boolean' ||
        (confirm !== undefined && (typeof confirm !== 'string' || !/^[0-9a-f]{64}$/.test(confirm)))) {
      throw new Error('任务归档参数无效。')
    }
    return libraries.call('job.archive',{generation:stringParam(generation),job_id:id,restore,confirm})
  })
  ipcMain.handle('imports:pending',(event,generation,offset)=>{assertSender(event);return libraries.call('import.pending',{generation:stringParam(generation),offset:offsetParam(offset)})})
  ipcMain.handle('imports:retry',(event,generation,id,options)=>{
    assertSender(event)
    if(!Number.isSafeInteger(id)||id<1||!options||typeof options!=='object'||Array.isArray(options)||JSON.stringify(options).length>64000||Object.keys(options).some(key=>!['mode','ingestion','service_revisions','remote_confirmed','resubmit_unknown'].includes(key))||!['snapshot','current'].includes(options.mode)||options.remote_confirmed!==true||options.resubmit_unknown!==undefined&&typeof options.resubmit_unknown!=='boolean')throw new Error('重试参数无效。')
    return libraries.call('import.retry',{generation:stringParam(generation),job_id:id,options})
  })
  ipcMain.handle('imports:dismiss',(event,generation,id)=>{assertSender(event);if(!Number.isSafeInteger(id)||id<1)throw new Error('作业号无效。');return libraries.call('import.dismiss',{generation:stringParam(generation),job_id:id})})
  ipcMain.handle('imports:detail',(event,generation,id,offset)=>{assertSender(event);if(typeof id!=='number'||!Number.isInteger(id)||id<1)throw new Error('作业号无效。');return libraries.call('job.detail',{generation:stringParam(generation),job_id:id,offset:offsetParam(offset)})})
  if(process.env.SK_ELECTRON_TEST==='1'){ipcMain.handle('host:test-quit',(event)=>{assertSender(event);setTimeout(()=>{quitting=true;app.quit()},10);return true});ipcMain.handle('host:test-close',(event)=>{assertSender(event);mainWindow?.close();return true});ipcMain.handle('host:test-paths',(event,paths,kind)=>{assertSender(event);return libraries.registerForTest(paths,kind)})}
}

async function createWindow(): Promise<void> {
  log('creating window')
  mainWindow = new BrowserWindow({ title: productName, icon: appIconPath, width: 1440, height: 900, minWidth: 800, minHeight: 520,
    ...(process.platform === 'win32' ? {
      titleBarStyle: 'hidden' as const,
      titleBarOverlay: { color: '#202020', symbolColor: '#f8f7f4', height: 36 },
    } : {}),
    backgroundColor: __APP_BACKGROUND__, show: false, webPreferences: { preload: path.join(__dirname, 'preload.cjs'), nodeIntegration: false, contextIsolation: true, sandbox: true, webSecurity: true } })
  installWindowShortcuts(mainWindow, mainWindow.webContents)
  observeFullScreen(mainWindow)
  nativeViews = new NativeViewCoordinator(mainWindow)
  mainWindow.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
  mainWindow.webContents.on('will-navigate', (event, url) => { if (!url.startsWith('app://renderer/')) event.preventDefault() })
  mainWindow.on('close', (event) => {
    if (quitting) return
    event.preventDefault()
    if ((task.active_count ?? (['running','stopping','pending'].includes(task.state) ? 1 : 0)) > 0) {
      void flushReaderWindow().then(() => {
        if (tray) { mainWindow?.hide(); tray.displayBalloon({ title: productName, content: '任务继续在后台运行。' }) }
        else { hostError = '托盘不可用，请安全停止任务后再关闭窗口。'; notifyHost() }
      }).catch(error => { hostError = String(error.message); showWindow(); notifyHost() })
    } else { quitting = true; app.quit() }
  })
  mainWindow.on('closed', () => { nativeViews?.destroy(); nativeViews = null; mainWindow = null })
  await mainWindow.loadURL('app://renderer/index.html')
  log('window loaded')
  mainWindow.show()
}

async function shutdown(): Promise<void> { await flushReaderWindow(); await concurrencyChanges.catch(()=>{}); await taskSettings.flush(); await workspace.flush(); nativeViews?.destroy(); await sidecar?.shutdown(); sidecar = null; tray?.destroy(); tray = null }

let pendingLocateUri: string | null = null
function extractLocateArg(argv: string[]): string | null {
  const idx = argv.indexOf('--locate')
  if (idx >= 0) {
    // Chromium may regroup switches before positional arguments when handing
    // off a second instance. Never treat an injected switch as the URI.
    const next = argv[idx + 1]?.trim()
    if (next && !next.startsWith('--')) return next
    return argv.find(arg => /^shiliao:(loc|edition)\//.test(arg)) ?? null
  }
  const prefixed = argv.find(arg => arg.startsWith('--locate='))
  return prefixed ? prefixed.slice(9).trim() || null : null
}
function deliverLocate(uri: string | null): void {
  if (!uri) return
  pendingLocateUri = uri
  if (mainWindow && !mainWindow.isDestroyed()) mainWindow.webContents.send('host:locate', uri)
}

const startupLocation = extractLocateArg(process.argv)
const gotLock = app.requestSingleInstanceLock({ locate: startupLocation })
log(`single instance lock=${gotLock}`)
if (!gotLock) app.quit()
else {
  app.on('second-instance', (_event, commandLine, _cwd, data) => {
    showWindow()
    const locate = (data as { locate?: unknown } | null)?.locate
    deliverLocate(typeof locate === 'string' ? locate : extractLocateArg(commandLine))
  })
  app.on('window-all-closed',()=>{if(!['running','stopping'].includes(task.state)){quitting=true;app.quit()}})
  app.on('before-quit', (event) => { if (shutdownStarted) return; event.preventDefault(); shutdownStarted = true; quitting = true; void shutdown().then(() => app.quit()).catch(error => { shutdownStarted = false; quitting = false; hostError = `退出已停止：${String(error.message)}`; showWindow(); notifyHost() }) })
  app.whenReady().then(async () => {
    // Removing the native menu also prevents Alt from exposing it over the renderer.
    if (process.platform === 'win32') Menu.setApplicationMenu(null)
    log('app ready')
    await registerAppProtocol()
    session.defaultSession.setPermissionRequestHandler((_webContents, _permission, callback) => callback(false))
    registerIpc(); await startSidecar();
    const index=process.argv.indexOf('--library');const startup=index>=0?process.argv[index+1]:process.env.SK_STARTUP_LIBRARY
    if(startup)try{await libraries.openStartup(startup)}catch(error){startupLibraryError=error instanceof Error?error.message:String(error);log(startupLibraryError)}
    try{tray = new Tray(appIconPath);tray.setToolTip(productName);tray.on('click',showWindow);refreshTray()}catch(error){log(`tray unavailable: ${String(error)}`)}
    await createWindow()
    deliverLocate(startupLocation)
  }).catch((error) => { log(`startup failed: ${error instanceof Error?error.stack:error}`);console.error(error); app.exit(1) })
}
