import { defineComponent, h } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { DOMWrapper, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { DocumentTaskPage, ElectronApi, PendingImportJob, TaskSnapshot } from '../../electron/contracts'
import { TooltipProvider } from './ui/tooltip'
import DocumentTaskList from './DocumentTaskList.vue'

const task: TaskSnapshot = {
  task_id: 'document-one', logical_task_id: 'logical-one', job_id: 7,
  library_generation: 'g', session_id: 'session', kind: 'ingest', state: 'running',
  title: '合成文献的完整长题名', sequence: 1, total: 20, completed: 0,
  phase: 'parser_poll', pausable: true, file_count: 2,
  message: '解析分片已完成 0/1；云端正在 OCR / 文档解析。（原件第 1–20 页）',
  error: '不应在紧凑卡展示的诊断文本',
  files: [{ id: 'original-one', name: '原件一.pdf', title: '原件一', bytes: 10, bytes_done: 10, total: 20, completed: 0, state: 'running', phase: 'parser_poll' }],
}
const issue: PendingImportJob = {
  job_id: 7, lineage_id: 7, kind: 'ingest', title: task.title!, status: 'partial',
  created_at: '2026-10-23', interrupted: true, retryable: true, file_count: 2,
  summary: '合成文献原任务范围', service_summary: ['合成解析服务'],
  unknown_pages: 2, unknown_requests: 1, missing_pages: 2,
  content_error_pages: 0, transport_error_pages: 0, last_error: '', issues: [],
}
let wrapper: ReturnType<typeof mount> | undefined, rows: TaskSnapshot[], pending: PendingImportJob[]
const list = () => wrapper!.findComponent(DocumentTaskList)
function render() {
  wrapper = mount(defineComponent({ setup: () => () => h(TooltipProvider, {}, { default: () => h(DocumentTaskList, { generation: 'g' }) }) }), { attachTo: document.body })
  return wrapper
}
const button = (label: string) => wrapper!.get(`[aria-label="${label}"]`)
beforeEach(() => {
  setActivePinia(createPinia())
  rows = [structuredClone(task)]
  pending = [structuredClone(issue)]
  const change = async (id: string, state: TaskSnapshot['state']) => {
    const row = rows.find(row => row.task_id === id)!
    Object.assign(row, { state, sequence: row.sequence + 1 })
    if (state === 'cancelled') rows = rows.filter(row => row.task_id !== id)
    return structuredClone(row)
  }
  window.shiliao = {
    tasks: {
      documents: vi.fn(async (generation, offset = 0) => ({ generation, offset, total: rows.length, rows: structuredClone(rows.slice(offset, offset + 50)), counts: { all: rows.length, pending: 0, running: 0, paused: 0, attention: 0 }, session_id: 'session', sequence: 1 })),
      pause: vi.fn(async id => change(id, 'paused')),
      resume: vi.fn(async id => change(id, 'running')),
      cancel: vi.fn(async id => change(id!, 'cancelled')),
      snapshot: vi.fn(), onChanged: vi.fn(() => () => {}),
    },
    imports: {
      pending: vi.fn(async (generation, offset = 0) => ({ generation, offset, total: pending.length, rows: structuredClone(pending) })),
      retry: vi.fn(async () => ({ ...task, task_id: 'recovered-document', job_id: 8, state: 'pending' })),
      dismiss: vi.fn(async (_generation, id) => { rows = rows.filter(row => row.job_id !== id); pending = []; return { dismissed: true, job_id: id } }),
    },
    nativeViews: { reportBounds: vi.fn(async () => ({ accepted: 0 })) },
  } as unknown as ElectronApi
})
afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
  delete window.shiliao
  vi.useRealTimers()
  vi.restoreAllMocks()
  document.body.innerHTML = ''
})

