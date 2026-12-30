import { createPinia, setActivePinia } from 'pinia'
import { DOMWrapper, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type {
  ElectronApi,
  ImportAssignment,
  ImportPlan,
  ImportReview,
  ImportSubmission,
  ImportUnit,
  IngestionConfig,
  PathGrant,
  TaskSnapshot,
} from '../../electron/contracts'
import { defaultIngestion } from '../domain/ingestion'
import { useDocumentManagementStore } from '../stores/documentManagement'
import { useImportSessionStore } from '../stores/importSession'
import { useLibraryStore } from '../stores/library'
import { useWorkbenchStore } from '../stores/workbench'
import DocumentImportWorkbench from './DocumentImportWorkbench.vue'
import { Select } from './ui/select'

vi.mock('./IngestionSettings.vue', () => ({
  default: {
    props: ['modelValue', 'disabled'],
    template: '<div data-settings :data-disabled="disabled" />',
  },
}))
vi.mock('./TaskProgressList.vue', () => ({ default: { template: '<div data-tasks />' } }))

const idle: TaskSnapshot = { task_id: null, state: 'idle', sequence: 0, total: 0, completed: 0, message: '' }
const file: PathGrant = { id: 'file', name: '铁路.txt', displayPath: 'X:/铁路.txt', kind: 'file' }
const directory: PathGrant = { id: 'folder', name: '年鉴', displayPath: 'X:/年鉴', kind: 'source-directory' }
const scanning: TaskSnapshot = {
  ...idle, task_id: 'scan', state: 'running', sequence: 1, kind: 'preflight', library_generation: 'g',
}
const unit: ImportUnit = {
  id: 'one', title: '铁路', existing_title: false, files: 1, pages: 3, bytes: 1024,
  duplicate: 0, unsupported: 0, needs_ocr: false, formats: ['.txt'], errors: [],
}
const blocked: ImportUnit = { ...unit, id: 'blocked', title: '待识别卷', formats: ['.pdf'], needs_ocr: true }
const duplicate: ImportUnit = { ...unit, id: 'duplicate', title: '已有文献', duplicate: 1 }
const rejectedReason = '请先选择解析模型'
let wrapper: ReturnType<typeof mount> | undefined
let units: ImportUnit[]
let changed: (task: TaskSnapshot) => void
let imports: ElectronApi['imports']

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (error: Error) => void
  const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail })
  return { promise, resolve, reject }
}

function page(offset = 0): ImportPlan {
  return {
    id: 'plan', generation: 'g', files: units.length, duplicate: 0, unsupported: 0, new_bytes: 1024,
    offset, total_units: units.length, units: units.slice(offset, offset + 50),
  }
}

function completed(): TaskSnapshot {
  return { ...scanning, state: 'done', sequence: 3, result: { plan: page() } }
}

function review(rows: ImportAssignment[], offset = 0): ImportReview {
  const sources = new Map(units.map(source => [source.id, source]))
  const checked = rows.map(({ id }) => {
    const source = sources.get(id)!
    if (source.duplicate) {
      return { ...source, status: 'duplicate' as const, document_id: 37, reasons: [], route: 'text' as const }
    }
    if (source.needs_ocr) {
      return { ...source, status: 'blocked' as const, reasons: [rejectedReason], route: 'ocr' as const }
    }
    return { ...source, status: 'ready' as const, reasons: [], route: 'text' as const }
  })
  return {
    plan_id: 'plan', generation: 'g', revision: JSON.stringify(rows), offset, total: checked.length,
    ready_count: checked.filter(item => item.status === 'ready').length,
    blocked_count: checked.filter(item => item.status === 'blocked').length,
    duplicate_count: checked.filter(item => item.status === 'duplicate').length,
    units: checked.slice(offset, offset + 50),
  }
}

function accepted(id: string, rows: ImportAssignment[]): ImportSubmission {
  const tasks = rows.slice(0, 50).map((row, index): TaskSnapshot => ({
    ...idle, task_id: 'task-' + row.id, state: 'pending', kind: 'ingest', job_id: index + 1,
    title: row.title, sequence: index + 4, library_generation: 'g', submission_id: id,
  }))
  return {
    submission_id: id, state: 'accepted', accepted_count: rows.length, rejected_count: 0,
    accepted_ids: rows.map(row => row.id), tasks, rejected: [], task_count: rows.length,
    task_total: rows.length, total: rows.length, task_offset: 0,
  }
}

function sourceRows() {
  return units.map(({ id, title }) => ({ id, title }))
}

function setLibrary(generation: string) {
  useLibraryStore().value = {
    mode: 'ready', generation, path: 'X:/synthetic-' + generation, name: '合成库',
    schema_version: 16, target_schema: 16, pending_migrations: [], counts: {}, warnings: [],
  }
}

