import { createPinia, setActivePinia } from 'pinia'
import { mount, flushPromises } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import TaskProgressList from './TaskProgressList.vue'
import { useDocumentManagementStore } from '../stores/documentManagement'
import type { TaskSnapshot, TaskFile, ElectronApi } from '../../electron/contracts'

const task = (id: string, state: TaskSnapshot['state'] = 'running', extra: Partial<TaskSnapshot> = {}): TaskSnapshot => ({ task_id: id, session_id: 'test', library_generation: 'g', state, sequence: 1, title: id, kind: 'ingest', completed: 1, total: 4, message: '进程', logs: ['不得展示的日志'], ...extra })
const file = (id: string, state = 'running'): TaskFile => ({ id, name: `${id}.md`, title: id, bytes: 10, bytes_done: 10, completed: 1, total: 4, state, phase: 'ocr' })
const wrappers: ReturnType<typeof mount>[] = []
function render(props: { task?: TaskSnapshot; generation?: string } = { generation: 'g' }) {
  const wrapper = mount(TaskProgressList, { props }); wrappers.push(wrapper); return wrapper
}
function host(records: TaskSnapshot[], session = 'test') {
  let changed: (snapshot: TaskSnapshot) => void = () => {}
  const api = {
    list: vi.fn(async () => ({ session_id: session, sequence: 2, rows: records })),
    snapshot: vi.fn(async (id: string, _offset?: number): Promise<TaskSnapshot> => records.find(row => row.task_id === id)!),
    cancel: vi.fn(async (id: string, _file?: string): Promise<TaskSnapshot> => ({ ...records.find(row => row.task_id === id)!, state: 'cancelled', sequence: 4 })),
    pause: vi.fn(async (id: string, _file?: string): Promise<TaskSnapshot> => ({ ...records.find(row => row.task_id === id)!, state: 'paused', sequence: 4 })),
    resume: vi.fn(async (id: string, _file?: string): Promise<TaskSnapshot> => ({ ...records.find(row => row.task_id === id)!, state: 'running', sequence: 5 })),
    onChanged: (callback: (snapshot: TaskSnapshot) => void) => { changed = callback; return () => { changed = () => {} } },
  }
  const history = vi.fn()
  window.shiliao = { tasks: api, imports: { history } } as unknown as ElectronApi
  return { ...api, history, changed: (snapshot: TaskSnapshot) => changed(snapshot) }
}
function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(done => { resolve = done })
  return { promise, resolve }
}
beforeEach(() => setActivePinia(createPinia()))
afterEach(() => { for (const wrapper of wrappers.splice(0)) wrapper.unmount(); delete window.shiliao; vi.restoreAllMocks() })

it('shows embedding work and failures in chunks while OCR keeps page units', async () => {
  host([task('embedding', 'partial', { file_count: 1, files: [{ ...file('vector', 'partial'), unit: 'chunk', phase: 'embed', failed: 2 }] }),
    task('ocr', 'running', { file_count: 1, files: [file('page')] })])
  const wrapper = render(); await flushPromises()
  expect(wrapper.text()).toContain('1 / 4 块')
  expect(wrapper.text()).toContain('失败 2 块')
  expect(wrapper.text()).toContain('1 / 4 页')
})

it('does not label a partial import complete when only ready-source vectors finished',async()=>{
  host([task('partial-import','partial',{file_count:1,failed_pages:80,files:[{
    ...file('scan','partial'),unit:'chunk',phase:'finished',completed:10,total:10,
    message:'80 页正文未就绪，未发送向量服务；已成功向量保留。',
  }]})])
  const wrapper=render();await flushPromises()
  expect(wrapper.get('[aria-label="文件当前阶段"]').text()).toBe('部分完成')
  expect(wrapper.get('.task-progress-percent').text()).toBe('部分完成')
  expect(wrapper.get('.task-progress-track').attributes('aria-valuenow')).toBeUndefined()
  expect(wrapper.text()).toContain('10 / 10 块')
  expect(wrapper.text()).toContain('80 页正文未就绪')
})

