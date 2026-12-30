import type { PanelGroup, PanelTab, WorkspaceLayoutV1 } from '../src/domain/panels'
import { demoDocuments } from '../src/domain/catalogue'

export function fourPanelWorkspace(): WorkspaceLayoutV1 {
  const group = (name: string, docId: number): PanelGroup => {
    const tab: PanelTab = { id: `tab-${name}`, kind: 'document', title: demoDocuments[docId - 1].title, resourceKey: `document:demo:${docId}`, pinned: true, dirty: false, stateVersion: 1, state: { docId, page: 1, scrollTop: 0, scrollLeft: 0 } }
    return { type: 'group', id: name, tabs: [tab], activeTabId: tab.id }
  }
  return { version: 1, dockOpen: true, dockWidth: 900, activeGroupId: 'bottom-right', root: {
    type: 'split', id: 'rows', direction: 'vertical', ratio: .5,
    first: { type: 'split', id: 'top', direction: 'horizontal', ratio: .5, first: group('top-left', 1), second: group('top-right', 2) },
    second: { type: 'split', id: 'bottom', direction: 'horizontal', ratio: .5, first: group('bottom-left', 3), second: group('bottom-right', 4) },
  } }
}