beforeEach(() => {
  vi.useFakeTimers()
  setActivePinia(createPinia())
  units = [unit]
  changed = () => {}
  imports = {
    choose: vi.fn(async mode => mode === 'directory' ? [directory] : [file]),
    drop: vi.fn(async () => [file, directory]),
    preflight: vi.fn(async () => completed()),
    plan: vi.fn(async (_id, _generation, offset) => page(offset)),
    review: vi.fn(async (_id, _generation, rows, _engine, _processing, offset) => review(rows, offset)),
    submit: vi.fn(async (_id, _generation, _revision, rows, _engine, _processing, id) => accepted(id, rows)),
    submission: vi.fn(async () => null),
    defaults: vi.fn(async generation => ({ generation, config: defaultIngestion() })),
    start: vi.fn(), files: vi.fn(), pdfMetadata: vi.fn(), estimate: vi.fn(), resume: vi.fn(),
    ocrStatus: vi.fn(), history: vi.fn(), detail: vi.fn(),
  }
  window.shiliao = {
    nativeViews: { reportBounds: vi.fn(async () => ({ accepted: 0 })) },
    tasks: {
      snapshot: vi.fn(async () => completed()),
      cancel: vi.fn(async () => ({ ...scanning, state: 'cancelled' })),
      onChanged: vi.fn(callback => { changed = callback; return () => {} }),
    },
    imports,
    modelServices: { list: vi.fn(async () => ({ services: [], errors: [] })), presets: vi.fn(async () => []) },
  } as unknown as ElectronApi
  setLibrary('g')
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
  delete window.shiliao
  vi.useRealTimers()
  vi.restoreAllMocks()
  document.body.innerHTML = ''
})

async function render(connected = true) {
  wrapper = mount(DocumentImportWorkbench, { props: { task: idle, connected }, attachTo: document.body })
  await flushPromises()
}

const body = () => new DOMWrapper(document.body)
const dialog = () => body().get('[role="dialog"]')
const button = (label: string) => body().findAll('button').find(node => node.text() === label)!
const submissions = () => vi.mocked(imports.submit!).mock.calls
async function selectValue(label: string, value: string) {
  const control = wrapper!.findAllComponents(Select).find(item => item.find('[aria-label="' + label + '"]').exists())!
  control.vm.$emit('update:modelValue', value)
  await flushPromises()
}
async function settle() {
  await flushPromises()
  await vi.advanceTimersByTimeAsync(500)
  await flushPromises()
}
async function choose(label = '导入文件') {
  await button(label).trigger('click')
  await settle()
}
async function drop() {
  const files = [new File(['原件'], '铁路.txt'), new File([], '年鉴')]
  await wrapper!.get('.import-modern').trigger('drop', { dataTransfer: { files, types: ['Files'] } })
  await settle()
  return files
}

function expectNoReviewUI() {
  expect(wrapper!.find('table').exists()).toBe(false)
  expect(wrapper!.find('[aria-label="导入摘要"]').exists()).toBe(false)
  expect(wrapper!.find('[aria-label^="入库题名 "]').exists()).toBe(false)
  expect(wrapper!.find('[aria-label^="预填元数据 "]').exists()).toBe(false)
  expect(wrapper!.find('[aria-label^="查看原件 "]').exists()).toBe(false)
  expect(wrapper!.find('[data-settings]').exists()).toBe(true)
  expect(wrapper!.find('[data-tasks]').exists()).toBe(true)
  for (const label of ['待导入文献', '提交就绪', '导入 0 篇', '重新检查', '批填元数据', '清空待导入', '移除已勾选', '更多操作']) {
    expect(wrapper!.text()).not.toContain(label)
  }
}

function expectAvailable() {
  expect(button('导入文件').attributes('disabled')).toBeUndefined()
  expect(button('导入目录').attributes('disabled')).toBeUndefined()
  expect(body().find('[role="dialog"]').exists()).toBe(false)
  expectNoReviewUI()
}

it('waits for the current library settings before accepting a selection or a drop', async () => {
  const defaults = deferred<{ generation: string; config: IngestionConfig }>()
  vi.mocked(imports.defaults!).mockReturnValueOnce(defaults.promise)
  await render()
  expectNoReviewUI()
  expect(button('导入文件').attributes()).toHaveProperty('disabled')
  expect(button('导入目录').attributes()).toHaveProperty('disabled')
  await drop()
  expect(imports.drop).not.toHaveBeenCalled()
  const config = defaultIngestion()
  config.parser.enabled = false
  config.embedding.enabled = false
  defaults.resolve({ generation:'g', config })
  await settle()
  expectAvailable()
  await choose()
  expect(submissions()[0]![4]).toBe('store')
  expect(submissions()[0]![5].ingestion?.parser.enabled).toBe(false)
})

it('leaves all import entrances disabled while disconnected', async () => {
  await render(false)
  expect(button('导入文件').attributes()).toHaveProperty('disabled')
  expect(button('导入目录').attributes()).toHaveProperty('disabled')
  await drop()
  expect(imports.preflight).not.toHaveBeenCalled()
  expect(imports.submit).not.toHaveBeenCalled()
})

it('previews eligible OCR pages and a user-entered price without submitting on cancel', async () => {
  await render()
  const usage = { selected: 10, planned: 4, local: 6, fragments: 2, model: '合成 OCR', seconds: null }
  vi.mocked(imports.review!).mockImplementation(async (_id, _generation, rows) => ({ ...review(rows), usage }))
  await wrapper!.get('.source-picker [role="checkbox"]').trigger('click')
  await choose('导入文件')
  expect(imports.submit).not.toHaveBeenCalled()
  expect(dialog().text()).toContain('预计发送 4 页')
  expect(dialog().text()).toContain('处理时间 未知')
  await dialog().get('input').setValue('0.05')
  expect(dialog().text()).toContain('0.20 元')
  await button('取消导入').trigger('click')
  await settle()
  expect(imports.submit).not.toHaveBeenCalled()
  await choose('导入文件')
  await button('提交所列文献').trigger('click')
  await settle()
  expect(imports.submit).toHaveBeenCalledTimes(1)
})