it('shows the first task during continuous progress and coalesces later events', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] })
  const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
  rows = []
  render()
  await flushPromises()
  const api = window.shiliao!.tasks
  const changed = vi.mocked(api.onChanged).mock.calls[0]![0]
  expect(api.documents).toHaveBeenCalledTimes(1)
  for (let sequence = 1; sequence <= 4; sequence++) {
    rows = [{ ...task, phase: 'ocr', completed: sequence, sequence }]
    changed(rows[0]!)
    await vi.advanceTimersByTimeAsync(25)
  }
  expect(api.documents).toHaveBeenCalledTimes(2)
  expect(list().get('article').text()).toContain('4/20 页')
  for (let sequence = 5; sequence <= 12; sequence++) {
    rows = [{ ...task, phase: 'ocr', completed: sequence, sequence }]
    changed(rows[0]!)
    await vi.advanceTimersByTimeAsync(25)
  }
  expect(list().get('article').text()).toContain('12/20 页')
  expect(api.documents).toHaveBeenCalledTimes(2)
  hidden.mockReturnValue(true)
  document.dispatchEvent(new Event('visibilitychange'))
  changed({ ...task, sequence: 13 })
  await vi.advanceTimersByTimeAsync(3100)
  expect(api.documents).toHaveBeenCalledTimes(2)
  hidden.mockReturnValue(false)
  document.dispatchEvent(new Event('visibilitychange'))
  await flushPromises()
  expect(api.documents).toHaveBeenCalledTimes(3)
})

it('keeps the empty state during refresh while preserving errors and new tasks', async () => {
  rows=[];pending=[]
  let finish!: (value: DocumentTaskPage) => void
  vi.mocked(window.shiliao!.tasks.documents!).mockImplementationOnce(() =>
    new Promise<DocumentTaskPage>(resolve => { finish = resolve }),
  )
  render();await flushPromises()
  expect(list().text()).toContain('暂无待处理文献')
  expect(list().find('[aria-label="文献任务状态筛选"]').exists()).toBe(false)
  expect(list().text()).not.toContain('正在读取文献任务')
  expect(button('刷新文献任务').attributes()).toHaveProperty('disabled')
  finish({generation:'g',offset:0,total:0,rows:[],counts:{all:0,pending:0,running:0,paused:0,attention:0},session_id:'session',sequence:1})
  await flushPromises()
  expect(button('刷新文献任务').attributes()).not.toHaveProperty('disabled')
  vi.mocked(window.shiliao!.tasks.documents!).mockRejectedValueOnce(new Error('合成读取失败'))
  await button('刷新文献任务').trigger('click');await flushPromises()
  expect(list().get('[role="alert"]').text()).toContain('合成读取失败')
  expect(list().text()).toContain('暂无待处理文献')
  rows=[structuredClone(task)]
  await button('刷新文献任务').trigger('click');await flushPromises()
  expect(list().findAll('article')).toHaveLength(1)
  expect(list().text()).not.toContain('正在读取文献任务')
})

it('shows the task kind and short phase while remote OCR progress is indeterminate', async () => {
  render()
  await flushPromises()
  const card = wrapper!.get('article')
  expect(card.text()).toContain('入库' + task.title + '等待 OCR 解析')
  expect(card.text()).toContain('暂停')
  expect(card.text()).toContain('取消')
  expect(card.findAll('button')).toHaveLength(2)
  expect(card.get('strong').attributes('aria-label')).toBe(task.title)
  expect(card.get('strong').classes()).toContain('truncate')
  const progress = card.get('[role="progressbar"]')
  expect(progress.attributes('aria-valuenow')).toBeUndefined()
  expect(progress.attributes('aria-valuetext')).toBe('等待 OCR 解析，进度未确定')
  expect(progress.find('svg').exists()).toBe(true)
  expect(wrapper!.find('[aria-label="搜索文献任务"]').exists()).toBe(false)
  expect(wrapper!.find('[aria-label="任务状态"]').exists()).toBe(false)
  expect(wrapper!.text()).not.toContain('原件与阶段明细')
  expect(wrapper!.text()).not.toContain(task.message)
  expect(wrapper!.text()).not.toContain(task.error)
  expect(wrapper!.text()).not.toContain('暂停在安全边界生效')
  expect(window.shiliao!.tasks.documents).toHaveBeenCalledWith('g', 0, '', 'all')
  expect(window.shiliao!.tasks.snapshot).not.toHaveBeenCalled()
})

