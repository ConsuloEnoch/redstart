import type { Orientation, SerializedDockview } from 'dockview-vue'
import { groups, newId, validateLayout, type PanelNode, type PanelTab, type WorkspaceLayoutV1, type WorkspaceLayoutV2 } from './panels'
import type { ReaderPreviewAnchor } from './readerText'

const navigationKeys = new Set(['docId', 'page', 'scrollTop', 'scrollLeft', 'preserveLines', 'libraryGeneration', 'libraryPath',
  'searchContext', 'hitNavigator', 'route', 'taskId', 'fileId', 'readerMode', 'sourceFileId', 'sourcePageNo',
  'readerDraftId', 'readerDraftPageUuid', 'libraryUuid', 'documentUuid', 'pageUuid'])
const textViewKeys = ['scrollTop', 'scrollLeft', 'previewScrollTop', 'mode', 'preserveLines', 'previewAnchor']
const viewKeys: Record<string, string[]> = {
  readerTextState: ['selection', ...textViewKeys],
  readerSourceTextState: ['fileId', 'page', ...textViewKeys],
  readerPdfState: ['page', 'zoom', 'fitWidth', 'scrollTop', 'scrollLeft', 'fileId'],
  readerImageState: ['scale', 'x', 'y', 'fileId'],
}
const clone = <T>(value: T): T => JSON.parse(JSON.stringify(value)) as T

/** Layouts retain navigation descriptors, never editor documents or autosaved content. */
export function persistedTab(tab: PanelTab): PanelTab {
  const state: Record<string, unknown> = {}
  const dimensions = { readerNavigationWidth: [224, 480], readerHitWidth:[224,640], readerProofHorizontal: [10, 90], readerProofVertical: [10, 90] } as const
  for (const [key, [min, max]] of Object.entries(dimensions)) {
    const value = tab.state[key]
    if (typeof value === 'number' && Number.isFinite(value)) state[key] = Math.min(max, Math.max(min, value))
  }
  if (typeof tab.state.readerProofSourceHidden === 'boolean') state.readerProofSourceHidden = tab.state.readerProofSourceHidden
  if(typeof tab.state.readerHitScrollTop==='number'&&Number.isFinite(tab.state.readerHitScrollTop))state.readerHitScrollTop=Math.max(0,Math.min(100_000_000,tab.state.readerHitScrollTop))
  for (const [key, value] of Object.entries(tab.state)) {
    if (navigationKeys.has(key) && value !== undefined) state[key] = clone(value)
    if (viewKeys[key] && value && typeof value === 'object') {
      const view = Object.fromEntries(Object.entries(value).filter(([name]) => viewKeys[key]!.includes(name)))
      if (key === 'readerSourceTextState' && (!Number.isSafeInteger(view.fileId) || Number(view.fileId) < 1 ||
          !Number.isSafeInteger(view.page) || Number(view.page) < 1)) continue
      if ('previewAnchor' in view) {
        const anchor = view.previewAnchor as ReaderPreviewAnchor | undefined
        if (anchor && Number.isSafeInteger(anchor.offset) && anchor.offset >= 0 &&
            Number.isFinite(anchor.within) && anchor.within >= 0 && anchor.within <= 1)
          view.previewAnchor = { offset: anchor.offset, within: anchor.within }
        else delete view.previewAnchor
      }
      state[key] = view
    }
  }
  return { id: tab.id, kind: tab.kind, title: tab.title, resourceKey: tab.resourceKey,
    pinned: tab.pinned, preview: Boolean(tab.preview), dirty: false, stateVersion: 1, state }
}

export function legacyToDockview(input: WorkspaceLayoutV1, width = input.dockWidth, height = 800): SerializedDockview {
  const layout = validateLayout(input)
  const tabs = groups(layout.root).flatMap(group => group.tabs)
  const panels = Object.fromEntries(tabs.map(tab => [tab.id, {
    id: tab.id, contentComponent: 'reader-content', tabComponent: 'reader-tab', title: tab.title,
    renderer: 'always' as const, params: { sessionId: tab.id }, minimumWidth: 280, minimumHeight: 180,
  }]))
  type GridNode = SerializedDockview['grid']['root']
  const build = (node: PanelNode, axis: 'horizontal' | 'vertical', w: number, h: number): GridNode[] => {
    const size = axis === 'horizontal' ? w : h
    if (node.type === 'group') return [{ type: 'leaf', size, data: {
      id: node.id, views: node.tabs.map(tab => tab.id), activeView: node.activeTabId ?? undefined,
    } }]
    if (node.direction !== axis) return [{ type: 'branch', size, data: build(node, axis === 'horizontal' ? 'vertical' : 'horizontal', w, h) }]
    return [
      ...build(node.first, axis, axis === 'horizontal' ? w * node.ratio : w, axis === 'vertical' ? h * node.ratio : h),
      ...build(node.second, axis, axis === 'horizontal' ? w * (1 - node.ratio) : w, axis === 'vertical' ? h * (1 - node.ratio) : h),
    ]
  }
  const axis = layout.root?.type === 'split' ? layout.root.direction : 'horizontal'
  return { grid: { root: { type: 'branch', data: layout.root ? build(layout.root, axis, width, height) : [] },
    width, height, orientation: (axis === 'horizontal' ? 'HORIZONTAL' : 'VERTICAL') as Orientation }, panels,
  activeGroup: layout.activeGroupId ?? undefined }
}