it('does not submit a saved service id when its revision cannot be verified', async () => {
  await render()
  useImportSessionStore().ingestion.parser.model_id = 'missing-ocr'
  await choose()
  expect(dialog().text()).toContain('无法核对所选模型服务')
  expect(imports.submit).not.toHaveBeenCalled()
  await button('返回导入').trigger('click')
  useImportSessionStore().ingestion.parser.enabled = false
  await choose()
  expect(imports.submit).toHaveBeenCalledTimes(1)
  expectAvailable()
})

it.each([
  ['导入文件', 'files', file.id],
  ['导入目录', 'directory', directory.id],
] as const)('starts %s with no intermediate editor, confirmation or extra scan', async (label, mode, grant) => {
  await render()
  expectAvailable()
  expect(wrapper!.get('[aria-label="目录拆篇方式"]').text()).toContain('每文件一篇')
  await choose(label)
  expect(imports.choose).toHaveBeenCalledWith(mode)
  expect(imports.preflight).toHaveBeenCalledExactlyOnceWith([grant], 'g', undefined, 'by_file')
  expect(imports.review).toHaveBeenCalledTimes(1)
  expect(imports.submit).toHaveBeenCalledTimes(1)
  const [planId, generation, revision, rows, engine, settings, id] = submissions()[0]!
  expect({ planId, generation, revision, rows }).toEqual({
    planId:'plan', generation:'g', revision:JSON.stringify(sourceRows()), rows:sourceRows(),
  })
  expect(engine).toBe('profile')
  expect(settings.remote_confirmed).toBe(true)
  expect(id).toMatch(/^[0-9a-f]{32}$/)
  expect(wrapper!.emitted('snapshot')?.flat()).toContainEqual(expect.objectContaining({ task_id:'task-one', kind:'ingest' }))
  expect(wrapper!.text()).toContain('已加入 1 篇')
  expect(imports.start).not.toHaveBeenCalled()
  expect(imports.pdfMetadata).not.toHaveBeenCalled()
  expect(imports.files).not.toHaveBeenCalled()
  expectAvailable()
  await vi.advanceTimersByTimeAsync(10000)
  expect(wrapper!.text()).not.toContain('已加入 1 篇')
})

it('keeps two separate default titles even when the source names are identical', async () => {
  units = [{ ...unit, source_label: '记录/一/铁路.txt' }, { ...unit, id: 'second', source_label: '记录/二/铁路.txt' }]
  await render()
  await choose('导入目录')
  expect(submissions()[0]![3]).toEqual([{ id:'one',title:'铁路' }, { id:'second',title:'铁路' }])
  expect(wrapper!.text()).toContain('已加入 2 篇')
  expectAvailable()
  await button('查看分篇结果').trigger('click')
  await settle()
  expect(dialog().text()).toContain('记录/一/铁路.txt')
  expect(dialog().text()).toContain('记录/二/铁路.txt')
  expect(imports.submit).toHaveBeenCalledTimes(1)
})

it.each([true, false])('lists skipped paths across pages, submitting only supported originals (eligible=%s)', async eligible => {
  units = eligible ? [{ ...unit, source_label: '合成/甲卷', files: 2 }] : []
  const excluded = Array.from({ length: 51 }, (_, i) => ({ path: `合成/${i}/.lock`, reason: '临时文件或锁文件' }))
  const plan = (offset: number) => ({ ...page(offset), excluded_total: excluded.length, excluded: excluded.slice(offset, offset + 50) })
  vi.mocked(imports.preflight).mockResolvedValue({ ...completed(), result: { plan: plan(0) } })
  vi.mocked(imports.plan).mockImplementation(async (_id, _g, offset = 0) => plan(offset))
  await render()
  await choose('导入目录')
  expect(imports.plan).toHaveBeenCalledExactlyOnceWith('plan', 'g', 50)
  expect(imports.submit).toHaveBeenCalledTimes(eligible ? 1 : 0)
  expect(dialog().text()).toContain('已跳过 51 项')
  expect(dialog().text()).toContain('合成/50/.lock')
  expect(dialog().text()).toContain('临时文件或锁文件')
  if (eligible) {
    expect(submissions()[0]![3]).toEqual(sourceRows())
    expect(dialog().text()).toContain('1 篇已加入任务')
    expect(dialog().text()).toContain('合成/甲卷（2 件原件）')
    expect(dialog().text()).not.toContain('未导入')
  } else {
    expect(dialog().text()).toContain('未能导入')
    expect(imports.review).not.toHaveBeenCalled()
  }
  await button('返回导入').trigger('click')
  await settle()
  expectAvailable()
})

it('does not count exclusions against the limit, and will not resubmit accepted rows on reselection', async () => {
  units = Array.from({ length: 4096 }, (_, i) => ({ ...unit, id:`u${i}`, title:`卷${i}` }))
  vi.mocked(imports.preflight).mockResolvedValueOnce({
    ...completed(), result: { plan: { ...page(), total_units: 4097 } },
  })
  await render()
  await choose('导入目录')
  expect(dialog().text()).toContain('4096')
  expect(imports.submit).not.toHaveBeenCalled()
  await button('返回导入').trigger('click')
  await settle()
  const plan = (offset: number) => ({ ...page(offset), excluded_total: 1,
    excluded: offset ? [] : [{ path: '文献/.lock', reason: '临时文件或锁文件' }] })
  vi.mocked(imports.preflight).mockResolvedValueOnce({ ...completed(), result: { plan: plan(0) } })
  vi.mocked(imports.plan).mockImplementation(async (_id, _g, offset = 0) => plan(offset))
  await choose('导入目录')
  expect(submissions()[0]![3]).toHaveLength(4096)
  expect(dialog().text()).toContain('4096 篇已加入任务')
  await button('返回导入').trigger('click')
  await settle()
  units = [{ ...units[4095]!, duplicate: 1 }, { ...unit, id:'u4096', title:'卷4096' }]
  await choose('导入目录')
  expect(submissions()).toHaveLength(2)
  expect(submissions()[1]![3]).toEqual([{ id:'u4096', title:'卷4096' }])
  expect(dialog().text()).toContain('卷4095')
  expect(dialog().text()).toContain('原件已在库中')
})