it('keeps OCR missing pages and causes visible after vector progress reaches its own total',async()=>{
  host([task('vector-finished','done',{job_id:12,file_count:1,files:[{...file('scan','done'),unit:'chunk',phase:'finished',completed:10,total:10,ocr_total:98,ocr_completed:18,ocr_missing:80,ocr_failed:80,ocr_error:'提交结果未确认或上传连接失败'}]})])
  const wrapper=render();await flushPromises()
  expect(wrapper.find('.file-task-group').exists()).toBe(true)
  expect(wrapper.get('[aria-label="文件当前阶段"]').text()).toBe('部分完成')
  expect(wrapper.get('.task-progress-percent').text()).toBe('部分完成')
  expect(wrapper.get('.task-progress-track').attributes('aria-valuenow')).toBeUndefined()
  expect(wrapper.get('[aria-label="OCR未完成详情"]').text()).toContain('18 / 98 页')
  expect(wrapper.get('[aria-label="OCR未完成详情"]').text()).toContain('80 页尚未就绪')
  expect(wrapper.text()).toContain('10 / 10 块')
  expect(wrapper.text()).toContain('上传连接失败')
})

it('shows automatic task capacity and does not let an older event restore obsolete scheduling counts',async()=>{
  const current=task('concurrent','running',{pausable:true,concurrency_limit:3,running_count:2,pending_count:1})
  const api=host([current]),wrapper=render();await flushPromises()
  expect(wrapper.get('[aria-label="自动任务调度"]').text()).toBe('自动并发 3 · 运行 2 项 · 排队 1 项')
  api.changed({...current,sequence:4,state:'paused',running_count:1,pending_count:0});await flushPromises()
  expect(wrapper.get('[aria-label="自动任务调度"]').text()).toContain('运行 1 项 · 排队 0 项')
  api.changed({...current,sequence:2});await flushPromises()
  expect(wrapper.get('[aria-label="自动任务调度"]').text()).toContain('运行 1 项 · 排队 0 项')
  expect(wrapper.text()).toContain('其他任务可继续调度')
})

it('uses persisted problem rows for terminal jobs and keeps a live fallback when persistence refresh fails',async()=>{
  const failed=task('problem','partial',{job_id:7,error:'原任务失败'})
  host([failed])
  window.shiliao!.imports.pending=vi.fn(async()=>({generation:'g',offset:0,total:1,rows:[{job_id:7,lineage_id:7,kind:'ingest',title:'持久异常任务',status:'partial',created_at:'2026-10-17',interrupted:false,retryable:true,file_count:1,summary:'原任务原件与页范围',service_summary:[],unknown_pages:0,unknown_requests:0,missing_pages:1,content_error_pages:1,transport_error_pages:0,last_error:'正文未通过校验',issues:[{stage:'ocr',message:'正文未通过校验',pages:1}]}]}))
  const wrapper=render({generation:'g',task:failed});await flushPromises()
  expect(wrapper.find('.file-task-group').exists()).toBe(false)
  expect(wrapper.findAll('.task-recovery-row')).toHaveLength(1)
  expect(wrapper.text()).toContain('正文未通过校验')
  vi.mocked(window.shiliao!.imports.pending!).mockRejectedValueOnce(new Error('恢复列表暂时不可读取'))
  await wrapper.setProps({task:{...failed,sequence:10}});await flushPromises()
  expect(wrapper.find('.file-task-group').exists()).toBe(true)
  expect(wrapper.text()).toContain('原任务失败')
  expect(wrapper.text()).toContain('恢复列表暂时不可读取')
})

it('keeps parser stages visible beside long file titles and shows remote waiting as indeterminate',async()=>{
 const longTitle='长文献题名'.repeat(40)
 const current=task('parser','running',{phase:'parser_poll',file_count:1,files:[{...file('scan'),title:longTitle,completed:0,total:100,phase:'parser_poll',message:'解析分片 1/5 · 远端 OCR 处理中'}]})
 const api=host([current]),wrapper=render();await flushPromises()
 expect(wrapper.get('[aria-label="任务当前阶段"]').text()).toBe('等待 OCR 解析')
 expect(wrapper.get('[aria-label="文件当前阶段"]').text()).toBe('等待 OCR 解析')
 expect(wrapper.get('.task-progress-track').classes()).toContain('indeterminate')
 expect(wrapper.get('.task-progress-percent').text()).toBe('处理中')
 expect(wrapper.get('.task-progress-message').text()).toContain('解析分片 1/5')
 api.changed({...current,sequence:2,phase:'embedding',files:[{...file('scan'),phase:'embed',unit:'chunk',completed:3,total:10}]});await flushPromises()
 expect(wrapper.get('[aria-label="任务当前阶段"]').text()).toBe('向量化')
 expect(wrapper.get('[aria-label="文件当前阶段"]').text()).toBe('向量化')
 expect(wrapper.get('.task-progress-track').classes()).not.toContain('indeterminate')
 expect(wrapper.get('.task-progress-percent').text()).toBe('30%')
 expect(wrapper.text()).toContain('3 / 10 块')
 api.changed({...current,sequence:3,phase:'index',files:[{...file('scan'),phase:'index',unit:'chunk',completed:10,total:10}]});await flushPromises()
 expect(wrapper.get('[aria-label="任务当前阶段"]').text()).toBe('写入索引')
})