export function validateWorkspaceV2(input: unknown): WorkspaceLayoutV2 {
  const raw = input as Partial<WorkspaceLayoutV2> | null
  if (!raw || raw.version !== 2 || raw.engine !== 'dockview' || !raw.engineVersion?.startsWith('8.') || !Array.isArray(raw.sessionTabs) || raw.sessionTabs.length > 4096) throw new Error('新版工作区格式或引擎版本无效。')
  // Reuse the existing ID, kind and fixed/preview policy validator.
  const checked = validateLayout({ version: 1, tabPolicyVersion: 2, dockWidth: raw.dockWidth, root: {
    type: 'group', id: 'session-validation', tabs: raw.sessionTabs, activeTabId: raw.sessionTabs[0]?.id,
  } })
  const tabs = groups(checked.root).flatMap(group => group.tabs).map(persistedTab)
  const data = clone(raw.dockview) as SerializedDockview
  if (!data?.grid?.root || !data.panels || data.floatingGroups?.length || data.popoutGroups?.length || data.edgeGroups && Object.keys(data.edgeGroups).length) throw new Error('工作区包含不支持的窗口或布局。')
  if (data.grid.root.type !== 'branch' || !['HORIZONTAL', 'VERTICAL'].includes(data.grid.orientation)
    || !Number.isFinite(data.grid.width) || data.grid.width < 0 || !Number.isFinite(data.grid.height) || data.grid.height < 0) throw new Error('工作区尺寸或方向无效。')
  const ids = new Set(tabs.map(tab => tab.id)), placed = new Set<string>(), groupIds = new Set<string>()
  let nodes = 0
  const visit = (node: SerializedDockview['grid']['root']) => {
    if (!node || ++nodes > 256 || !Number.isFinite(node.size ?? 0) || (node.size ?? 0) < 0) throw new Error('工作区节点无效。')
    if (node.type === 'branch' && Array.isArray(node.data)) { node.data.forEach(visit); return }
    if (node.type !== 'leaf' || Array.isArray(node.data) || !Array.isArray(node.data.views) || typeof node.data.id !== 'string' || groupIds.has(node.data.id)) throw new Error('工作区分组无效。')
    groupIds.add(node.data.id)
    for (const id of node.data.views) {
      if (!ids.has(id) || placed.has(id)) throw new Error('工作区标签归属无效。')
      placed.add(id)
    }
    if (node.data.activeView && !node.data.views.includes(node.data.activeView)) node.data.activeView = node.data.views[0]
  }
  visit(data.grid.root)
  if (placed.size !== ids.size) throw new Error('工作区标签未完整恢复。')
  if (data.activeGroup && !groupIds.has(data.activeGroup)) data.activeGroup = [...groupIds][0]
  data.panels = Object.fromEntries(tabs.map(tab => [tab.id, { id: tab.id, contentComponent: 'reader-content',
    tabComponent: 'reader-tab', title: tab.title, renderer: 'always', params: { sessionId: tab.id }, minimumWidth: 280, minimumHeight: 180 }]))
  return { version: 2, engine: 'dockview', engineVersion: '8.6.1', dockOpen: Boolean(raw.dockOpen), dockWidth: checked.dockWidth,
    dockExpanded: Boolean(raw.dockExpanded), dockview: data, sessionTabs: tabs }
}

/** A one-time fallback when leaving the modern host; never a second live tree. */
export function dockviewToLegacy(input: WorkspaceLayoutV2, sessions = input.sessionTabs): WorkspaceLayoutV1 {
  const data = input.dockview as SerializedDockview
  type GridNode = SerializedDockview['grid']['root']
  const byId = new Map(sessions.map(tab => [tab.id, tab]))
  const visit = (node: GridNode, axis: 'horizontal' | 'vertical'): PanelNode | null => {
    if (node.type === 'leaf' && !Array.isArray(node.data)) return { type: 'group', id: node.data.id,
      tabs: node.data.views.flatMap(id => byId.has(id) ? [byId.get(id)!] : []), activeTabId: node.data.activeView ?? null }
    if (!Array.isArray(node.data) || !node.data.length) return null
    const children = node.data.flatMap(child => { const panel = visit(child, axis === 'horizontal' ? 'vertical' : 'horizontal'); return panel ? [{ panel, size: child.size || 1 }] : [] })
    const combine = (index: number): PanelNode => index === children.length - 1 ? children[index]!.panel : {
      type: 'split', id: newId('split'), direction: axis, ratio: children[index]!.size / children.slice(index).reduce((sum, child) => sum + child.size, 0),
      first: children[index]!.panel, second: combine(index + 1),
    }
    return children.length ? combine(0) : null
  }
  return { version: 1, tabPolicyVersion: 2, dockOpen: input.dockOpen, dockWidth: input.dockWidth,
    root: visit(data.grid.root, data.grid.orientation === 'HORIZONTAL' ? 'horizontal' : 'vertical'), activeGroupId: data.activeGroup ?? null }
}