it('keeps selections beyond one legacy request together on a paged host', async () => {
  units = Array.from({ length: 4097 }, (_, i) => ({ ...unit, id: `u${i}`, title: `卷${i}` }))
  const rows = sourceRows()
  const first = review(rows)
  imports.reviewPage = vi.fn(async (_plan, _generation, revision, offset) => ({
    ...first, revision, offset,
    units: units.slice(offset, offset + 50).map(row => ({
      ...row, status: 'ready' as const, reasons: [], route: 'text' as const,
    })),
  }))
  await render()
  await choose('导入目录')
  expect(imports.review).toHaveBeenCalledTimes(1)
  expect(imports.reviewPage).toHaveBeenCalledTimes(81)
  expect(submissions()).toHaveLength(1)
  expect(submissions()[0]![3]).toEqual(rows)
})

it('preflights a mixed drop once and submits just the granted sources', async () => {
  await render()
  const files = await drop()
  expect(imports.drop).toHaveBeenCalledExactlyOnceWith(files)
  expect(imports.choose).not.toHaveBeenCalled()
  expect(imports.preflight).toHaveBeenCalledExactlyOnceWith(['file','folder'], 'g', undefined, 'by_file')
  expect(submissions()[0]![3]).toEqual(sourceRows())
  expectAvailable()
})

it('returns to the importer without starting work when the source picker is cancelled', async () => {
  vi.mocked(imports.choose).mockResolvedValueOnce([])
  await render()
  await choose()
  expect(imports.preflight).not.toHaveBeenCalled()
  expect(imports.review).not.toHaveBeenCalled()
  expect(imports.submit).not.toHaveBeenCalled()
  expectAvailable()
})

it('does not send an empty list to review or submit when a directory yields no documents', async () => {
  units = []
  await render()
  await choose('导入目录')
  expect(imports.preflight).toHaveBeenCalledTimes(1)
  expect(imports.review).not.toHaveBeenCalled()
  expect(imports.submit).not.toHaveBeenCalled()
  expectNoReviewUI()
  expect(dialog().text()).toContain('未能导入')
})

it('locks both pickers and ignores drag-and-drop during a pending picker request', async () => {
  const picker = deferred<PathGrant[]>()
  vi.mocked(imports.choose).mockReturnValueOnce(picker.promise)
  await render()
  await button('导入文件').trigger('click')
  await flushPromises()
  expect(button('导入目录').attributes()).toHaveProperty('disabled')
  await drop()
  expect(imports.drop).not.toHaveBeenCalled()
  expect(imports.preflight).not.toHaveBeenCalled()
  picker.resolve([file])
  await settle()
  expect(imports.choose).toHaveBeenCalledTimes(1)
  expect(imports.submit).toHaveBeenCalledTimes(1)
  expectAvailable()
})

it('starts a fresh request for the next import and never repeats a successful one on remount', async () => {
  await render()
  await choose()
  wrapper!.unmount()
  await render()
  await settle()
  expect(imports.preflight).toHaveBeenCalledTimes(1)
  expect(imports.submit).toHaveBeenCalledTimes(1)
  expectAvailable()
  await choose('导入目录')
  expect(imports.preflight).toHaveBeenLastCalledWith(['folder'], 'g', undefined, 'by_file')
  expect(submissions()).toHaveLength(2)
  expect(submissions()[0]![6]).not.toBe(submissions()[1]![6])
})

it.each(['by_subfolder','single_doc'] as const)('uses the selected %s split rule when importing a directory', async mode => {
  await render()
  await selectValue('目录拆篇方式', mode)
  await choose('导入目录')
  expect(imports.preflight).toHaveBeenCalledExactlyOnceWith([directory.id], 'g', undefined, mode)
  expect(imports.submit).toHaveBeenCalledTimes(1)
})

it('submits only ready documents with their exact revision and reports omitted documents in a dialog', async () => {
  units = [unit, blocked, duplicate]
  await render()
  await choose()
  const ready = [{id:unit.id, title:unit.title}]
  const calls = vi.mocked(imports.review!).mock.calls
  expect(calls.map(call => call[2])).toEqual([sourceRows(), ready])
  expect(submissions()).toHaveLength(1)
  expect(submissions()[0]![2]).toBe(JSON.stringify(ready))
  expect(submissions()[0]![3]).toEqual(ready)
  expect(dialog().text()).toContain('部分文献未导入')
  expect(dialog().text()).toContain(blocked.title)
  expect(dialog().text()).toContain(rejectedReason)
  expect(dialog().text()).toContain(duplicate.title)
  expect(dialog().text()).toContain('1 篇已加入任务')
  expectNoReviewUI()
  await button('返回导入').trigger('click')
  await settle()
  expectAvailable()
  expect(imports.submit).toHaveBeenCalledTimes(1)
})

it('never calls submit when all sources are blocked, and Escape closes only the feedback', async () => {
  units = [blocked]
  await render()
  await choose()
  expect(imports.submit).not.toHaveBeenCalled()
  expect(dialog().text()).toContain('未能导入')
  expect(dialog().text()).toContain(blocked.title)
  expect(dialog().text()).toContain(rejectedReason)
  expect(wrapper!.text()).not.toContain('已加入 0 篇')
  await dialog().trigger('keydown', { key:'Escape', code:'Escape' })
  await settle()
  expectAvailable()
  expect(window.shiliao!.tasks.cancel).not.toHaveBeenCalled()
  expect(imports.submit).not.toHaveBeenCalled()
})