it('keeps multiple scoped strips, ignores older events and cancels only its row', async () => {
  const api = host([task('first'), task('second', 'pending')])
  const wrapper = render(); await flushPromises()
  expect(wrapper.findAll('.task-progress-item')).toHaveLength(2)
  expect(wrapper.text()).toContain('25%'); expect(wrapper.find('pre').exists()).toBe(false)
  expect(wrapper.text()).not.toContain('不得展示的日志')
  api.changed(task('first', 'running', { sequence: 3, completed: 2 })); api.changed(task('first', 'running', { sequence: 2, completed: 0 })); await flushPromises()
  expect(wrapper.text()).toContain('50%')
  await wrapper.get('button[aria-label="取消排队 second"]').trigger('click'); await flushPromises()
  expect(api.cancel).toHaveBeenCalledWith('second'); expect(wrapper.text()).toContain('已取消')
  await wrapper.get('button[aria-label="移除进程 second"]').trigger('click')
  expect(wrapper.findAll('.task-progress-item')).toHaveLength(1)
})

it('automatically removes successful jobs with history, preserves jobs without history and opens history', async () => {
  const succeeded = task('success', 'done', { job_id: 7, result: { failed: 0, failed_pages: 0 } })
  const api = host([succeeded, task('unrecorded', 'done')])
  let wrapper = render({ task: succeeded, generation: 'g' }); await flushPromises()
  expect(wrapper.findAll('.file-task-group')).toHaveLength(1)
  expect(wrapper.text()).toContain('unrecorded')
  expect(useDocumentManagementStore().isTaskDismissed(succeeded)).toBe(true)
  wrapper.unmount(); wrapper = render({ task: succeeded, generation: 'g' }); await flushPromises()
  api.changed({ ...succeeded, sequence: 8 }); await flushPromises()
  expect(wrapper.findAll('.file-task-group')).toHaveLength(1)
  await wrapper.get('.task-history-link').trigger('click')
  expect(useDocumentManagementStore().page).toBe('history')
  expect(api.cancel).not.toHaveBeenCalled(); expect(api.history).not.toHaveBeenCalled()
})

it('keeps finished files inside an active batch and leaves controls only on active files', async () => {
  host([task('batch', 'running', { pausable: true, file_count: 2, files: [file('finished', 'done'), file('active')] })])
  const wrapper = render(); await flushPromises()
  expect(wrapper.findAll('.task-progress-item')).toHaveLength(2)
  expect(wrapper.text()).toContain('finished.md'); expect(wrapper.text()).toContain('已完成')
  expect(wrapper.find('button[aria-label="取消 finished.md"]').exists()).toBe(false)
  expect(wrapper.get('button[aria-label="取消 active.md"]').find('svg').classes()).toContain('size-4')
  expect(wrapper.get('button[aria-label="暂停 active.md"]').attributes('data-slot')).toBe('tooltip-trigger')
})

it('finishes a source OCR stage while another source downloads, keeping transfer messages visible',async()=>{
  const current=task('download','running',{pausable:true,phase:'parser_download',file_count:2,files:[
    {...file('ready','done'),phase:'ocr_complete',completed:204,total:204,ocr_completed:204,ocr_total:204,ocr_missing:0},
    {...file('zip'),phase:'parser_download',completed:18,total:98,failed:80,message:'正在下载 ZIP 结果：1.2 MB / 4.8 MB。'},
  ]})
  const api=host([current]),wrapper=render();await flushPromises()
  expect(wrapper.text()).toContain('OCR 正文已就绪')
  expect(wrapper.text()).not.toContain('ocr_complete')
  expect(wrapper.text()).toContain('18 / 98 页')
  expect(wrapper.text()).toContain('1.2 MB / 4.8 MB')
  expect(wrapper.find('button[aria-label="暂停 ready.md"]').exists()).toBe(false)
  api.changed({...current,sequence:4,files:[current.files![0]!,{...current.files![1]!,message:'正在下载 ZIP 结果：2.6 MB / 4.8 MB。'}]});await flushPromises()
  expect(wrapper.text()).toContain('2.6 MB / 4.8 MB')
})

