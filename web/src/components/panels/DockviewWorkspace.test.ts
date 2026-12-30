import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { DockviewVue, type DockviewApi } from 'dockview-vue'
import DockviewWorkspace from './DockviewWorkspace.vue'
import { usePanelStore } from '../../stores/panels'
import { useLibraryStore } from '../../stores/library'
import { groups } from '../../domain/panels'
import { registerReaderFlusher } from '../../readerData'

let wrapper: VueWrapper | undefined
beforeEach(() => {
  setActivePinia(createPinia())
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => window.setTimeout(() => callback(performance.now()), 0))
  vi.stubGlobal('cancelAnimationFrame', (id: number) => window.clearTimeout(id))
  vi.stubGlobal('matchMedia', () => ({ matches: false, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {} }))
})
afterEach(() => { wrapper?.unmount(); wrapper = undefined; document.body.innerHTML = ''; vi.unstubAllGlobals(); vi.restoreAllMocks() })

async function setup() {
  wrapper = mount(DockviewWorkspace, { attachTo: document.body, global: { plugins: [createPinia()], stubs: { PanelRenderer: { template: '<div class="synthetic-panel">Synthetic panel</div>' } } } })
  await flushPromises()
  const event = wrapper.findComponent(DockviewVue).emitted('ready')?.[0]?.[0] as { api: DockviewApi }
  expect(event?.api).toBeDefined()
  event.api.layout(1000, 800)
  await flushPromises()
  return event.api
}

it('mounts the installed Dockview engine and migrates without retaining a live legacy tree', async () => {
  const store = usePanelStore(), a = store.openDocument(1, 3)!, b = store.openDocument(1, 7)!
  store.move(b, groups(store.layout.root)[0]!.id, 'right')
  // Use the same active Pinia for the real component mount.
  wrapper = mount(DockviewWorkspace, { attachTo: document.body, global: { stubs: { PanelRenderer: true } } })
  await flushPromises()
  const { api } = wrapper.findComponent(DockviewVue).emitted('ready')![0]![0] as { api: DockviewApi }
  api.layout(1000, 800)
  expect(api.groups).toHaveLength(2)
  expect(api.panels.map(panel => panel.id).sort()).toEqual([a, b].sort())
  expect(store.layout.root).toBeNull()
  expect(store.allTabs.map(tab => tab.state.page)).toEqual([3, 7])
  const saved = store.workspaceSnapshot()
  expect(saved.version).toBe(2)
  wrapper.unmount(); wrapper = undefined
  expect(store.allTabs).toHaveLength(2)
})

it('routes even the engine panel close through a successful draft flush', async () => {
  const api = await setup(), store = usePanelStore()
  const id = store.openNewTab()!
  await flushPromises()
  const tab = store.allTabs.find(tab => tab.id === id)!
  tab.dirty = true
  api.getPanel(id)!.api.close()
  await flushPromises()
  expect(api.getPanel(id)).toBeDefined()
  const unregister = registerReaderFlusher(id, async () => { tab.state.draftSafe = true })
  try { api.getPanel(id)!.api.close(); await flushPromises() } finally { unregister() }
  expect(api.getPanel(id)).toBeUndefined()
  expect(store.allTabs).toHaveLength(0)
})

it('opens group-local new tabs and creates real horizontal and vertical splits', async () => {
  const api = await setup(), store = usePanelStore()
  const a = store.openNewTab()!, group = api.getPanel(a)!.group.id
  const b = store.openNewTab(group)!
  expect(store.move(b, group, 'right')).toBe(true)
  const c = store.openNewTab(group)!
  expect(store.move(c, group, 'bottom')).toBe(true)
  expect(api.groups).toHaveLength(3)
  expect(store.workspaceSnapshot()).toMatchObject({ version: 2, sessionTabs: expect.arrayContaining([expect.objectContaining({ id: a }), expect.objectContaining({ id: b }), expect.objectContaining({ id: c })]) })
  expect(store.layout.root).toBeNull()
})

it('copies a reading position immediately after its source without sharing draft or selection state', async () => {
  const api = await setup(), store = usePanelStore()
  const first = store.openDocument(1, 3)!
  const group = api.getPanel(first)!.group
  const last = store.openDocument(1, 7, true, group.id)!
  const original = store.allTabs.find(tab => tab.id === first)!
  original.dirty = true
  original.state.readerMode = 'edit'
  original.state.readerDraftId = 'synthetic-draft'
  original.state.readerDraftPageUuid = 'synthetic-page'
  original.state.readerTextState = { selection: { anchor: 2 }, scrollTop: 120, preserveLines: true }
  const copyId = store.copyTab(first)!
  expect(copyId).not.toBe(first)
  expect(group.panels.map(panel => panel.id)).toEqual([first, copyId, last])
  expect(group.activePanel?.id).toBe(copyId)
  const copy = store.allTabs.find(tab => tab.id === copyId)!
  expect(copy.dirty).toBe(false)
  expect(copy.state).toMatchObject({ page: 3, readerMode: 'edit', readerTextState: { scrollTop: 120, preserveLines: true } })
  expect(copy.state).not.toHaveProperty('readerDraftId')
  expect(copy.state).not.toHaveProperty('readerDraftPageUuid')
  expect(copy.state.readerTextState).not.toHaveProperty('selection')
  ;(copy.state.readerTextState as { scrollTop: number }).scrollTop = 0
  expect(original.state.readerTextState).toHaveProperty('scrollTop', 120)
  expect(original.dirty).toBe(true)
})

it('retains a suspended same-library tab through upgrade and removes it if the database identity changes', async () => {
  const api = await setup(), store = usePanelStore(), library = useLibraryStore()
  const id = store.openDocument(1, 4)!
  const original = store.allTabs.find(tab => tab.id === id)!
  Object.assign(original.state, { libraryPath: 'D:\\synthetic', libraryUuid: 'original-library' })
  const snapshot = {
    generation: 'test-generation', path: 'D:/synthetic', name: '合成库',
    schema_version: 11, target_schema: 12, pending_migrations: [12], counts: {}, warnings: [],
  }
  library.accept({ ...snapshot, mode: 'needs_upgrade' })
  expect(api.getPanel(id)).toBeDefined()
  library.accept({ ...snapshot, mode: 'ready', generation: 'upgraded', libraryUuid: 'original-library' })
  expect(api.getPanel(id)).toBeDefined()
  expect(original.state).toMatchObject({ page: 4, libraryGeneration: 'upgraded' })
  library.accept({ ...snapshot, mode: 'ready', generation: 'replaced', libraryUuid: 'other-library' })
  expect(api.getPanel(id)).toBeUndefined()
})