it('opens the existing document by identifier and generation without restarting processing', async () => {
  units = [duplicate]
  useWorkbenchStore().activeNav = 'documents'
  await render()
  await choose()
  expect(dialog().text()).toContain('未能导入')
  expect(dialog().text()).toContain(duplicate.title)
  await button('在全目查看').trigger('click')
  expect(useDocumentManagementStore().catalogueTarget).toEqual({ generation: 'g', id: 37 })
  expect(useWorkbenchStore().activeNav).toBe('catalogue')
  expect(imports.submit).not.toHaveBeenCalled()
})

it('retains the server rejection after an initially ready source changes', async () => {
  vi.mocked(imports.submit!).mockImplementationOnce(async (_p,_g,_r,_rows,_e,_s,id) => ({
    ...accepted(id, []),
    rejected_count:1,
    rejected:[{id:unit.id, reason:'来源在提交前已改动'}],
  }))
  await render()
  await choose()
  expect(dialog().text()).toContain('未能导入')
  expect(dialog().text()).toContain(unit.title)
  expect(dialog().text()).toContain('来源在提交前已改动')
  expect(wrapper!.text()).not.toContain('已加入 0 篇')
  expect(imports.submission).not.toHaveBeenCalled()
  expect(imports.submit).toHaveBeenCalledTimes(1)
})

it('combines preflight problems and late rejections in the same result', async () => {
  const late = { ...unit, id:'late', title:'临时移动的来源' }
  units = [unit,blocked,late]
  vi.mocked(imports.submit!).mockImplementationOnce(async (_p,_g,_r,rows,_e,_s,id) => ({
    ...accepted(id, rows.slice(0,1)),
    rejected_count:1,
    rejected:[{id:late.id, reason:'提交时找不到原件'}],
  }))
  await render()
  await choose()
  const text = dialog().text()
  expect(text).toContain('部分文献未导入')
  for (const message of [blocked.title, rejectedReason, late.title, '提交时找不到原件']) expect(text).toContain(message)
  expect(text).toContain('1 篇已加入任务')
  expect(imports.submit).toHaveBeenCalledTimes(1)
})

it.each(['text', 'ocr'] as const)('asks only about ambiguous mixed sources and admits them as %s once chosen', async source => {
  const mixed = { ...unit, id:'mixed', title:'合成目录', files:2, formats:['.pdf','.txt'] }
  units = [unit,mixed]
  vi.mocked(imports.review!).mockImplementation(async (_p,_g,rows) => {
    const report = review(rows)
    const item = report.units.find(row => row.id === mixed.id)
    if (item && !rows.find(row => row.id === item.id)?.body_source) {
      item.requires_body_source = true
      item.status = 'blocked'
      item.reasons = ['请选择正文来源']
      report.ready_count--
      report.blocked_count++
    }
    return report
  })
  await render()
  await choose('导入目录')
  expect(submissions()[0]![3]).toEqual([{id:unit.id,title:unit.title}])
  expect(button('导入混合原件').attributes()).toHaveProperty('disabled')
  await selectValue('正文来源', source)
  await button('导入混合原件').trigger('click')
  await settle()
  expect(submissions()).toHaveLength(2)
  expect(submissions()[1]![3]).toEqual([{id:mixed.id,title:mixed.title,body_source:source}])
  expect(submissions()[1]![6]).not.toBe(submissions()[0]![6])
  expect(imports.preflight).toHaveBeenCalledTimes(1)
  expect(wrapper!.text()).toContain('已加入 2 篇')
  expectAvailable()
})

it('waits for final preflight instead of admitting from an incomplete progress event', async () => {
  units = [unit, { ...unit, id:'second', title:'乙' }]
  const partial = { ...scanning, result:{ plan:{ ...page(), total_units:1, units:[unit] } } }
  vi.mocked(imports.preflight).mockResolvedValue(partial)
  vi.mocked(window.shiliao!.tasks.snapshot).mockResolvedValue(partial)
  await render()
  await choose()
  expect(imports.review).not.toHaveBeenCalled()
  expect(imports.submit).not.toHaveBeenCalled()
  changed({ ...completed(), task_id:'unrelated' })
  await settle()
  expect(imports.review).not.toHaveBeenCalled()
  vi.mocked(window.shiliao!.tasks.snapshot).mockResolvedValue(completed())
  changed(completed())
  await settle()
  expect(submissions()[0]![3]).toEqual(sourceRows())
  changed(completed())
  await settle()
  expect(submissions()).toHaveLength(1)
})

it('loads every plan and review page before admitting a large batch once', async () => {
  units = Array.from({length:105}, (_,i)=>({...unit,id:'u'+i,title:'册'+i}))
  const last = deferred<ImportPlan>()
  vi.mocked(imports.plan).mockImplementation(async (_id,_g,offset=0) => offset===100 ? last.promise : page(offset))
  await render()
  await choose('导入目录')
  expect(vi.mocked(imports.plan).mock.calls.map(call=>call[2])).toEqual([50,100])
  expect(imports.review).not.toHaveBeenCalled()
  expect(imports.submit).not.toHaveBeenCalled()
  last.resolve(page(100))
  await settle()
  expect(vi.mocked(imports.review!).mock.calls.map(call=>call[5] || 0)).toEqual([0,50,100])
  expect(submissions()).toHaveLength(1)
  expect(submissions()[0]![3]).toEqual(sourceRows())
  expect(wrapper!.text()).toContain('已加入 105 篇')
  expectAvailable()
})