it('does not offer the retired local PDF split output in the ingestion task list', async () => {
  const localResult = { local_only: true, folder: 'X:/output', chunks: [{ path: 'X:/output/one.pdf', source_name: 'one.pdf', start_page: 1, end_page: 3, bytes: 1000000 }] }
  host([task('split', 'done', { kind: 'split', job_id: 1, result: localResult })])
  const wrapper = render(); await flushPromises()
  expect(wrapper.findAll('.file-task-group')).toHaveLength(0)
  expect(wrapper.text()).not.toContain('本地切块')
})

it('shows waiting files at zero even when their copied byte count is complete', async () => {
  host([task('waiting', 'running', { file_count: 3, files: [
    { ...file('pending', 'pending'), phase: 'copying' },
    { ...file('queued'), phase: 'queued' },
    { ...file('done', 'done'), phase: 'queued' },
  ] })])
  const wrapper = render(); await flushPromises()
  const tracks = wrapper.findAll('.task-progress-track[role="progressbar"]')
  expect(tracks.map(track => track.attributes('aria-valuenow'))).toEqual(['0', '0', '100'])
})

it('does not dismiss a done job from a list summary before discovering its cancelled file', async () => {
  const detailed = task('cancelled-file', 'done', { job_id: 7, file_count: 1, files: [file('cancelled', 'cancelled')] })
  host([detailed]); let wrapper = render(); await flushPromises()
  expect(wrapper.findAll('.file-task-group')).toHaveLength(1); wrapper.unmount()
  const api = host([{ ...detailed, files: [] }]); api.snapshot.mockResolvedValue(detailed)
  wrapper = render(); await flushPromises()
  expect(api.snapshot).toHaveBeenCalledWith('cancelled-file', 0)
  expect(wrapper.findAll('.file-task-group')).toHaveLength(1)
  expect(wrapper.text()).toContain('已取消')
  expect(useDocumentManagementStore().isTaskDismissed(detailed)).toBe(false)
})

it.each([false, true])('verifies every file page before hiding a done batch; second-page cancellation=%s', async cancelled => {
  const firstPage = Array.from({ length: 100 }, (_, index) => file(`file-${index}`, 'done'))
  const summary = task('paged', 'done', { job_id: 9, file_count: 101, files: [], file_offset: 0 })
  const api = host([summary])
  api.snapshot.mockImplementation(async (_id, offset = 0) => ({ ...summary, file_offset: offset,
    files: offset === 0 ? firstPage : [file('last', cancelled ? 'cancelled' : 'done')] }))
  const wrapper = render(); await flushPromises()
  expect(api.snapshot.mock.calls).toEqual([['paged', 0], ['paged', 100]])
  expect(wrapper.findAll('.file-task-group')).toHaveLength(cancelled ? 1 : 0)
  expect(useDocumentManagementStore().isTaskDismissed(summary)).toBe(!cancelled)
  if (cancelled) {
    expect(wrapper.text()).toContain('file-0.md'); expect(wrapper.text()).not.toContain('last.md')
  }
  api.changed({ ...summary }); await flushPromises()
  expect(api.snapshot).toHaveBeenCalledTimes(2)
})

it.each([false, true])('automatically exits a live 101-file success without navigation, summary-only=%s', async summaryOnly => {
  const firstPage = Array.from({ length: 100 }, (_, index) => file(`file-${index}`, 'done'))
  const active = task('live', 'running', { file_count: 101, files: [], file_offset: 0 })
  const api = host([active]); api.snapshot.mockResolvedValue({ ...active, files: firstPage.map(row => ({ ...row, state: 'running' })) })
  const wrapper = render(); await flushPromises(); api.snapshot.mockClear()
  const done = { ...active, state: 'done' as const, job_id: 11, sequence: 8 }
  api.snapshot.mockImplementation(async (_id, offset = 0) => ({ ...done, file_offset: offset,
    files: offset === 0 ? firstPage : [file('last', 'done')] }))
  api.changed({ ...done, files: summaryOnly ? [] : firstPage })
  api.changed({ ...done, files: summaryOnly ? [] : firstPage })
  await flushPromises()
  expect(wrapper.findAll('.file-task-group')).toHaveLength(0)
  expect(api.snapshot).toHaveBeenCalledTimes(summaryOnly ? 2 : 1)
  expect(useDocumentManagementStore().isTaskDismissed(done)).toBe(true)
})