it('debounces the task title query, resets pagination and clears search on close', async () => {
  vi.useFakeTimers()
  render()
  await flushPromises()
  const api = window.shiliao!.tasks.documents!
  const toggle = () => wrapper!.findAll('button').find(b => /搜索任务|收起搜索/.test(b.text()))!
  await toggle().trigger('click')
  const field = wrapper!.get('input[aria-label="搜索文献任务"]')
  await field.setValue('民')
  await field.setValue('民国文献')
  await vi.advanceTimersByTimeAsync(230)
  expect(api).toHaveBeenLastCalledWith('g', 0, '民国文献', 'all')
  expect(api).toHaveBeenCalledTimes(2)
  await toggle().trigger('click')
  await vi.advanceTimersByTimeAsync(230)
  expect(api).toHaveBeenLastCalledWith('g', 0, '', 'all')
  expect(wrapper!.find('input[aria-label="搜索文献任务"]').exists()).toBe(false)
})

it('pauses, resumes and cancels only the selected document without loading original details', async () => {
  rows.push({ ...task, task_id: 'document-two', logical_task_id: 'logical-two', job_id: 9, title: '另一篇文献' })
  render()
  await flushPromises()
  await button('暂停文献 ' + task.title).trigger('click')
  await flushPromises()
  expect(window.shiliao!.tasks.pause).toHaveBeenCalledWith('document-one')
  expect(wrapper!.get('[data-task-id="document-one"] [aria-label="文献任务阶段"]').text()).toBe('已暂停')
  expect(wrapper!.get('[data-task-id="document-one"]').find('[role="progressbar"]').exists()).toBe(false)
  await button('继续文献 ' + task.title).trigger('click')
  await flushPromises()
  expect(window.shiliao!.tasks.resume).toHaveBeenCalledWith('document-one')
  await button('取消文献 ' + task.title).trigger('click')
  await flushPromises()
  expect(window.shiliao!.tasks.cancel).toHaveBeenCalledWith('document-one')
  expect(wrapper!.find('[data-task-id="document-one"]').exists()).toBe(false)
  expect(wrapper!.find('[data-task-id="document-two"]').exists()).toBe(true)
  expect(list().emitted('snapshot')).toHaveLength(3)
  expect(window.shiliao!.tasks.snapshot).not.toHaveBeenCalled()
})

it('shows a reliable embedding count and percentage', async () => {
  rows = [{ ...task, phase: 'embedding', total: 20, completed: 7, message: '7 / 20 块', files: undefined }]
  render()
  await flushPromises()
  const card = wrapper!.get('article')
  expect(card.get('[role="progressbar"]').attributes('aria-valuenow')).toBe('35')
  expect(card.get('[aria-label="文献任务阶段"]').text()).toBe('向量化')
  expect(card.text()).toContain('7/20 块 · 35%')
})

it('keeps a large partial job below 100% and omits progress for queued work', async () => {
  rows = [
    { ...task, state: 'partial', phase: 'partial', total: 1000, completed: 999, missing_pages: 1 },
    { ...task, logical_task_id: 'other', task_id: 'other', state: 'pending', phase: 'queued' },
  ]
  render(); await flushPromises()
  const [partial, queued] = wrapper!.findAll('article')
  expect(partial!.text()).toContain('999/1000 页 · 99%')
  expect(partial!.text()).toContain('1 页未完成')
  expect(queued!.find('[role="progressbar"]').exists()).toBe(false)
})