it('keeps the last page problem visible after a 50-document admission', async () => {
  units = [...Array.from({length:50}, (_,i)=>({...unit,id:'u'+i,title:'册'+i})),blocked]
  await render()
  await choose('导入目录')
  const ready = sourceRows().slice(0,50)
  expect(submissions()[0]![3]).toEqual(ready)
  expect(submissions()[0]![2]).toBe(JSON.stringify(ready))
  expect(dialog().text()).toContain(blocked.title)
  expect(dialog().text()).toContain(rejectedReason)
  expect(dialog().text()).toContain('50 篇已加入任务')
})

it('refuses to admit an incomplete plan when a remaining page is empty', async () => {
  units = Array.from({length:51}, (_,i)=>({...unit,id:'u'+i,title:'册'+i}))
  vi.mocked(imports.plan).mockResolvedValue({ ...page(50), units:[] })
  await render()
  await choose()
  expect(imports.submit).not.toHaveBeenCalled()
  expect(imports.review).not.toHaveBeenCalled()
  expect(dialog().text()).toContain('未能导入')
})

it('rejects mixed revisions across review pages before creating any task', async () => {
  units = Array.from({length:51}, (_,i)=>({...unit,id:'u'+i,title:'册'+i}))
  vi.mocked(imports.review!).mockImplementation(async (_p,_g,rows,_e,_s,offset=0) => {
    const value = review(rows,offset)
    return offset ? {...value,revision:'different'} : value
  })
  await render()
  await choose()
  expect(imports.submit).not.toHaveBeenCalled()
  expect(dialog().text()).toContain('未能导入')
})

it.each([
  ['a stale task', () => ({ ...completed(), library_generation:'old' })],
  ['another task type', () => ({ ...completed(), kind:'ingest' })],
  ['a stale plan', () => ({ ...completed(), result:{plan:{...page(),generation:'old'}} })],
  ['an excessive batch', () => ({ ...completed(), result:{plan:{...page(),total_units:4097}} })],
  ['duplicate source ids', () => ({ ...completed(), result:{plan:{...page(),units:[unit,unit],total_units:2}} })],
] as const)('rejects %s without submitting any source', async (_label, createTask) => {
  vi.mocked(imports.preflight).mockResolvedValueOnce(createTask())
  await render()
  await choose()
  expect(dialog().text()).toContain('未能导入')
  expect(imports.review).not.toHaveBeenCalled()
  expect(imports.submit).not.toHaveBeenCalled()
})

it.each(['plan','generation','identity','duplicate'] as const)('refuses review with invalid %s', async fault => {
  units = [unit, { ...unit, id:'second', title:'乙' }]
  const report = review(sourceRows())
  if (fault==='plan') report.plan_id='old'
  if (fault==='generation') report.generation='old'
  if (fault==='identity') report.units[1]!.id='unrelated'
  if (fault==='duplicate') report.units[1]!.id=report.units[0]!.id
  vi.mocked(imports.review!).mockResolvedValueOnce(report)
  await render()
  await choose()
  expect(dialog().text()).toContain('未能导入')
  expect(imports.submit).not.toHaveBeenCalled()
})

it('stops before admission when the ready subset loses its eligibility', async () => {
  units = [unit,blocked]
  vi.mocked(imports.review!).mockImplementation(async (_p,_g,rows) => {
    const report = review(rows)
    if (rows.length === 1) {
      report.ready_count = 0
      report.blocked_count = 1
      report.units[0]!.status = 'blocked'
      report.units[0]!.reasons = ['文件在检查后发生变化']
    }
    return report
  })
  await render()
  await choose()
  expect(imports.review).toHaveBeenCalledTimes(2)
  expect(imports.submit).not.toHaveBeenCalled()
  expect(dialog().text()).toContain('未能导入')
  expect(dialog().text()).toContain('检查结果已变化')
})

it('reports a review failure without creating an unknown admission to retry', async () => {
  vi.mocked(imports.review!).mockRejectedValueOnce(new Error('检查无法完成'))
  await render()
  await choose()
  expect(dialog().text()).toContain('检查无法完成')
  expect(button('按原请求重试')).toBeUndefined()
  expect(imports.submit).not.toHaveBeenCalled()
  expect(imports.submission).not.toHaveBeenCalled()
  expect(useImportSessionStore().pending).toHaveLength(0)
  await button('返回导入').trigger('click')
  await settle()
  expectAvailable()
})

it('reports a failed local scan without calling any admission endpoints', async () => {
  vi.mocked(imports.preflight).mockResolvedValueOnce({ ...scanning, state:'failed', error:'预检读取失败' })
  await render()
  await choose()
  expect(dialog().text()).toContain('预检读取失败')
  expect(imports.review).not.toHaveBeenCalled()
  expect(imports.submit).not.toHaveBeenCalled()
  expect(imports.submission).not.toHaveBeenCalled()
})

it('stops a running preflight and discards its late terminal event', async () => {
  vi.mocked(imports.preflight).mockResolvedValue(scanning)
  vi.mocked(window.shiliao!.tasks.snapshot).mockResolvedValue(scanning)
  await render()
  await choose()
  await button('停止检查').trigger('click')
  await settle()
  expect(window.shiliao!.tasks.cancel).toHaveBeenCalledWith('scan')
  changed(completed())
  await settle()
  expect(imports.review).not.toHaveBeenCalled()
  expect(imports.submit).not.toHaveBeenCalled()
  expectAvailable()
})