it.each(['pending', 'running', 'paused'])('keeps a done batch when a loaded file is still %s', async state => {
  const incomplete = task('incomplete', 'done', { job_id: 10, file_count: 1, files: [file('unfinished', state)] })
  host([incomplete]); const wrapper = render(); await flushPromises()
  expect(wrapper.findAll('.file-task-group')).toHaveLength(1)
  expect(useDocumentManagementStore().isTaskDismissed(incomplete)).toBe(false)
})

it.each([
  { state: 'partial' as const }, { state: 'failed' as const }, { state: 'cancelled' as const },
  { state: 'done' as const, result: { embedding_error: '向量失败' } },
  { state: 'done' as const, failed_pages: 2 },
  { state: 'done' as const, result: { failed_pages: 2 } },
  { state: 'done' as const, result: { failed: 1 } },
  { state: 'done' as const, result: { failed_stages: 1 } },
  { state: 'done' as const, error: '未完成处理' },
])('preserves exceptional terminal jobs until dismissed and never resurrects them: %j', async extra => {
  const abnormal = task('exception', extra.state, { ...extra, job_id: 4 })
  const api = host([abnormal]); let wrapper = render({ task: abnormal, generation: 'g' }); await flushPromises()
  expect(wrapper.findAll('.file-task-group')).toHaveLength(1)
  await wrapper.get('button[aria-label="移除进程 exception"]').trigger('click')
  expect(wrapper.findAll('.file-task-group')).toHaveLength(0)
  wrapper.unmount(); wrapper = render({ task: abnormal, generation: 'g' }); await flushPromises()
  api.changed({ ...abnormal, sequence: 10 }); await flushPromises()
  expect(wrapper.findAll('.file-task-group')).toHaveLength(0)
  expect(api.cancel).not.toHaveBeenCalled(); expect(api.history).not.toHaveBeenCalled()
})

it('keys dismissal by library and host session so a reused task ID stays visible', async () => {
  const old = task('same', 'failed'); host([old]); const wrapper = render(); await flushPromises()
  await wrapper.get('button[aria-label="移除进程 same"]').trigger('click'); wrapper.unmount()
  const otherLibrary = { ...old, library_generation: 'other' }; host([otherLibrary])
  const second = render({ generation: 'other' }); await flushPromises()
  expect(second.findAll('.file-task-group')).toHaveLength(1); second.unmount()
  const otherSession = { ...old, session_id: 'new' }; host([otherSession], 'new')
  const third = render(); await flushPromises()
  expect(third.findAll('.file-task-group')).toHaveLength(1)
})

it('clears only terminal batches, preserves active work and performs no history or cancellation writes', async () => {
  const api = host([task('failed', 'failed', { file_count: 1, files: [file('bad', 'failed')] }), task('cancelled', 'cancelled'), task('active', 'pending')])
  const wrapper = render(); await flushPromises()
  expect(wrapper.find('button[aria-label="移除批次 failed"]').exists()).toBe(true)
  await wrapper.get('.task-clear-link').trigger('click')
  expect(wrapper.findAll('.file-task-group')).toHaveLength(1); expect(wrapper.text()).toContain('active')
  expect(wrapper.find('.task-clear-link').exists()).toBe(false)
  expect(api.cancel).not.toHaveBeenCalled(); expect(api.history).not.toHaveBeenCalled()
})

it('blocks duplicate batch requests and file controls while a batch request is in flight', async () => {
  const batch = task('batch', 'running', { pausable: true, file_count: 2, files: [file('first'), file('second')] })
  const api = host([batch]), pending = deferred<TaskSnapshot>()
  api.pause.mockImplementation(() => pending.promise)
  const wrapper = render(); await flushPromises()
  const button = wrapper.get('button[aria-label="暂停 批次 batch"]')
  await button.trigger('click'); await button.trigger('click')
  expect(api.pause).toHaveBeenCalledTimes(1)
  expect(wrapper.get('button[aria-label="取消 first.md"]').attributes()).toHaveProperty('disabled')
  await wrapper.get('button[aria-label="取消 first.md"]').trigger('click')
  expect(api.cancel).not.toHaveBeenCalled()
  pending.resolve({ ...batch, state: 'paused', sequence: 5 }); await flushPromises()
  expect(wrapper.get('button[aria-label="继续 批次 batch"]').attributes()).not.toHaveProperty('disabled')
})

