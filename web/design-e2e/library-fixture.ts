import type { Page } from '@playwright/test'
import { demoDocuments } from '../src/domain/catalogue'
import type { LibrarySnapshot, TaskSnapshot } from '../electron/contracts'

type Mode = 'none' | 'ready' | 'needs_upgrade'
type Call = { action: string; args: unknown[] }
type LibraryProbe = {
  calls: Call[]
  recentFails: boolean
  recentList?: 'long' | 'refresh'
  finishRecent?: () => void
  preview: 'ready' | 'drafts' | 'failure'
  readRows?: () => void
  failSort?: () => void
  task: (state: TaskSnapshot['state'], progress?: Partial<TaskSnapshot>) => void
}
declare global { interface Window { __libraryQa: LibraryProbe } }

export const currentName = '江南地方文献库'
export const example = [
  { title: '江岸行记 · 渡口与市集', pages: 84 },
  { title: '北埠商会调查录', pages: 136 },
  { title: '沿江各埠货运月报汇编', pages: 62 },
].map((item, index) => ({ ...demoDocuments[index]!, ...item, id: index + 1, publisher: '合成资料社' }))

export async function start(page: Page, mode: Mode, recentFails = false, documents = example, integrated = false, restoreSort = false, desktopMenu = false) {
  await page.addInitScript(({ mode, currentName, docs, recentFails, integrated, restoreSort, desktopMenu }) => {
    const base = 'D:/合成资料/地方史研究'
    const longPath = base + '/馆藏影印资料/报刊目录整理/江南各埠商情与行业调查/地方报刊增刊及附录/待核对的缩微胶卷与影印本'
    let recents = [
      { id: 'first', kind: 'library', name: currentName, displayPath: base + '/' + currentName },
      { id: 'second', kind: 'library', name: '民国交通史专题库', displayPath: base + '/民国交通史专题库' },
      { id: 'lost', kind: 'library', name: '旧报刊影印本', displayPath: longPath + '/旧报刊影印本',
        available: false, unavailableReason: '路径已失效或不可访问' },
    ]
    let generation = 1
    function snapshot(state: Mode, name = currentName, path = base + '/' + name): LibrarySnapshot {
      return {
        mode: state, generation: 'synth-' + generation, name: state === 'none' ? '未打开资料库' : name,
        path: state === 'none' ? null : path, schema_version: state === 'none' ? null : state === 'ready' ? 12 : 10,
        target_schema: 12, pending_migrations: state === 'needs_upgrade' ? [11, 12] : [],
        counts: state === 'none' ? {} : { documents: docs.length, pages: docs.reduce((n, item) => n + item.pages, 0), files: 4 },
        warnings: [],
      }
    }
    let library = snapshot(mode)
    let onTask: (t: TaskSnapshot) => void = () => {}
    let task: TaskSnapshot = { task_id: null, state: 'idle', sequence: 1, completed: 0, total: 0, message: '', active_count: 0 }
    const calls: Call[] = []
    const record = (action: string, ...args: unknown[]) => calls.push({ action, args })
    const probe: LibraryProbe = {
      calls, recentFails, preview: 'ready',
      task(state, progress) {
        const active = ['pending', 'running', 'stopping', 'paused'].includes(state)
        task = { ...task, state, task_id: 'upgrade-1', kind: mode === 'needs_upgrade' ? 'upgrade' : 'import', sequence: task.sequence + 1,
          completed: 1, total: 3, library_generation: library.generation, active_count: active ? 1 : 0,
          message: active ? '正在创建并验证升级前完整快照…' : '备份校验未通过，已停止升级。',
          error: state === 'failed' ? '无法写入备份目录，请检查可用空间。' : undefined,
          ...progress }
        onTask(task)
      },
    }
    window.__libraryQa = probe
    let token = 0
    const api = {
      host: {
        bootstrap: async () => ({ mode: 'electron', connected: true, renderer: 'electron-chromium', version: integrated ? '0.5.0a18' : '0.5.0a13', protocol: 1,
          trayReady: true, singleInstanceReady: true, error: '' }),
        reportReady: async () => ({ accepted: true }), onChanged: () => () => {}, diagnostics: async () => ({}),
      },
      tasks: { snapshot: async () => task, list: async () => ({ rows: [] }),
        cancel: async () => {
          task = { ...task, state: 'cancelled', sequence: task.sequence + 1, active_count: 0 }
          onTask(task)
          return task
        },
        onChanged: (handler: typeof onTask) => { onTask = handler; return () => {} } },
      workspace: { load: async () => ({ values: null, warning: '' }), save: async () => ({ saved: true }) },
      imports: { ocrStatus: async () => ({ cpu_available: false, mode: 'paused', loaded: false, message: '' }),
        pending: async () => ({ rows: [], total: 0, offset: 0 }) },
      nativeViews: { reportBounds: async () => ({ accepted: 0 }) },
      libraries: {
        snapshot: async () => library,
        recent: async () => {
          if (probe.recentFails) throw Error('最近记录暂时无法读取')
          if (probe.recentList === 'long') {
            const first = recents[0]!
            recents = [first, ...Array.from({ length: 13 }, (_, index) => ({
              ...first, name: '合成参考库 ' + index, displayPath: base + '/' + index, id: 'other-' + index,
            })), { ...first, id: 'copy', displayPath: 'E:/合成异地副本/' + currentName }]
          } else if (probe.recentList === 'refresh') {
            await new Promise<void>(resolve => { probe.finishRecent = resolve })
            recents = recents.map(item => ({ ...item, id: item.id + '-updated' }))
            recents[1]!.name = '已刷新参考库'
          }
          probe.recentList = undefined
          return recents
        },
        forgetRecent: async (id: string) => {
          record('forget', id)
          recents = recents.filter(item => item.id !== id)
          return { removed: true }
        },
        choose: async (kind: string) => {
          record('choose', kind)
          return kind === 'create' ? { id: 'parent', kind: 'parent', displayPath: longPath, name: '合成资料' } : recents[1]
        },
        create: async (id: string, name: string) => {
          record('create', id, name)
          if (name === '同名目录') throw Error('目录已存在，请更换名称。')
          generation++
          library = snapshot('ready', name, longPath + '/' + name)
          return library
        },
        open: async (id: string) => {
          record('open', id)
          const target = recents.find(item => item.id === id)!
          generation++
          library = snapshot('ready', target.name, target.displayPath)
          return library
        },
        upgrade: async (epoch: string) => {
          record('upgrade', epoch)
          probe.task('running')
          return task
        },
      },
      catalogue: {
        query: async (_epoch: string, _q: unknown, _scope: unknown, offset: number, limit: number) => ({
          generation: library.generation, rows: docs.slice(offset, offset + limit), ids: docs.map(doc => doc.id), total: docs.length,
          totalHits: 0, hits: {}, publication: [], tags: [], types: [] }),
        records: async () => ({ generation: library.generation, rows: docs }),
        page: async () => ({ doc: docs[0], page: 1, status: 'done', segments: [{ text: '合成正文', hit: false }], nextOffset: 4, totalChars: 4 }),
        deletePreview: async (epoch: string, ids: number[]) => {
          record('preview', epoch, ids)
          if (probe.preview === 'failure') throw Error('预览暂时不可用。')
          const rows = docs.filter(doc => ids.includes(doc.id)).map(doc => ({
            id: doc.id, title: doc.id === 1 ? '江岸行记 · 渡口与市集（修订本）' : doc.title, page_count: doc.pages + 1,
          }))
          return { token: 'preview-' + ++token, rows, pages: rows.reduce((sum, row) => sum + row.page_count, 0),
            draftCount: probe.preview === 'drafts' ? 1 : 0, keep_files: true, confirmation_required: true }
        },
        deleteConfirm: async (epoch: string, key: string, checked: boolean) => {
          record('confirm', epoch, key, checked)
          // The fixture never changes any disk data. Expiry must require a fresh, unchecked preview.
          if (key === 'preview-1') throw Error('删除预览已失效，请重新检查。')
          docs.splice(0)
          library = snapshot('ready')
          return { deleted: 3, recovery_database: 'synthetic', library }
        },
      },
    }
    if (integrated) {
      Object.assign(api.catalogue, {
        pendingOcr: async (generation: string, ids: number[]) => ({
          generation, epoch: 'synthetic-stable', ids: ids.filter(id => id === 2 || id === 3),
          pending_pages: 160, failed_pages: 5,
        }),
      })
      library.schema_version = library.target_schema = 18
      Object.assign(docs[0]!, { uuid: 'synthetic-doc', entryOrigin: 'manual', pages: 1, ocrDone: 1 })
      const entry = { pageUuid: 'page-1', pageNo: 1, head: 'rev-1', revisionId: 'rev-1',
        text: '江岸行记，记沿江市集与渡口。', source: null, notes: [], links: [] }
      const tableJob = (name: string, result: unknown) => ({
        task_id: 'table-' + name, kind: 'catalogue-table-' + name, state: 'done',
        sequence: ++task.sequence, completed: 1, total: 1, library_generation: library.generation, result,
      })
      const archiveItem = { id: 1, uuid: 'one', title: '水运调查记录', identifier: '水运-1',
        fonds: '交通档案', series: '水运', volume: '调查', originals: 2, signature: 'stable' }
      Object.assign(api, {
        cataloguing: {
          chooseTables: async () => tableJob('select', {
            handle: 'handle', files: [{ name: '档案目录.xlsx', columns: { 文件名: '', 档号: 'identifier' }, rows: 2 }],
            labels: { title: '题名', identifier: '档号', author: '责任者' },
          }),
          request: async (_generation: string, operation: string, args: any = {}) => {
          if (operation === 'archive-browse') {
            const i = args.trail.length
            return { offset: 0, more: false, level: i, rows: i === 3 ? [archiveItem] : [{ label: ['交通档案','水运','调查'][i], count: 1 }] }
          }
          if (operation === 'archive-detail') return { item: archiveItem, offset: 0, more: false, sources: [
            { fileId: 1, hash: '1', name: '原抄本.pdf', basis: 'archive:原抄', page: 1, physical: 4, version: '采用稿' },
            { fileId: 2, hash: '2', name: '补录本.pdf', basis: 'archive:补录', page: 1, physical: 5, version: '采用稿', missing: true },
          ] }
          if (operation === 'archive-link') {
            record(operation, args)
            return { fileId: args.fileId, physical: args.physical, pageUuid: 'page-1' }
          }
          if (operation === 'table-review') {
            record(operation, args)
            return tableJob('review', { token: 'preview', counts: { add: 1, conflict: 1 }, total: 2, offset: 0, status: 'all',
              rows: [{ ref: '1 · 档案 · 2', identifier: '甲一', state: 'add', title: '运费', changes: ['题名 · 运费'] },
                { ref: '1 · 档案 · 3', identifier: '甲二', state: 'conflict', title: '船期', reason: '与库内题名不同', changes: [] }] })
          }
          if (operation === 'table-apply') {
            record(operation, args)
            return tableJob('apply', { written: 1 })
          }
          if (operation === 'fields') return {
            labels: { title: '题名', author: '责任者', identifier: '档号', publisher: '出版社', pub_year: '出版年' },
            fields: [{ id: 'era', name: '所属年代', kind: 'text', active: true, revision: 1, options: [] }], nextOffset: null,
          }
          if (operation === 'edition-list') return { files: [], jobs: [], versions: [
            { version_uuid: 'v1', name: '手录初稿', is_adopted: 1, kind: 'manual', pages: 1 },
          ] }
          if (operation === 'edition-pages') return { rows: [entry], total: 1 }
          if (operation === 'edition-read') return entry
          if (operation === 'edition-revisions') return { rows: [] }
          throw new Error('Unexpected operation ' + operation)
        } },
        vector: { maintenance: async () => ({ ok: true, result: { generation: library.generation, currentSpaceId: null, spaces: [] } }) },
        maintenance: { request: async (_generation: string, operation: string, args: Record<string, unknown> = {}) => {
          if (operation === 'doctor') {
            task = {
              task_id: 'deep', kind: 'library-doctor', state: 'running', sequence: task.sequence + 1,
              active_count: 1, message: '逐件核对原件内容摘要', library_generation: library.generation,
              completed: 5, total: 8, phase: 'originals',
              maintenance_detail: { completed: 12250, total: 25000, unit: '件', elapsed: 56 },
            }
            return task
          }
          if (['index-status', 'index-check', 'confirm'].includes(operation)) {
            record(operation, args)
            const confirm = operation === 'confirm'
            if (confirm && (args.token !== 'rebuild-only' || args.confirmed !== true)) throw Error('预检凭据无效')
            const result = operation === 'index-check' ? { ftsValid: true } : {
              indexStatus: { missing_indexes: confirm ? [] : ['idx_pages_meta', 'idx_pages_source'],
                legacy_pages: confirm ? 0 : 300000, pages: 400000, database_bytes: 21100000000,
                free_bytes: 91234000000, rebuildToken: 'rebuild-only', optimizeToken: confirm ? undefined : 'optimize-only' },
              indexMessage: confirm ? '全文索引已重建并校验' : '',
            }
            task = { task_id: 'indexes-' + task.sequence, kind: confirm ? 'library-index-rebuild' : 'library-' + operation,
              state: 'done', completed: 1, total: 1, sequence: task.sequence + 1, library_generation: library.generation,
              message: '已完成', active_count: 0, result }
            return task
          }
          if (operation !== 'list') throw new Error('Unexpected operation ' + operation)
          return { count: 1, snapshots: [
            { relative: 'backups/synthetic.zip', name: '地方史书目.zip', bytes: 19550, modified: 1735689600, kind: '手动', schema: library.schema_version },
          ], recovery: [] }
        } },
      })
    }
    if (restoreSort) {
      const query = api.catalogue.query
      let step = 0
      Object.assign(api.workspace, {
        load: async () => ({ values:{preferences:{version:1, sortKey:'ocr', descending:true, pageSize:100}}, warning:'' }),
      })
      Object.assign(api.catalogue, {
        query: async (epoch:string, q:unknown, scope:unknown, offset:number, limit:number, key:string, descending:boolean) => {
          record('sort', key, descending, limit)
          const data = await query(epoch, q, scope, offset, limit)
          if (key !== 'ocr') return data
          step++
          const partial = { ...data, rows:[], ids:[], total:0 }
          if (step === 1) return { ...partial, sortPending:{ stage:'order', completed:10880, total:25000, epoch:'stable' } }
          if (step === 2) return new Promise(resolve => {
            probe.readRows = () => resolve({ ...partial, sortPending:{ stage:'rows', completed:24, total:100, epoch:'stable' } })
          })
          return new Promise((_resolve, reject) => {
            probe.failSort = () => reject(new Error('sidecar 请求超时：catalogue.query'))
          })
        },
      })
    }
    if (desktopMenu) {
      let fullScreen = false
      const listeners = new Set<(active: boolean) => void>()
      Object.assign(api, { windowMenu: {
        isFullScreen: async () => fullScreen,
        onFullScreenChanged: (cb: (active: boolean) => void) => {
          listeners.add(cb)
          return () => listeners.delete(cb)
        },
        run: async (action: string) => {
          record('windowMenu', action)
          if (action === 'toggleFullscreen') {
            fullScreen = !fullScreen
            for (const cb of listeners) cb(fullScreen)
          }
        },
      } })
    }
    Object.assign(window, { shiliao: api })
  }, { mode, currentName, docs: documents, recentFails, integrated, restoreSort, desktopMenu })
  await page.goto('/')
}