it('offers a single diagnostic entry for incomplete documents, then asks before retrying', async () => {
  rows = [{ ...task, state: 'partial', phase: 'embedding', total: 20, completed: 20 }]
  render()
  await flushPromises()
  expect(wrapper!.find('article [role="progressbar"]').exists()).toBe(false)
  expect(wrapper!.get('article').text()).not.toContain('100%')
  expect(wrapper!.get('article').text()).toContain('部分完成')
  expect(wrapper!.get('article').text()).toContain(task.error!)
  expect(window.shiliao!.imports.pending).not.toHaveBeenCalled()
  pending[0]!.issues=[{stage:'upload',pages:2,message:'合成上传诊断'}]
  pending[0]!.last_error='合成限流错误'
  await wrapper!.findAll('article button').find(node => node.text() === '查看诊断')!.trigger('click')
  await flushPromises()
  const body = new DOMWrapper(document.body)
  expect(body.get('[role="dialog"]').text()).toContain('重新处理文献任务')
  for (const text of ['合成上传诊断','合成限流错误','合成解析服务','前往模型设置']) expect(body.get('[role="dialog"]').text()).toContain(text)
  expect(body.get('[aria-label="重新提交状态不明的分片"]').attributes('data-state')).toBe('unchecked')
  expect(window.shiliao!.imports.retry).not.toHaveBeenCalled()
  await body.findAll('button').find(node => node.text() === '确认重新处理')!.trigger('click')
  await flushPromises()
  expect(window.shiliao!.imports.retry).toHaveBeenCalledWith('g', 7, { mode: 'snapshot', remote_confirmed: true })
  expect(list().emitted('snapshot')?.at(-1)?.[0]).toMatchObject({ task_id: 'recovered-document', job_id: 8 })
})

it('keeps diagnostics accessible when retry is blocked and explains the reason', async () => {
  rows = [{ ...task, state: 'failed', retryable: false, retry_blocked_reason: '缺少原件范围', missing_pages: 3 }]
  pending[0]!.retryable = false
  pending[0]!.retry_blocked_reason = '缺少原件范围'
  render(); await flushPromises()
  expect(wrapper!.find('[aria-label^="继续文献"]').exists()).toBe(false)
  expect(wrapper!.get('article').text()).toContain('缺少原件范围')
  expect(wrapper!.get('article').text()).toContain('3 页未完成')
  await wrapper!.findAll('article button').find(node => node.text() === '查看诊断')!.trigger('click')
  await flushPromises()
  const dialog = new DOMWrapper(document.body).get('[role="dialog"]')
  expect(dialog.text()).toContain('缺少原件范围')
  expect(dialog.text()).not.toContain('确认重新处理')
  expect(window.shiliao!.imports.retry).not.toHaveBeenCalled()
})

it('summarizes uncertain submissions without drawing false progress or automatically resubmitting', async () => {
  rows = [{ ...task, state: 'partial', total: 0, missing_pages: 7,
    error: '阶段：上传原件分片。TLS 连接意外中断（SSLError）。提交状态不确定，请先查询。' }]
  render(); await flushPromises()
  expect(wrapper!.get('article').text()).toContain('7 页未完成 · 连接中断，提交结果待确认')
  expect(wrapper!.get('article').text()).not.toContain('SSLError')
  expect(wrapper!.find('article [role="progressbar"]').exists()).toBe(false)
  expect(window.shiliao!.imports.retry).not.toHaveBeenCalled()
})

it('dismisses only the reminder for a failed document and leaves navigation to the page header', async () => {
  rows = [{ ...task, state: 'failed' }]
  render()
  await flushPromises()
  await wrapper!.findAll('article button').find(node => node.text() === '移除提醒')!.trigger('click')
  await flushPromises()
  expect(window.shiliao!.imports.dismiss).toHaveBeenCalledWith('g', 7)
  expect(window.shiliao!.tasks.cancel).not.toHaveBeenCalled()
  expect(window.shiliao!.imports.retry).not.toHaveBeenCalled()
  expect(wrapper!.find('article').exists()).toBe(false)
  expect(wrapper!.text()).not.toContain('查看任务历史')
})

