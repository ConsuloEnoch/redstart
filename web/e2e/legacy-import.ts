import { expect, type Page } from '@playwright/test'

const chineseName = `${'延安地区审判志（高波主编；延安市中级人民法院，审判志编纂委员会编）'.repeat(4)}.pdf_by_PaddleOCR-VL-1.5.md`
const compactName = `NoSpaces_${'ArchiveSource'.repeat(18)}.md`

export async function prepare(page: Page, emptyTasks = false) {
  await page.addInitScript(({ chineseName, compactName, emptyTasks }) => {
    const session = 'layout-session'
    const idle = { task_id: null, session_id: session, state: 'idle', sequence: 0, completed: 0, total: 0, message: '' }
    const grants = [
      { id: 'grant-cn', name: chineseName, displayPath: `D:/${'合成资料来源目录'.repeat(18)}/${chineseName}`, kind: 'file' },
      { id: 'grant-compact', name: compactName, displayPath: `D:/${'UnbrokenDirectory'.repeat(15)}/${compactName}`, kind: 'file' },
    ]
    const plan = { id: 'plan', generation: 'layout', files: 2, duplicate: 0, unsupported: 0, new_bytes: 2048, offset: 0, total_units: 2, units: grants.map((grant, index) => ({ id: `unit-${index}`, title: grant.name, existing_title: false, files: 1, pages: 2, bytes: 1024, duplicate: 0, unsupported: 0, needs_ocr: false, formats: ['.md'], errors: [] })) }
    const base = { session_id: session, library_generation: 'layout', sequence: 1, kind: 'ingest', completed: 0, total: 2, message: '', pausable: true,concurrency_limit:3,running_count:1,pending_count:1 }
    let rows: any[] = emptyTasks ? [] : [
      { ...base, task_id: 'running-files', title: '处理中资料批次', state: 'running', job_id: 111, file_count: 2, files: grants.map((grant, index) => ({ id: `file-${index}`, name: grant.name, title: '合成文献', bytes: 1024, bytes_done: 1024, completed: index, total: 2, failed: 0, state: 'running', phase: 'ocr' })) },
      { ...base, task_id: 'waiting-task', title: '排队中的合成长题名待处理批次', state: 'pending', files: [] },
      { ...base, task_id: 'partial-files', title: '部分完成资料批次', state: 'partial', job_id: 113, failed_pages: 1, file_count: 1, files: [{ id: 'failed-file', name: chineseName, title: '失败资料', bytes: 1024, bytes_done: 1024, completed: 1, total: 2, failed: 1, state: 'partial', phase: 'ocr' }] },
    ]
    let current: any = idle
    let sequence = 1
    const listeners = new Set<(value: any) => void>()
    const finish = (id: string, state: string) => {
      const previous = rows.find(row => row.task_id === id)
      if (!previous) throw new Error(`Unknown synthetic task ${id}`)
      current = { ...previous, state, sequence: ++sequence, completed: state === 'done' ? previous.total : previous.completed, files: previous.files.map((file: any) => ({ ...file, state, completed: state === 'done' ? file.total : file.completed })) }
      rows = rows.map(row => row.task_id === id ? current : row)
      listeners.forEach(callback => callback(current))
      return current
    }
    ;(window as any).__importFixture = { finish }
    ;(window as any).shiliao = {
      host: { bootstrap: async () => ({ mode: 'electron', connected: true, renderer: 'layout-only', version: 'test', trayReady: true, singleInstanceReady: true, protocol: 1, error: '' }), reportReady: async () => ({ accepted: true }), onChanged: () => () => {} },
      tasks: { snapshot: async (id?: string) => id ? rows.find(row => row.task_id === id) ?? current : current, list: async () => ({ session_id: session, sequence, rows }), onChanged: (callback: (value: any) => void) => { listeners.add(callback); return () => listeners.delete(callback) }, cancel: async (id: string) => finish(id, 'cancelled'), pause: async (id: string) => finish(id, 'paused'), resume: async (id: string) => finish(id, 'running') },
      workspace: { load: async () => ({ values: null, warning: '' }), save: async () => ({ saved: true }) },
      nativeViews: { reportBounds: async () => ({ accepted: 0 }) },
      modelServices: { list: async () => ({ services: [], presets: [], errors: [] }), presets: async () => [] },
      libraries: { snapshot: async () => ({ mode: 'ready', generation: 'layout', path: 'D:/synthetic', name: '合成布局库', counts: { documents: 0 }, warnings: [], schema_version: 9, target_schema: 9, pending_migrations: [] }), recent: async () => [] },
      imports: {
        ocrStatus: async () => ({ cpu_available: false, mode: 'layout-only', message: '不加载模型' }),
        choose: async () => grants,
        preflight: async () => { current = { ...idle, task_id: 'preview', kind: 'preflight', state: 'done', sequence: ++sequence, library_generation: 'layout', result: { plan } }; return current },
        estimate: async () => ({ generation: 'layout', plan_id: 'plan', engine: 'text', files: 2, documents: 2, pages: 4, rows: plan.units.map(unit => ({ id: unit.id, pages: 2, min_seconds: 1, max_seconds: 4 })), min_seconds: 3, max_seconds: 18, calibrated: false, warnings: ['未校准'], blocked: null }),
        history: async () => ({ generation: 'layout', total: rows.filter(row => row.job_id && ['done', 'partial', 'failed', 'cancelled'].includes(row.state)).length, rows: rows.filter(row => row.job_id && ['done', 'partial', 'failed', 'cancelled'].includes(row.state)).map(row => ({ id: row.job_id, kind: 'ingest', status: row.state, engine: 'text', created_at: '2026-10-12 09:00', done_items: row.state === 'done' ? 2 : 1, skipped_items: 0, failed_items: row.failed_pages ?? 0 })) }),
      },
      catalogue: { query: async () => ({ generation: 'layout', rows: [], ids: [], total: 0, totalHits: 0, hits: {}, publication: [], types: [], tags: [] }) },
    }
  }, { chineseName, compactName, emptyTasks })
  await page.goto('/')
  await page.getByRole('button', { name: '文献管理', exact: true }).click()
  await expect(page.locator('.import-prepare')).toBeVisible()
  await expect(page.locator('.file-task-group')).toHaveCount(emptyTasks ? 0 : 3)
}
