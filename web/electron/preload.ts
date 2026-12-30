import { contextBridge, ipcRenderer, webUtils } from 'electron'
import './wheel-zoom'
import type { ElectronApi, ElectronWorkspacePayload, NativeViewRect, TaskSnapshot } from './contracts'

const api: ElectronApi = {
  windowMenu: {
    run: action => ipcRenderer.invoke('window-menu:run', action),
    isFullScreen: () => ipcRenderer.invoke('window-menu:is-full-screen'),
    onFullScreenChanged: callback => {
      const listener = (_event: Electron.IpcRendererEvent, full: boolean) => callback(full)
      ipcRenderer.on('window-menu:full-screen-changed', listener)
      return () => { ipcRenderer.removeListener('window-menu:full-screen-changed', listener) }
    },
  },
  maintenance: {
    pick:kind=>ipcRenderer.invoke('maintenance:pick',kind),
    request:(generation,operation,args)=>ipcRenderer.invoke('maintenance:request',generation,operation,args??{}),
  },
  cataloguing: {
    chooseTables: generation => ipcRenderer.invoke('cataloguing:tables', generation),
    attachOriginal: (generation,id,uuid) => ipcRenderer.invoke('cataloguing:attach',generation,id,uuid),
    request: (generation, operation, args) => ipcRenderer.invoke('cataloguing:request', generation, operation, args),
    exportCsv: (generation, args) => ipcRenderer.invoke('cataloguing:export', generation, args),
  },
  reader: {
    copyCitation: params => ipcRenderer.invoke('reader:copy-citation', params),
    onFlushRequested: callback => {
      const listener = async (_event: Electron.IpcRendererEvent, id: string) => {
        try { await callback(); ipcRenderer.send('reader:flush-result', id, null) }
        catch (error) { ipcRenderer.send('reader:flush-result', id, error instanceof Error ? error.message : '草稿保存失败') }
      }
      ipcRenderer.on('reader:flush-request', listener)
      return () => ipcRenderer.removeListener('reader:flush-request', listener)
    },
    request: (operation, params, requestId) => ipcRenderer.invoke('reader:request', operation, params, requestId),
    cancel: requestId => ipcRenderer.invoke('reader:cancel', requestId),
    onChanged: callback => {
      const listener = (_event: Electron.IpcRendererEvent, value: any) => callback(value)
      ipcRenderer.on('reader:changed', listener)
      return () => ipcRenderer.removeListener('reader:changed', listener)
    },
  },
  vector: {
    status: (generation, filters, scope) => ipcRenderer.invoke('vector:status', generation, filters, scope),
    statusPage: (generation, filters, scope, cursor) => ipcRenderer.invoke('vector:status', generation, filters, scope, true, cursor),
    search: request => ipcRenderer.invoke('vector:search', request),
    maintenance: request => ipcRenderer.invoke('vector:maintenance', request),
    passages: (generation, queryId, target, offset, limit) => ipcRenderer.invoke('vector:passages', generation, queryId, target, offset, limit),
    cancel: requestId => ipcRenderer.invoke('vector:cancel', requestId),
  },
  zotero: {
    status: () => ipcRenderer.invoke('zotero:status'),
    collections: (generation, library, instanceId) => ipcRenderer.invoke('zotero:collections', generation, library, instanceId),
    links: (generation, ids) => ipcRenderer.invoke('zotero:links', generation, ids),
    search: (generation, docId, library, query, limit) => ipcRenderer.invoke('zotero:search', generation, docId, library, query, limit),
    bind: (generation, docId, library, itemKey) => ipcRenderer.invoke('zotero:bind', generation, docId, library, itemKey),
    previewCreate: (generation, ids, library, overrides, collection) => ipcRenderer.invoke('zotero:preview-create', generation, ids, library, overrides, collection),
    commitCreate: (generation, previewToken, overrides, requestId, selectedIds) => ipcRenderer.invoke('zotero:commit-create', generation, previewToken, overrides, requestId, selectedIds),
    previewUpdate: (generation, ids) => ipcRenderer.invoke('zotero:preview-update', generation, ids),
    commitUpdate: (generation, previewToken, selections, requestId) => ipcRenderer.invoke('zotero:commit-update', generation, previewToken, selections, requestId),
    reconcile: (generation, requestId) => ipcRenderer.invoke('zotero:reconcile', generation, requestId),
    open: (generation, docId) => ipcRenderer.invoke('zotero:open', generation, docId),
    unlink: (generation, ids) => ipcRenderer.invoke('zotero:unlink', generation, ids),
    wordPrepare: (generation, ids, ttlSeconds) => ipcRenderer.invoke('zotero:word-prepare', generation, ids, ttlSeconds),
    wordStatus: requestId => ipcRenderer.invoke('zotero:word-status', requestId),
    wordRevoke: requestId => ipcRenderer.invoke('zotero:word-revoke', requestId),
    exportFile: (generation, ids, format) => ipcRenderer.invoke('zotero:export', generation, ids, format),
    cancel: requestId => ipcRenderer.invoke('zotero:cancel', requestId),
  },
  host: {
    bootstrap: () => ipcRenderer.invoke('host:bootstrap'),
    diagnostics: () => ipcRenderer.invoke('host:diagnostics'),
    reportReady: (details) => ipcRenderer.invoke('host:ready', details),
    consumePendingLocate: () => ipcRenderer.invoke('host:consume-locate'),
    onLocate: (callback) => {
      const listener = (_event: Electron.IpcRendererEvent, uri: string) => callback(uri)
      ipcRenderer.on('host:locate', listener)
      return () => ipcRenderer.removeListener('host:locate', listener)
    },
    onChanged:(callback)=>{const listener=(_event:Electron.IpcRendererEvent,value:any)=>callback(value);ipcRenderer.on('host:changed',listener);return()=>ipcRenderer.removeListener('host:changed',listener)},
  },
  tasks: {
    start: () => ipcRenderer.invoke('task:start'),
    snapshot: (taskId,offset) => ipcRenderer.invoke('task:snapshot',taskId,offset),
    cancel: (id,fileId) => ipcRenderer.invoke('task:cancel',id,fileId),
    pause: (id,fileId) => ipcRenderer.invoke('task:pause',id,fileId),
    resume: (id,fileId) => ipcRenderer.invoke('task:resume',id,fileId),
    list:()=>ipcRenderer.invoke('task:list'),
    documents:(...args)=>ipcRenderer.invoke('task:documents',...args),
    failures:(...args)=>ipcRenderer.invoke('task:failures',...args),
    batches:(...args)=>ipcRenderer.invoke('task:batches',...args),
    usage:(...args)=>ipcRenderer.invoke('task:usage',...args),
    batch:(...args)=>ipcRenderer.invoke('task:batch',...args),
    concurrency:()=>ipcRenderer.invoke('task:concurrency'),
    setConcurrency:settings=>ipcRenderer.invoke('task:set-concurrency',settings),
    onChanged: (callback: (snapshot: TaskSnapshot) => void) => {
      const listener = (_event: Electron.IpcRendererEvent, value: TaskSnapshot) => callback(value)
      ipcRenderer.on('task:changed', listener)
      return () => ipcRenderer.removeListener('task:changed', listener)
    },
  },
  workspace: {
    load: () => ipcRenderer.invoke('workspace:load'),
    save: (values: ElectronWorkspacePayload) => ipcRenderer.invoke('workspace:save', values),
  },
  nativeViews: {
    reportBounds: (rects: NativeViewRect[]) => ipcRenderer.invoke('native-views:bounds', rects),
  },
  libraries:{choose:(mode)=>ipcRenderer.invoke('libraries:choose',mode),create:(id,name)=>ipcRenderer.invoke('libraries:create',id,name),open:(id)=>ipcRenderer.invoke('libraries:open',id),snapshot:()=>ipcRenderer.invoke('libraries:snapshot'),recent:()=>ipcRenderer.invoke('libraries:recent'),forgetRecent:(id)=>ipcRenderer.invoke('libraries:forget-recent',id),upgrade:(generation)=>ipcRenderer.invoke('libraries:upgrade',generation),documents:(generation,offset)=>ipcRenderer.invoke('libraries:documents',generation,offset)},
  catalogue:{
    pendingOcr:(...args)=>ipcRenderer.invoke('catalogue:pending-ocr',...args),
    previewOcr:(...args)=>ipcRenderer.invoke('catalogue:preview-ocr',...args),
    previewEmbedding:(...args)=>ipcRenderer.invoke('catalogue:preview-embed',...args),deletePreview:(...args)=>ipcRenderer.invoke('catalogue:delete-preview',...args),deleteConfirm:(...args)=>ipcRenderer.invoke('catalogue:delete-confirm',...args),sources:(...args)=>ipcRenderer.invoke('catalogue:sources',...args),metadata:(...args)=>ipcRenderer.invoke('catalogue:metadata',...args),process:(...args)=>ipcRenderer.invoke('catalogue:process',...args),submitProcess:(...args)=>ipcRenderer.invoke('catalogue:submit-process',...args),query:(...args)=>ipcRenderer.invoke('catalogue:query',...args),records:(...args)=>ipcRenderer.invoke('catalogue:records',...args),page:(...args)=>ipcRenderer.invoke('catalogue:page',...args)},
  models:{list:()=>ipcRenderer.invoke('models:list'),save:(profile,keys,expectedRevision,clearKeys)=>ipcRenderer.invoke('models:save',profile,keys,expectedRevision,clearKeys),importConfig:()=>ipcRenderer.invoke('models:import-config'),select:(generation,id)=>ipcRenderer.invoke('models:select',generation,id),test:(id,role)=>ipcRenderer.invoke('models:test',id,role)},
  modelServices:{
    checkBailianDirect:baseUrl=>ipcRenderer.invoke('model-services:check-bailian-direct',baseUrl),
    checkMineruDirect:baseUrl=>ipcRenderer.invoke('model-services:check-mineru-direct',baseUrl),
    list:()=>ipcRenderer.invoke('model-services:list'),presets:()=>ipcRenderer.invoke('model-services:presets'),
    save:(service,apiKey,expectedRevision,clearKey)=>ipcRenderer.invoke('model-services:save',service,apiKey,expectedRevision,clearKey),
    importConfig:()=>ipcRenderer.invoke('model-services:import'),archive:(id,expectedRevision)=>ipcRenderer.invoke('model-services:archive',id,expectedRevision),test:id=>ipcRenderer.invoke('model-services:test',id)
  },
  imports:{reviewPage:(...args)=>ipcRenderer.invoke('imports:review-page',...args),pdfMetadata:(...args)=>ipcRenderer.invoke('imports:pdf-metadata',...args),review:(...args)=>ipcRenderer.invoke('imports:review',...args),files:(...args)=>ipcRenderer.invoke('imports:files',...args),submit:(...args)=>ipcRenderer.invoke('imports:submit',...args),submission:(...args)=>ipcRenderer.invoke('imports:submission',...args),pending:(generation,offset)=>ipcRenderer.invoke('imports:pending',generation,offset),retry:(generation,id,options)=>ipcRenderer.invoke('imports:retry',generation,id,options),dismiss:(generation,id)=>ipcRenderer.invoke('imports:dismiss',generation,id),defaults:generation=>ipcRenderer.invoke('imports:defaults',generation),choose:(mode)=>ipcRenderer.invoke('imports:choose',mode),drop:async(files)=>{
    if(!Array.isArray(files)||!files.length||files.length>4096)throw new Error('拖放文件数量无效。')
    const paths=files.map(file=>webUtils.getPathForFile(file))
    if(paths.some(value=>!value))throw new Error('只接受来自磁盘的文件或目录，不接受网页／合成文件。')
    return ipcRenderer.invoke('imports:drop',paths)
  },preflight:(ids,generation,reusePlanId,folderMode,measureOcr)=>ipcRenderer.invoke('imports:preflight',ids,generation,reusePlanId,folderMode,measureOcr),plan:(id,generation,offset)=>ipcRenderer.invoke('imports:plan',id,generation,offset),estimate:(id,generation,assignments,engine,processing)=>ipcRenderer.invoke('imports:estimate',id,generation,assignments,engine,processing),start:(id,generation,assignments,engine,processing)=>ipcRenderer.invoke('imports:start',id,generation,assignments,engine,processing),resume:(generation,engine,processing)=>ipcRenderer.invoke('imports:resume',generation,engine,processing),ocrStatus:()=>ipcRenderer.invoke('imports:ocr-status'),history:(generation,offset,archived)=>ipcRenderer.invoke('imports:history',generation,offset,archived),archiveJob:(generation,id,restore,confirm)=>ipcRenderer.invoke('imports:archive-job',generation,id,restore,confirm),detail:(generation,id,offset)=>ipcRenderer.invoke('imports:detail',generation,id,offset)},
}

if (process.env.SK_ELECTRON_TEST === '1') {
  api.host.quitForTest = () => ipcRenderer.invoke('host:test-quit')
  api.host.closeForTest = () => ipcRenderer.invoke('host:test-close')
  api.host.registerPathsForTest=(paths,kind)=>ipcRenderer.invoke('host:test-paths',paths,kind)
}

contextBridge.exposeInMainWorld('shiliao', api)