it('stops while review is pending and ignores the delayed result', async () => {
  const pending = deferred<ImportReview>()
  vi.mocked(imports.review!).mockReturnValueOnce(pending.promise)
  await render()
  await choose()
  await button('停止检查').trigger('click')
  await flushPromises()
  pending.resolve(review(sourceRows()))
  await settle()
  expect(imports.submit).not.toHaveBeenCalled()
  expectAvailable()
})

it('cancels a preflight when navigating away before admission', async () => {
  vi.mocked(imports.preflight).mockResolvedValue(scanning)
  vi.mocked(window.shiliao!.tasks.snapshot).mockResolvedValue(scanning)
  await render()
  await choose()
  wrapper!.unmount()
  await flushPromises()
  expect(window.shiliao!.tasks.cancel).toHaveBeenCalledWith('scan')
  changed(completed())
  await render()
  await settle()
  expect(imports.preflight).toHaveBeenCalledTimes(1)
  expect(imports.submit).not.toHaveBeenCalled()
  expectAvailable()
})

it('can retry a failed local check with a fresh selection', async () => {
  vi.mocked(imports.preflight).mockRejectedValueOnce(new Error('原件无法访问'))
  await render()
  await choose()
  expect(dialog().text()).toContain('原件无法访问')
  expect(imports.submit).not.toHaveBeenCalled()
  await button('返回导入').trigger('click')
  await settle()
  await choose()
  expectAvailable()
  expect(imports.submit).toHaveBeenCalledTimes(1)
})

it('ignores an old picker and does not pass its path grants into a new library', async () => {
  const picker = deferred<PathGrant[]>()
  vi.mocked(imports.choose).mockReturnValueOnce(picker.promise)
  await render()
  await choose()
  setLibrary('next')
  await flushPromises()
  picker.resolve([file])
  await settle()
  expect(imports.defaults).toHaveBeenLastCalledWith('next')
  expect(imports.preflight).not.toHaveBeenCalled()
  expectAvailable()
})

it('discards review results that arrive after the library changed', async () => {
  const pending = deferred<ImportReview>()
  vi.mocked(imports.review!).mockReturnValueOnce(pending.promise)
  await render()
  await choose()
  expect(imports.review).toHaveBeenCalledTimes(1)
  setLibrary('next')
  await flushPromises()
  pending.resolve(review(sourceRows()))
  await settle()
  expect(imports.submit).not.toHaveBeenCalled()
  expectAvailable()
})

it('ignores delayed review failure after stopping and beginning another import', async () => {
  const previous = deferred<ImportReview>()
  vi.mocked(imports.review!).mockReturnValueOnce(previous.promise)
  await render()
  await choose()
  await button('停止检查').trigger('click')
  await settle()
  await choose()
  previous.reject(new Error('已停止的检查反馈'))
  await settle()
  expect(imports.submit).toHaveBeenCalledTimes(1)
  expect(body().text()).not.toContain('已停止的检查反馈')
  expectAvailable()
})

it('prevents concurrent requests while the server receives an admission', async () => {
  const response = deferred<ImportSubmission>()
  vi.mocked(imports.submit!).mockReturnValueOnce(response.promise)
  await render()
  await choose()
  expect(submissions()).toHaveLength(1)
  expect(button('导入文件').attributes()).toHaveProperty('disabled')
  expect(button('导入目录').attributes()).toHaveProperty('disabled')
  expect(button('停止检查')).toBeUndefined()
  await drop()
  expect(imports.drop).not.toHaveBeenCalled()
  response.resolve(accepted(submissions()[0]![6],sourceRows()))
  await settle()
  expect(imports.submit).toHaveBeenCalledTimes(1)
  expectAvailable()
})

it('queries a lost admission response once by the original submission id', async () => {
  vi.mocked(imports.submit!).mockRejectedValueOnce(new Error('连接中断'))
  vi.mocked(imports.submission!).mockImplementationOnce(async (_g,id) => accepted(id, sourceRows()))
  await render()
  await choose()
  const id = submissions()[0]![6]
  expect(imports.submission).toHaveBeenCalledExactlyOnceWith('g',id)
  expect(imports.submit).toHaveBeenCalledTimes(1)
  expect(wrapper!.text()).toContain('已加入 1 篇')
  expectAvailable()
})

it('can explicitly query an unresolved receipt without a second admission', async () => {
  vi.mocked(imports.submit!).mockRejectedValueOnce(new Error('连接中断'))
  await render()
  await choose()
  const id = submissions()[0]![6]
  expect(imports.submission).toHaveBeenCalledExactlyOnceWith('g',id)
  expect(dialog().text()).toContain('按原请求重试')
  vi.mocked(imports.submission!).mockResolvedValueOnce(accepted(id, sourceRows()))
  await button('查询结果').trigger('click')
  await settle()
  expect(imports.submission).toHaveBeenCalledTimes(2)
  expect(imports.submission).toHaveBeenLastCalledWith('g',id)
  expect(imports.submit).toHaveBeenCalledTimes(1)
  expectAvailable()
})

it.each(['查询结果', '按原请求重试'])('retains omitted documents after %s confirms the ready subset', async action => {
  units = [unit,blocked,duplicate]
  vi.mocked(imports.submit!).mockRejectedValueOnce(new Error('连接中断'))
  await render()
  await choose()
  const [,,,rows,,,id] = submissions()[0]!
  expect(rows).toEqual([{id:unit.id,title:unit.title}])
  vi.mocked(imports.submission!).mockResolvedValueOnce(accepted(id,rows))
  await button(action).trigger('click')
  await settle()
  expect(dialog().text()).toContain('1 篇已加入任务')
  expect(dialog().text()).toContain(duplicate.title)
  expect(dialog().text()).toContain(blocked.title)
  expect(imports.submit).toHaveBeenCalledTimes(action === '查询结果' ? 1 : 2)
})

