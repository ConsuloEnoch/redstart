import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { groups, validateLayout, type WorkspaceLayoutV2 } from './panels'
import { legacyToDockview, persistedTab, validateWorkspaceV2 } from './dockviewState'
import { usePanelStore, type DockAdapter } from '../stores/panels'
import { registerReaderFlusher } from '../readerData'

beforeEach(() => setActivePinia(createPinia()))

describe('Dockview migration and business sessions', () => {
  it('closes only the requested clean tabs without prompting unrelated dirty or fixed tabs', async () => {
    const store = usePanelStore(), clean = store.openDocument(1)!, dirty = store.openDocument(2)!, fixed = store.openDocument(3)!
    const group = groups(store.layout.root)[0]!.id
    store.allTabs.find(tab => tab.id === dirty)!.dirty = true
    store.pin(fixed)
    const flushDirty = vi.fn(async () => {}), flushFixed = vi.fn(async () => {})
    const first = registerReaderFlusher(dirty, flushDirty), second = registerReaderFlusher(fixed, flushFixed)
    try {
      expect(await store.requestClose(clean)).toBe(true)
      await store.requestCloseGroup(group, 'all')
      expect(store.allTabs.map(tab => tab.id)).toEqual([dirty, fixed])
      expect(flushDirty).not.toHaveBeenCalled(); expect(flushFixed).not.toHaveBeenCalled()
    } finally { first(); second() }
  })
  it('preserves mixed split geometry, group IDs, active tabs and duplicate document sessions', () => {
    const store = usePanelStore()
    const a = store.openDocument(1, 7)!, b = store.openDocument(1, 12)!
    const first = groups(store.layout.root)[0]!.id
    store.move(b, first, 'right')
    const c = store.openNewTab(first)!
    store.move(c, first, 'bottom')
    if (store.layout.root?.type === 'split') store.layout.root.ratio = 0.4
    const saved = legacyToDockview(store.layout, 1000, 800)
    const root = saved.grid.root.data as Array<any>
    expect(root.map(node => node.size)).toEqual([400, 600])
    expect(root[0].type).toBe('branch')
    expect(root[0].data.map((node: any) => node.size)).toEqual([400, 400])
    expect(Object.keys(saved.panels)).toEqual([a, c, b])
    const restored = validateWorkspaceV2({ version: 2, engine: 'dockview', engineVersion: '8.6.1', dockOpen: true,
      dockWidth: 420, dockExpanded: true, dockview: saved, sessionTabs: store.allTabs })
    expect(restored.sessionTabs.filter(tab => tab.state.docId === 1).map(tab => tab.state.page)).toEqual([7, 12])
    expect(restored.dockExpanded).toBe(true)
  })

  it('uses the legacy fixed policy migration and excludes documents, marks and undo data', () => {
    const old = validateLayout({ version: 1, dockWidth: 420, root: { type: 'group', id: 'old', tabs: [
      { id: 'tab', kind: 'document', title: 'Old', resourceKey: 'document:old:1', pinned: true, dirty: true,
        state: { docId: 1, page: 4, document: { body: 'private text' }, draft: 'private draft', annotations: [{ text: 'mark' }],
          undo: ['old'], draftSafe: true, readerDraftId: 'draft-id', readerTextState: { selection: { anchor: 2 }, scrollTop: 3, text: 'private editor text',
            previewAnchor: { offset: 80, within: 0.5, text: 'private block text' } },
          readerSourceTextState: { fileId: 7, page: 2, mode: 'preview', selection: { anchor: 1 },
            previewAnchor: { offset: 120, within: 0.25 }, html: 'private markup' },
          readerPdfState: { page: 4, zoom: 1.5, fitWidth: false, scrollTop: 120, scrollLeft: 8, fileId: 11, document: 'private PDF' },
          readerImageState: { scale: 2, x: -32, y: 16, fileId: 12, pixels: 'private image' } } },
    ] } })
    const tab = persistedTab(groups(old.root)[0]!.tabs[0]!)
    expect(tab).toMatchObject({ pinned: false, dirty: false, state: { page: 4, readerDraftId: 'draft-id',
      readerTextState: { scrollTop: 3, previewAnchor: { offset: 80, within: 0.5 } },
      readerSourceTextState: { fileId: 7, page: 2, mode: 'preview', previewAnchor: { offset: 120, within: 0.25 } },
      readerPdfState: { page: 4, zoom: 1.5, fitWidth: false, scrollTop: 120, scrollLeft: 8, fileId: 11 },
      readerImageState: { scale: 2, x: -32, y: 16, fileId: 12 } } })
    expect(JSON.stringify(tab)).not.toMatch(/private|annotations|undo|draftSafe/)
    expect(tab.state.readerSourceTextState).not.toHaveProperty('selection')
    tab.state.readerSourceTextState = { fileId: 7, page: 2, previewAnchor: { offset: 120, within: 1.5 } }
    expect(persistedTab(tab).state.readerSourceTextState).not.toHaveProperty('previewAnchor')
  })

  it('persists only bounded hit navigator dimensions and scroll position',()=>{
    const store=usePanelStore(),id=store.openDocument(1)!,tab=store.allTabs.find(item=>item.id===id)!
    Object.assign(tab.state,{readerHitWidth:336,readerHitScrollTop:1234,hitRows:[{snippet:'private snippet'}]})
    expect(persistedTab(tab).state).toMatchObject({readerHitWidth:336,readerHitScrollTop:1234})
    expect(persistedTab(tab).state).not.toHaveProperty('hitRows')
    tab.state.readerHitWidth=2000;tab.state.readerHitScrollTop=-8
    expect(persistedTab(tab).state).toMatchObject({readerHitWidth:640,readerHitScrollTop:0})
  })

  it('rejects missing and duplicate placements rather than silently losing a tab', () => {
    const store = usePanelStore(); store.openDocument(1)
    const input: WorkspaceLayoutV2 = { version: 2, engine: 'dockview', engineVersion: '8.6.1', dockOpen: true,
      dockWidth: 420, dockExpanded: false, dockview: legacyToDockview(store.layout), sessionTabs: store.allTabs }
    const broken = JSON.parse(JSON.stringify(input))
    broken.dockview.grid.root.data[0].data.views = []
    expect(() => validateWorkspaceV2(broken)).toThrow('未完整恢复')
    broken.dockview.grid.root.data[0].data.views = [store.allTabs[0]!.id, store.allTabs[0]!.id]
    expect(() => validateWorkspaceV2(broken)).toThrow('归属无效')
  })

  it('delegates geometry to one adapter and closes a dirty session only after draft flush', async () => {
    const store = usePanelStore(), id = store.openDocument(1)!
    let ids = [id]
    const adapter: DockAdapter = {
      activeGroupId: () => 'dock-group', group: () => ({ id: 'dock-group', tabs: store.sessionTabs.filter(tab => ids.includes(tab.id)), activeTabId: ids[0] ?? null }),
      groupForTab: () => 'dock-group', add: tab => { ids.push(tab.id) }, remove: vi.fn(tabId => { ids = ids.filter(id => id !== tabId) }),
      activate: vi.fn(), focus: vi.fn(), update: vi.fn(), move: vi.fn(() => true), restore: vi.fn(), snapshot: () => ({ grid: {} }),
    }
    store.installDockAdapter(adapter)
    expect(store.layout.root).toBeNull()
    expect(store.allTabs.map(tab => tab.id)).toEqual([id])
    const second = store.openDocument(1)!
    expect(adapter.add).toBeDefined()
    expect(store.allTabs).toHaveLength(2)
    store.allTabs[0]!.dirty = true
    const release = registerReaderFlusher(id, async () => { store.allTabs.find(tab => tab.id === id)!.state.draftSafe = true })
    try { expect(await store.requestClose(id)).toBe(true) } finally { release() }
    expect(store.allTabs.map(tab => tab.id)).toEqual([second])
    store.allTabs[0]!.dirty = true
    expect(await store.requestClose(second)).toBe(false)
    expect(store.openError).toContain('尚未安全保存')
    expect(store.layout.root).toBeNull()
  })
})
