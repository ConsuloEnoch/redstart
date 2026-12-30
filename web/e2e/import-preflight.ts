import { expect, type Page } from '@playwright/test'
import type { ImportAssignment, ImportPlan, TaskSnapshot } from '../electron/contracts'
import { demoDocuments } from '../src/domain/catalogue'
import { defaultIngestion } from '../src/domain/ingestion'

export type ImportMode = 'ready' | 'mixed' | 'duplicate' | 'blocked' | 'slow' | 'directory' | 'vectors'

export async function openImport(page: Page, mode: ImportMode = 'mixed') {
  const existing = { ...demoDocuments[0]!, id: 37, title: '重复来源对应的合成文献' }
  await page.addInitScript(({ ingestion, mode, existing }) => {
    const generation = 'qa-review', session = 'qa-session'
    const service = {
      id: 'qa-embed', type: 'embedding', enabled: true, revision: 'one', name: '模拟向量服务',
      model: 'synthetic-embedding', provider: 'custom', protocol: 'openai-compatible',
      capabilities: { max_input_tokens: 8192, supported_dimensions: [1024], default_dimension: 1024 },
    }
    if (mode === 'vectors') {
      ingestion.parser.enabled = false
      Object.assign(ingestion.embedding, { enabled: true, model_id: service.id, dimension: 1024 })
    }
    let sequence = 0
    const idle: TaskSnapshot = {
      task_id: null, state: 'idle', sequence, total: 0, completed: 0, message: '', session_id: session,
    }
    const documents = [
      { id: 'txt', title: 'QA铁路交通', pages: 4, bytes: 3000, formats: ['.txt'], needs_ocr: false },
      { id: 'md', title: 'QA教育资料', pages: 1, bytes: 200, formats: ['.md'], needs_ocr: false },
      { id: 'pdf', title: 'QA待识别扫描件', pages: 7, bytes: 1200, formats: ['.pdf'], needs_ocr: true },
    ].map(unit => ({ ...unit, files: 1, existing_title: false, duplicate: 0, unsupported: 0, errors: [] }))
    const fileUnits = mode === 'mixed' ? documents : mode === 'blocked' ? documents.slice(2) : documents.slice(0, 1)
    const folder = { id: 'folder', kind: 'source-directory', name: '资料汇编', displayPath: 'D:/qa-synthetic/资料汇编' }
    const grants = fileUnits.map(unit => {
      const name = unit.title + unit.formats[0]
      return { id: unit.id, name, displayPath: 'D:/qa-synthetic/' + name, kind: 'file' }
    })
    let plan: ImportPlan
    let scan: TaskSnapshot = idle
    let current: TaskSnapshot = idle
    let rows: TaskSnapshot[] = []
    const listeners = new Set<(snapshot: TaskSnapshot) => void>()
    const fixture = {
      preflightCalls: 0, submitted: 0, taskCancels: 0, chooseModes: [] as string[], reviews: [] as string[][],
      accepted: [] as string[], cancelled: [] as string[], folderModes: [] as string[],
    }
    const publish = (task: TaskSnapshot) => {
      current = task
      for (const listener of listeners) listener(task)
      return task
    }
    function changeTask(id: string, state: TaskSnapshot['state']) {
      const index = rows.findIndex(row => row.task_id === id)
      if (index === -1) throw Error('未知文献任务')
      const next = { ...rows[index]!, state, sequence: ++sequence }
      if (state === 'cancelled') rows.splice(index, 1)
      else rows[index] = next
      return publish(next)
    }
    function reviewUnit(assignment: ImportAssignment) {
      const source = plan.units.find(row => row.id === assignment.id)
      if (!source) throw Error('预检文献与本次来源不符')
      const status = mode === 'duplicate' ? 'duplicate' : source.needs_ocr ? 'blocked' : 'ready'
      return {
        ...source, ...assignment, status, route: source.needs_ocr ? 'ocr' : 'text',
        reasons: status === 'blocked' ? ['请先选择解析模型'] : [],
        document_id: status === 'duplicate' ? existing.id : undefined,
      }
    }
    ;(window as any).__reviewQA = fixture
    ;(window as any).shiliao = {
      host: {
        bootstrap: async () => ({ mode: 'electron', connected: true, renderer: 'qa-fixture', version: 'test',
          trayReady: true, singleInstanceReady: true, protocol: 1, error: '' }),
        reportReady: async () => ({ accepted: true }), onChanged: () => () => {},
      },
      tasks: {
        snapshot: async (id?: string) => id === scan.task_id ? scan : rows.find(row => row.task_id === id) || current,
        list: async () => ({ session_id: session, sequence, rows }),
        usage: async () => ({
          offset: 0, more: false, rows: [{ submission_id: 'test', title: '合成报刊', number: 1, models: ['本地模拟服务'],
            attempts: 8, pages: 100, completed: 80, failed: 1, unknown: 1, reused: 16, reused_fragments: 2,
            measured_fragments: 8, file_bytes: 33554432, largest_file_bytes: 6291456,
            review_pages: 3, note_blocks: 7, first_review: { doc_id: 12, page: 35 },
            resumed: 1, active: true, planned: 160, recorded: true, remaining_seconds: 90 }],
        }),
        documents: async (_generation: string, offset = 0, _query = '', status = 'all') => {
          const selected = rows.filter(row => (status === 'all' || row.state === status) && (row.title || '').includes(_query))
          const counts = {
            all: rows.length, running: rows.filter(row => row.state === 'running').length,
            paused: rows.filter(row => row.state === 'paused').length, pending: 0, attention: 0,
          }
          return { generation, offset, total: selected.length, rows: selected.slice(offset, offset + 50), session_id: session, sequence, counts }
        },
        concurrency: async () => ({ mode: 'auto', limit: 3, automatic_limit: 3, configured_limit: null }),
        onChanged: (listener: (snapshot: TaskSnapshot) => void) => {
          listeners.add(listener)
          return () => listeners.delete(listener)
        },
        pause: async (id: string) => changeTask(id, 'paused'),
        resume: async (id: string) => changeTask(id, 'running'),
        cancel: async (id: string) => {
          fixture.taskCancels++
          fixture.cancelled.push(id)
          if (id !== scan.task_id) return changeTask(id, 'cancelled')
          scan = { ...scan, state: 'cancelled', sequence: ++sequence, result: null }
          return publish(scan)
        },
      },
      workspace: { load: async () => ({ values: null, warning: '' }), save: async () => ({ saved: true }) },
      nativeViews: { reportBounds: async () => ({ accepted: 0 }) },
      libraries: {
        snapshot: async () => ({
          mode: 'ready', generation, path: 'D:/qa-synthetic', name: 'QA合成库', counts: { documents: mode === 'duplicate' ? 1 : 0 },
          warnings: [], schema_version: 16, target_schema: 16, pending_migrations: [],
        }),
        recent: async () => [],
      },
      modelServices: { list: async () => ({ services: mode === 'vectors' ? [service] : [], errors: [] }), presets: async () => [] },
      imports: {
        defaults: async () => ({ generation, config: ingestion }),
        ocrStatus: async () => ({ cpu_available: false, mode: 'qa', message: '不加载模型' }),
        history: async () => ({ generation, offset: 0, total: 0, rows: [] }),
        choose: async (selection: string) => {
          fixture.chooseModes.push(selection)
          return selection === 'directory' ? [folder] : grants
        },
        drop: async () => grants,
        preflight: async (grantIds: string[], _generation: string, _reuse: unknown, folderMode: string) => {
          const n = ++fixture.preflightCalls
          const directory = grantIds.includes(folder.id)
          if (directory) fixture.folderModes.push(folderMode)
          const units = (directory ? documents.slice(0, 2) : fileUnits.filter(unit => grantIds.includes(unit.id)))
            .map(unit => ({ ...unit, id: unit.id + '-' + n, grant_id: directory ? folder.id : unit.id, duplicate: mode === 'duplicate' ? 1 : 0 }))
          plan = {
            id: 'qa-plan-' + n, generation, files: units.length, total_units: units.length, offset: 0,
            duplicate: mode === 'duplicate' ? 1 : 0, unsupported: 0, new_bytes: units.reduce((sum, unit) => sum + unit.bytes, 0), units,
          }
          if (mode === 'directory' && directory) {
            plan.units.forEach((row, index) => { row.source_label = `资料汇编/第${index + 1}册/${row.title}${row.formats[0]}` })
            plan.excluded = [
              { path: '资料汇编/第1册/.lock', reason: '临时文件或锁文件' },
              { path: '资料汇编/第2册/.lock', reason: '临时文件或锁文件' },
              { path: '资料汇编/第2册/' + '合成目录标题'.repeat(10) + '.json', reason: '目录导入不支持此格式' },
            ]
            plan.excluded_total = plan.excluded.length
          }
          scan = {
            ...idle, task_id: 'qa-preflight-' + n, kind: 'preflight', state: mode === 'slow' ? 'running' : 'done',
            sequence: ++sequence, library_generation: generation, result: mode === 'slow' ? null : { plan },
          }
          return publish(scan)
        },
        plan: async (_id: string, _generation: string, offset = 0) => ({ ...plan, offset, units: plan.units.slice(offset, offset + 50) }),
        review: async (_plan: string, _generation: string, assignments: ImportAssignment[], _engine: string, _processing: unknown, offset = 0) => {
          fixture.reviews.push(assignments.map(row => row.id))
          const units = assignments.map(reviewUnit)
          return {
            plan_id: plan.id, generation, revision: 'qa-review', total: units.length, offset,
            usage: mode === 'vectors' ? {
              model: null, selected: 0, local: 0, planned: 0, fragments: 0, seconds: null,
              embedding: { model: service.model, dimension: 1024, eligible_pages: 3, skipped_empty: 1,
                unknown_pages: 0, characters: 2800, estimated_chunks: 4, estimated_batches: 1, budget_limited: false },
            } : { model: '本地模拟服务', selected: 160, local: 60, planned: 100, fragments: 8, seconds: null },
            space: [{ volume: 'D:', required_bytes: 10485760, free_bytes: 1048576000 }],
            ready_count: units.filter(row => row.status === 'ready').length,
            blocked_count: units.filter(row => row.status === 'blocked').length,
            duplicate_count: units.filter(row => row.status === 'duplicate').length,
            units: units.slice(offset, offset + 50),
          }
        },
        submit: async (_id: string, _g: string, _revision: string, assignments: ImportAssignment[], _engine: string, _processing: unknown, submission_id: string) => {
          fixture.submitted++
          const units = assignments.map(reviewUnit)
          const accepted = units.filter(row => row.status === 'ready')
          const rejected = units.filter(row => row.status !== 'ready').map(row => ({ id: row.id, reason: row.reasons[0] || '原件已在库内' }))
          const tasks: TaskSnapshot[] = accepted.map((unit, index) => ({
            task_id: 'job-' + (7 + rows.length + index), logical_task_id: 'doc-' + unit.id,
            job_id: 7 + rows.length + index, kind: 'ingest', library_generation: generation, state: 'running',
            phase: 'processing', title: unit.title, sequence: ++sequence, session_id: session, completed: 0, total: unit.pages,
            message: '正在提取正文', pausable: true, active_count: rows.length + accepted.length, submission_id,
          }))
          rows = [...rows, ...tasks]
          for (const task of tasks) publish(task)
          fixture.accepted.push(...accepted.map(unit => unit.id))
          return {
            submission_id, state: 'accepted', accepted_count: tasks.length, accepted_ids: accepted.map(row => row.id), tasks,
            rejected_count: rejected.length, rejected, total: tasks.length, task_total: tasks.length, task_count: tasks.length, task_offset: 0,
          }
        },
        submission: async () => null,
      },
      catalogue: {
        query: async (_generation: string, _query: unknown, scope: number[] | null) => {
          const match = scope?.length === 1 && scope[0] === existing.id
          return { generation, rows: match ? [existing] : [], ids: match ? [existing.id] : [], total: match ? 1 : 0,
            totalHits: 0, hits: {}, publication: [], types: [], tags: [] }
        },
      },
    }
  }, { ingestion: defaultIngestion(), mode, existing })
  await page.goto('/')
  await page.getByRole('button', { name: '文献管理', exact: true }).click()
  await expect(page.getByRole('button', { name: '导入文件', exact: true })).toBeEnabled()
  await expect(page.getByRole('button', { name: '导入目录', exact: true })).toBeEnabled()
}