it('retries the exact serializable request, including its frozen settings and original id', async () => {
  vi.mocked(imports.submit!).mockRejectedValueOnce(new Error('连接中断'))
  await render()
  await choose()
  const first = structuredClone(submissions()[0]!)
  expect(dialog().text()).toContain('查询结果')
  useImportSessionStore().ingestion.parser.language = 'en'
  await button('按原请求重试').trigger('click')
  await settle()
  expect(submissions()).toHaveLength(2)
  expect(structuredClone(submissions()[1]!)).toEqual(first)
  expect(imports.preflight).toHaveBeenCalledTimes(1)
  expect(imports.review).toHaveBeenCalledTimes(1)
  expectAvailable()
})

it('allows returning to import without replaying an unresolved request', async () => {
  vi.mocked(imports.submit!).mockRejectedValueOnce(new Error('连接中断'))
  await render()
  await choose()
  const id = submissions()[0]![6]
  await button('返回导入').trigger('click')
  await settle()
  expectAvailable()
  expect(imports.submit).toHaveBeenCalledTimes(1)
  expect(window.shiliao!.tasks.cancel).not.toHaveBeenCalled()
  expect(useImportSessionStore().pending.map(row => row.id)).toEqual([id])
  wrapper!.unmount()
  const query = deferred<ImportSubmission | null>()
  vi.mocked(imports.submission!).mockReturnValueOnce(query.promise)
  await render()
  expectAvailable()
  query.resolve(null)
  await settle()
  expectAvailable()
  expect(wrapper!.text()).toContain('查询导入结果')
  expect(imports.submission).toHaveBeenLastCalledWith('g', id)
  expect(imports.submit).toHaveBeenCalledTimes(1)
})

it('does not reopen a closed problem dialog when a manual query finishes late', async () => {
  vi.mocked(imports.submit!).mockRejectedValueOnce(new Error('连接中断'))
  await render()
  await choose()
  const query = deferred<ImportSubmission | null>()
  vi.mocked(imports.submission!).mockReturnValueOnce(query.promise)
  await button('查询结果').trigger('click')
  await button('返回导入').trigger('click')
  query.resolve(null)
  await settle()
  expectAvailable()
  expect(wrapper!.text()).toContain('查询导入结果')
})

it('keeps omitted sources and newly rejected rows accessible without a popup on return', async () => {
  units = [unit, blocked, duplicate]
  vi.mocked(imports.submit!).mockRejectedValueOnce(new Error('连接中断'))
  await render()
  await choose()
  const id = submissions()[0]![6]
  await button('返回导入').trigger('click')
  await settle()
  wrapper!.unmount()
  vi.mocked(imports.submission!).mockResolvedValueOnce({
    ...accepted(id, []), total: 1, rejected_count: 1, rejected: [{ id: unit.id, reason: '原件已改变' }],
  })
  await render()
  await settle()
  expectAvailable()
  await button(unit.title + ' · 查看未导入项').trigger('click')
  await settle()
  expect(dialog().text()).toContain('原件已改变')
  expect(dialog().text()).toContain(blocked.title)
  expect(dialog().text()).toContain(duplicate.title)
  expect(dialog().text()).not.toContain('按原请求重试')
  await button('返回导入').trigger('click')
  await settle()
  expect(useImportSessionStore().pending).toHaveLength(0)
  expect(imports.submit).toHaveBeenCalledTimes(1)
  expectAvailable()
})

it('retains the original request if the response belongs to a different submission', async () => {
  vi.mocked(imports.submit!).mockResolvedValueOnce(accepted('different', sourceRows()))
  await render()
  await choose()
  expect(dialog().text()).toContain('回执与本次请求不匹配')
  expect(useImportSessionStore().pending.map(row => row.id)).toEqual([submissions()[0]![6]])
  expect(imports.submit).toHaveBeenCalledTimes(1)
})

it('uses the original receipt when returning during an in-flight submission and ignores a late duplicate', async () => {
  const response = deferred<ImportSubmission>()
  vi.mocked(imports.submit!).mockReturnValueOnce(response.promise)
  await render()
  await choose()
  const id = submissions()[0]![6]
  const receipt = accepted(id, sourceRows())
  wrapper!.unmount()
  vi.mocked(imports.submission!).mockResolvedValueOnce(receipt)
  await render()
  await settle()
  expect(imports.submission).toHaveBeenCalledWith('g',id)
  response.resolve(receipt)
  await settle()
  expect(imports.preflight).toHaveBeenCalledTimes(1)
  expect(imports.submit).toHaveBeenCalledTimes(1)
  expect(useImportSessionStore().pending).toHaveLength(0)
  expectAvailable()
})

it('never carries an unknown receipt into another library', async () => {
  const response = deferred<ImportSubmission>()
  vi.mocked(imports.submit!).mockReturnValueOnce(response.promise)
  await render()
  await choose()
  const id = submissions()[0]![6]
  setLibrary('next')
  await settle()
  response.resolve(accepted(id, sourceRows()))
  await settle()
  expect(useImportSessionStore().pending).toHaveLength(0)
  expect(imports.submission).not.toHaveBeenCalled()
  expect(wrapper!.text()).not.toContain('已加入')
  expectAvailable()
})