it('blocks same-file and batch conflicts while allowing controls on another file', async () => {
  const batch = task('batch', 'running', { pausable: true, file_count: 2, files: [file('first'), file('second')] })
  const api = host([batch]), pending = deferred<TaskSnapshot>()
  api.pause.mockImplementation(() => pending.promise)
  const wrapper = render(); await flushPromises()
  await wrapper.get('button[aria-label="暂停 first.md"]').trigger('click')
  await wrapper.get('button[aria-label="暂停 first.md"]').trigger('click')
  expect(api.pause).toHaveBeenCalledTimes(1); expect(api.pause).toHaveBeenCalledWith('batch', 'first')
  expect(wrapper.get('button[aria-label="取消 first.md"]').attributes()).toHaveProperty('disabled')
  expect(wrapper.get('button[aria-label="取消批次 batch"]').attributes()).toHaveProperty('disabled')
  expect(wrapper.get('button[aria-label="暂停 second.md"]').attributes()).not.toHaveProperty('disabled')
  pending.resolve({ ...batch, sequence: 6, files: [file('first', 'paused'), file('second')] }); await flushPromises()
  expect(wrapper.get('button[aria-label="继续 first.md"]').attributes()).not.toHaveProperty('disabled')
})

it('disables transitional pause/stop controls and never offers cancel for stale-session work', async () => {
  const api = host([task('pausing', 'pausing', { pausable: true }), task('stopping', 'stopping', { pausable: true }), task('old', 'running', { session_id: 'old' })])
  const wrapper = render(); await flushPromises()
  expect(wrapper.get('button[aria-label="暂停 批次 pausing"]').attributes()).toHaveProperty('disabled')
  expect(wrapper.get('button[aria-label="取消批次 pausing"]').attributes()).not.toHaveProperty('disabled')
  expect(wrapper.get('button[aria-label="取消批次 stopping"]').attributes()).toHaveProperty('disabled')
  expect(wrapper.find('button[aria-label="取消批次 old"]').exists()).toBe(false)
  expect(wrapper.text()).toContain('中断，待检查'); expect(api.cancel).not.toHaveBeenCalled()
})

it('ignores an old file-page response after a library switch', async () => {
  const batch = task('old', 'running', { file_count: 101, files: [file('first')], file_offset: 0 })
  const api = host([batch]), pending = deferred<TaskSnapshot>()
  api.snapshot.mockImplementation(async (_id: string, offset?: number) => offset === 100 ? pending.promise : batch)
  const wrapper = render(); await flushPromises()
  await wrapper.findAll('button').find(button => button.text() === '下一页')!.trigger('click')
  const newer = task('new', 'running', { library_generation: 'other' })
  api.list.mockResolvedValue({ session_id: 'test', sequence: 10, rows: [newer] })
  await wrapper.setProps({ generation: 'other', task: newer }); await flushPromises()
  pending.resolve({ ...batch, sequence: 12, file_offset: 100, files: [file('old-page')] }); await flushPromises()
  expect(wrapper.text()).toContain('new'); expect(wrapper.text()).not.toContain('old-page')
  expect(wrapper.findAll('.file-task-group')).toHaveLength(1)
})

it('ignores snapshot responses from another session and responses after unmount', async () => {
  const batch = task('same', 'running', { file_count: 1, files: [] })
  const api = host([batch]), pending = deferred<TaskSnapshot>()
  api.snapshot.mockImplementation(() => pending.promise)
  const wrapper = render({ generation: 'g', task: batch }); await flushPromises()
  api.list.mockResolvedValue({ session_id: 'new', sequence: 8, rows: [] })
  await wrapper.setProps({ task: task('new', 'running', { session_id: 'new' }) })
  pending.resolve({ ...batch, state: 'done', job_id: 8, sequence: 7 }); await flushPromises()
  expect(useDocumentManagementStore().isTaskDismissed(batch)).toBe(false)
  wrapper.unmount()
  api.list.mockResolvedValue({ session_id: 'test', sequence: 8, rows: [batch] })
  const afterUnmount = deferred<TaskSnapshot>()
  api.snapshot.mockImplementation(() => afterUnmount.promise)
  const second = render({ generation: 'g', task: batch }); await flushPromises(); second.unmount()
  afterUnmount.resolve({ ...batch, state: 'done', job_id: 8, sequence: 9 }); await flushPromises()
  expect(useDocumentManagementStore().isTaskDismissed(batch)).toBe(false)
})