it('retains all document pages without a search filter', async () => {
  rows = Array.from({ length: 70 }, (_, index) => ({ ...task, task_id: `task-${index}`, logical_task_id: `logical-${index}`, job_id: index + 1, title: `文献${index}` }))
  render()
  await flushPromises()
  expect(wrapper!.findAll('article')).toHaveLength(50)
  await wrapper!.findAll('button').find(node => node.text() === '下一页任务')!.trigger('click')
  await flushPromises()
  expect(window.shiliao!.tasks.documents).toHaveBeenLastCalledWith('g', 50, '', 'all')
  expect(wrapper!.findAll('article')).toHaveLength(20)
  expect(wrapper!.get('article').attributes('aria-label')).toBe('文献任务 文献50')
})

it('uses status counts and reloads the first page of the selected status', async () => {
  vi.mocked(window.shiliao!.tasks.documents!).mockImplementation(async (generation,offset=0,_query='',status='all') => ({
    generation,offset,total:status==='paused'?1:51,
    rows:[{...task,state:status==='paused'?'paused':'pending'}],
    counts:{all:51,running:0,pending:50,paused:1,attention:0},session_id:'session',sequence:1,
  }))
  render(); await flushPromises()
  await wrapper!.findAll('button').find(node=>node.text()==='下一页任务')!.trigger('click'); await flushPromises()
  const paused=wrapper!.findAll('button').find(node=>/已暂停\s*1/.test(node.text()))!
  await paused.trigger('click'); await flushPromises()
  expect(paused.attributes('aria-pressed')).toBe('true')
  expect(window.shiliao!.tasks.documents).toHaveBeenLastCalledWith('g',0,'','paused')
  expect(wrapper!.get('article [aria-label="文献任务阶段"]').text()).toBe('已暂停')
})

it('keeps batch pages separate from the row filter and never repeats an unconfirmed operation', async () => {
  const api = window.shiliao!.tasks
  api.batches = vi.fn(async (generation: string, offset = 0) => ({
    generation, offset, total: 11, rows: Array.from({length: offset ? 1 : 10}, (_, index) => ({
      submission_id: (offset + index).toString().padStart(32, '0'), number: 11 - offset - index,
      kind: 'ingest' as const, title: '档案汇编', models: ['合成模型'],
      done: 1, total: 4, cancelled: 0, running: 0, pending: 0, interrupted: 1, stopping: 0,
      targets: { pause: [], resume: [], recover: [1, 2, 3], retry_failed: [1, 2], cancel: [3] },
    })),
  }))
  api.batch = vi.fn().mockRejectedValueOnce(new Error('未收到批次回执'))
  render()
  await flushPromises()
  const body = new DOMWrapper(document.body)
  async function click(label: string) {
    await body.findAll('button').find(node => node.text() === label)!.trigger('click')
    await flushPromises()
  }
  await click('管理批次')
  await click('下一页')
  expect(api.batches).toHaveBeenLastCalledWith('g', 10)
  await click('批量恢复')
  expect(body.get('[role="alertdialog"]').text()).toContain('核对 3 篇')
  await click('返回')
  expect(api.batch).not.toHaveBeenCalled()
  await click('仅重试失败项')
  await click('确认仅重试失败项')
  expect(api.batch).toHaveBeenCalledWith('g', '10'.padStart(32, '0'), 'retry_failed', [1, 2], true)
  expect(body.get('[role="dialog"] [role="alert"]').text()).toContain('未收到批次回执')
  await click('刷新批次')
  expect(api.batch).toHaveBeenCalledTimes(1)
  expect(body.find('[role="dialog"] [role="alert"]').exists()).toBe(false)
  expect(api.documents).toHaveBeenCalledTimes(1)
})
