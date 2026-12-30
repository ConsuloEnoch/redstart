import { afterEach, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { DOMWrapper, flushPromises, mount } from '@vue/test-utils'
import type { ElectronApi, TaskSnapshot } from '../../electron/contracts'
import { useLibraryStore } from '../stores/library'
import TaskHistoryView from './TaskHistoryView.vue'
vi.mock('../nativeViews',()=>({suppressNativeViews:vi.fn()}))

afterEach(() => { delete window.shiliao; vi.restoreAllMocks() })

it('rejects stale archive previews, keeps confirmation explicit, and ignores late replies from other libraries', async () => {
  setActivePinia(createPinia())
  const lib = useLibraryStore()
  const initial = { ...lib.value, generation: 'A', mode: 'ready' as const, path: 'X:/test-a' }
  lib.accept(initial)
  const done = { id: 8, status: 'done', can_archive: true, title: '合成标题' }
  const jobs = [done, { ...done, id: 9, status: 'partial' }, { ...done, id: 10, resumable: true }]
  const history = vi.fn(async (generation: string) => ({ generation, total: generation==='A' ? 3 : 0, rows: generation==='A' ? jobs : [] }))
  const preview = { job_id: 8, restore: false, generation: 'A', changed: 0, token: 'token' }
  let release!: (value: typeof preview) => void
  const archiveJob = vi.fn().mockResolvedValueOnce({ ...preview, job_id: 7 })
    .mockResolvedValueOnce(preview)
    .mockImplementationOnce(() => new Promise(resolve => { release = resolve }))
  window.shiliao = { imports: { history, archiveJob } } as unknown as ElectronApi
  const wrapper = mount(TaskHistoryView, { props: { connected: true, task: {
    task_id: null, state: 'idle', total: 0, completed: 0, sequence: 1, message: '',
  } } })
  const prompt = () => new DOMWrapper(document.body).get('[role="alertdialog"]')
  const button = (name: string) => prompt().findAll('button').find(el => el.text()===name)!
  try {
    await flushPromises()
    const archive = wrapper.findAll('button').filter(el => el.text()==='归档')
    expect(archive).toHaveLength(1)
    await archive[0]!.trigger('click')
    await flushPromises()
    expect(button('确认归档').attributes('disabled')).toBeDefined()
    await button('取消').trigger('click')
    await flushPromises()
    await archive[0]!.trigger('click')
    await flushPromises()
    expect(archiveJob).toHaveBeenCalledTimes(2)
    await button('确认归档').trigger('click')
    expect(archiveJob).toHaveBeenLastCalledWith('A', 8, false, 'token')
    lib.accept({ ...initial, generation:'B', path:'X:/test-b' })
    await flushPromises()
    release({ ...preview, changed: 1 })
    await flushPromises()
    expect(wrapper.text()).not.toContain('合成标题')
    expect(wrapper.text()).not.toContain('任务已归档')
    expect(history).toHaveBeenCalledTimes(2)
  } finally {
    wrapper.unmount()
  }
})

it('confirms the accepted job snapshot without authorizing or replacing its frozen business parameters', async () => {
  setActivePinia(createPinia())
  useLibraryStore().value = { mode:'ready',generation:'library',path:'X:/synthetic',name:'合成库',schema_version:11,target_schema:11,pending_migrations:[],counts:{},warnings:[] }
  const idle:TaskSnapshot = { task_id:null,state:'idle',sequence:0,total:0,completed:0,message:'' }
  const resume = vi.fn(async () => ({ ...idle,task_id:'resumed',kind:'ingest',state:'running' as const }))
  window.shiliao = { imports:{ history:vi.fn(async () => ({ generation:'library',total:1,rows:[{ id:23,kind:'ingest',status:'partial',resumable:true,destinations:[{ role:'parser',model:'old-model',base_url:'https://example.invalid/api' }] }] })),resume } } as unknown as ElectronApi
  const confirm = vi.spyOn(window,'confirm')
  const wrapper = mount(TaskHistoryView,{ props:{ task:idle,connected:true } })
  await flushPromises()
  await wrapper.findAll('button').find(button => button.text()==='继续此任务')!.trigger('click')
  await flushPromises()
  expect(resume).not.toHaveBeenCalled()
  const dialog = new DOMWrapper(document.body).get('[role="dialog"]')
  expect(dialog.text()).toContain('原任务快照')
  await dialog.findAll('button').find(item => item.text() === '确认继续')!.trigger('click')
  await flushPromises()
  expect(confirm).not.toHaveBeenCalled()
  expect(resume).toHaveBeenCalledWith('library','profile',{ resume_job_id:23,remote_confirmed:true })
  expect(wrapper.emitted('snapshot')?.[0]?.[0]).toMatchObject({ task_id:'resumed' })
  wrapper.unmount()
})

it('uses the scoped retry API when present so history follows lineage and original-range checks',async()=>{
  setActivePinia(createPinia());useLibraryStore().value={mode:'ready',generation:'library',path:'X:/synthetic',name:'合成库',schema_version:11,target_schema:11,pending_migrations:[],counts:{},warnings:[]}
  const idle:TaskSnapshot={task_id:null,state:'idle',sequence:0,total:0,completed:0,message:''}
  const retry=vi.fn(async()=>({...idle,task_id:'retry',state:'pending' as const})),resume=vi.fn()
  window.shiliao={imports:{history:vi.fn(async()=>({generation:'library',total:1,rows:[{id:23,kind:'ingest',status:'partial',resumable:true}]})),retry,resume}} as unknown as ElectronApi
  const wrapper=mount(TaskHistoryView,{props:{task:idle,connected:true}});await flushPromises()
  await wrapper.findAll('button').find(button=>button.text()==='继续此任务')!.trigger('click');await flushPromises()
  expect(retry).not.toHaveBeenCalled()
  const dialog = new DOMWrapper(document.body).get('[role="dialog"]')
  await dialog.findAll('button').find(item => item.text() === '确认继续')!.trigger('click')
  await flushPromises()
  expect(retry).toHaveBeenCalledWith('library',23,{mode:'snapshot',remote_confirmed:true})
  expect(resume).not.toHaveBeenCalled();wrapper.unmount()
})

it('does not restore stale matches or open a document across a library change', async () => {
  setActivePinia(createPinia())
  const lib = useLibraryStore()
  const initial = { ...lib.value, mode: 'ready' as const, generation: 'a', path: 'X:/test-a' }
  lib.accept(initial)
  const job = { id: 5, title: '旧库标题', document_id: 1, status: 'done', kind: 'ingest' }
  let release!: (data: unknown) => void
  const history = vi.fn().mockResolvedValueOnce({ generation: 'a', total: 1, rows: [job] })
    .mockImplementationOnce(() => new Promise(resolve => { release = resolve }))
    .mockResolvedValue({ generation: 'b', total: 0, rows: [] })
  const records = vi.fn(async () => ({ generation: 'a', rows: [] }))
  window.shiliao = { imports: { history }, catalogue: { records } } as unknown as ElectronApi
  const wrapper = mount(TaskHistoryView, { props: { connected: true, task: {
    task_id: null, state: 'idle', total: 0, completed: 0, sequence: 1, message: '',
  } } })
  try {
    await flushPromises()
    await wrapper.findAll('button').find(el => el.text() === '打开文献')!.trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('不可用')
    await wrapper.get('input[type="search"]').setValue('旧库')
    await wrapper.get('form').trigger('submit')
    lib.accept({ ...initial, generation: 'b', path: 'X:/test-b' })
    await flushPromises()
    release({ generation: 'a', total: 1, rows: [job] })
    await flushPromises()
    expect(wrapper.text()).toContain('暂无任务记录')
    expect(wrapper.text()).not.toContain('旧库')
    expect(records).toHaveBeenCalledExactlyOnceWith('a', [1])
  } finally {
    wrapper.unmount()
  }
})
