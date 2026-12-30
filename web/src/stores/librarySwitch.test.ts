import { mkdtemp, rmdir } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import{createPinia,setActivePinia}from'pinia'
import{beforeEach,afterEach,it,expect,vi}from'vitest'
import{useLibraryStore}from'./library'
import{usePanelStore}from'./panels'
import type{ElectronApi,TaskSnapshot}from'../../electron/contracts'
import { LibraryApi } from '../../electron/library-api'
import type { SidecarClient } from '../../electron/sidecar'
vi.mock('electron', () => ({ dialog: {} }))
beforeEach(()=>{setActivePinia(createPinia());window.shiliao={libraries:{open:vi.fn()},catalogue:{query:vi.fn()}}as unknown as ElectronApi;useLibraryStore().value={mode:'ready',generation:'old',path:'D:/synthetic-old',name:'旧合成库',schema_version:9,target_schema:9,counts:{},warnings:[],pending_migrations:[]};useLibraryStore().recent=[{id:'other',name:'另一库',kind:'library',displayPath:'D:/synthetic-other'}]})
afterEach(()=>{delete window.shiliao;vi.restoreAllMocks()})
it('blocks an active task and preserves the current library when switching is rejected', async () => {
  const store = useLibraryStore()
  store.active = true
  await store.openRecent('other')
  expect(window.shiliao!.libraries.open).not.toHaveBeenCalled()
  expect(store.error).toContain('任务进行中')
  store.active = false
  const confirm = vi.spyOn(window, 'confirm')
  await store.openRecent('other')
  expect(store.pendingSwitch?.grant.id).toBe('other')
  expect(confirm).not.toHaveBeenCalled()
  store.dismissDialog()
  await store.confirmSwitch()
  expect(window.shiliao!.libraries.open).not.toHaveBeenCalled()
  expect(store.value.path).toBe('D:/synthetic-old')
})

it('rechecks tasks and the originating library before consuming the selected grant', async () => {
  const store = useLibraryStore()
  await store.openRecent('other')
  store.active = true
  await store.confirmSwitch()
  expect(store.error).toContain('任务进行中')
  expect(store.pendingSwitch).toBeTruthy()
  store.active = false
  store.accept({ ...store.value, generation: 'changed' })
  await store.confirmSwitch()
  expect(store.pendingSwitch).toBeNull()
  expect(window.shiliao!.libraries.open).not.toHaveBeenCalled()
})

it('does not reopen an unavailable record or prompt for the same directory', async () => {
  const store = useLibraryStore()
  const item = store.recent[0]!
  item.available = false
  await store.openRecent(item.id)
  expect(window.shiliao!.libraries.open).not.toHaveBeenCalled()
  item.available = true
  item.displayPath = 'd:/synthetic-old/'
  vi.mocked(window.shiliao!.libraries.open).mockResolvedValue({ ...store.value, generation: 'reopened' })
  await store.openRecent(item.id)
  expect(store.value.generation).toBe('reopened')
  expect(store.pendingSwitch).toBeNull()
  expect(window.shiliao!.libraries.open).toHaveBeenCalledExactlyOnceWith(item.id)
})

it('ignores a delayed recent-list response after removing a record', async () => {
  const store = useLibraryStore()
  const original = [...store.recent]
  let resolve!: (rows: typeof original) => void
  const api = window.shiliao!.libraries
  api.recent = vi.fn().mockImplementationOnce(() => new Promise(done => { resolve = done })).mockResolvedValue([])
  api.forgetRecent = vi.fn(async () => ({ removed: true }))
  const first = store.loadRecent()
  await store.forgetRecent('other')
  resolve(original)
  await first
  expect(store.recent).toEqual([])
  expect(api.open).not.toHaveBeenCalled()
})


it('shows the backend version guidance without leaking the Electron wrapper and retains the session and pending choice', async () => {
  const store = useLibraryStore()
  const reason = '目标库结构为 16，当前程序最高支持 15，请使用支持该结构的程序。'
  vi.mocked(window.shiliao!.libraries.open).mockRejectedValueOnce(
    new Error(`Error invoking remote method 'libraries:open': Error: ${reason}`),
  )
  await store.openRecent('other')
  await store.confirmSwitch()
  expect(store.error).toBe(reason)
  expect(store.value.generation).toBe('old')
  expect(store.pendingSwitch?.grant.id).toBe('other')
  expect(store.switchBlocked).toBe(false)
  store.dismissDialog()
  expect(store.error).toBe('')
  expect(store.value.path).toBe('D:/synthetic-old')
})

it('applies maintenance results only to the matching session and clears the summary after switching', () => {
  const store = useLibraryStore()
  const next = { ...store.value, generation: 'new', path: 'D:/synthetic-moved' }
  const moved: TaskSnapshot = {
    task_id: 'move', sequence: 1, state: 'done', kind: 'library-migrate', message: '已迁移',
    completed: 1, total: 1, library_generation: 'old', result: { library: next, oldPath: store.value.path, path: next.path },
  }
  store.acceptTask(moved)
  expect(store.value.path).toBe(next.path)
  expect(store.maintenanceSummary).toContain(next.path)
  store.accept({ ...next, generation: 'third', path: 'D:/synthetic-third' })
  store.acceptTask(moved)
  expect(store.value.generation).toBe('third')
  expect(store.maintenanceSummary).toBe('')
})


it('revokes old grants only on successful open even when the recent-list write fails', async () => {
  const directory = await mkdtemp(path.join(tmpdir(), 'shiliao-switch-'))
  try {
    const current = useLibraryStore().value
    const next = { ...current, generation: 'next', path: directory }
    const client = { call: vi.fn().mockRejectedValueOnce(new Error('版本过高')).mockResolvedValue(next) }
    const switched = vi.fn()
    const api = new LibraryApi(directory, () => null, () => client as unknown as SidecarClient, switched)
    const write = vi.spyOn(api, 'applyMaintenance').mockRejectedValue(new Error('synthetic write error'))
    await expect(api.openStartup(directory)).rejects.toThrow('版本过高')
    expect(switched).not.toHaveBeenCalled()
    expect(write).not.toHaveBeenCalled()
    const opened = await api.openStartup(directory)
    expect(switched).toHaveBeenCalledTimes(1)
    expect(opened.generation).toBe('next')
    expect(opened.warnings).toEqual(['资料库已打开，但未能保存最近使用记录。'])
    expect(await api.snapshot()).toEqual(opened)
    client.call.mockResolvedValueOnce(current)
    expect((await api.snapshot()).warnings).toEqual([])
  } finally {
    await rmdir(directory)
  }
})

it('keeps two independent task logs instead of reusing the current-task resource',()=>{const panels=usePanelStore();const first:TaskSnapshot={task_id:'first',session_id:'epoch',state:'done',sequence:1,total:1,completed:1,message:'原任务',job_id:1};panels.openTaskLog(first);panels.openTaskLog({...first,task_id:'second',job_id:2,message:'新任务'});expect(panels.allTabs).toHaveLength(2);expect(panels.allTabs[0].resourceKey).toBe('task:epoch:first');expect((panels.allTabs[0].state.snapshot as TaskSnapshot).message).toBe('原任务')})
