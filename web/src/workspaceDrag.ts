import { usePanelStore } from './stores/panels'
import { suppressNativeViews } from './nativeViews'

let ghost: HTMLElement | null = null
let endTimer = 0
export function endWorkspaceDrag() {
  window.clearTimeout(endTimer); endTimer = 0
  usePanelStore().endDrag(); suppressNativeViews(false)
  ghost?.remove(); ghost = null
}
function setDragImage(event: DragEvent, title: string) {
  if (!event.dataTransfer) return
  window.clearTimeout(endTimer); endTimer = 0
  ghost?.remove(); ghost = document.createElement('div')
  ghost.className = 'workspace-drag-image'; ghost.setAttribute('aria-hidden', 'true'); ghost.textContent = title
  document.body.append(ghost); event.dataTransfer.setDragImage(ghost, 20, 18)
  suppressNativeViews(true)
}
export function beginTabDrag(event: DragEvent, id: string, title: string) {
  if (!event.dataTransfer) return
  event.dataTransfer.setData('application/x-shiliao-tab', id); event.dataTransfer.effectAllowed = 'move'
  usePanelStore().startDrag(id); setDragImage(event, title)
}
export function beginDocumentDrag(event: DragEvent, docId: number, title: string, page = 1, docIds?:number[]) {
  if (!event.dataTransfer) return
  event.dataTransfer.setData('application/x-shiliao-document', JSON.stringify({ docId, page,docIds })); event.dataTransfer.effectAllowed = 'copy'
  usePanelStore().startDocumentDrag(docId, page,docIds); setDragImage(event, docIds&&docIds.length>1?`${docIds.length} 部文献 · ${title}`:title)
}

export function installWorkspaceDrag() {
  const panels = usePanelStore()
  const clearHover = () => { panels.dropGroupId = null; panels.dropTabId = null }
  const over = (event: DragEvent) => {
    if (!panels.drag) { clearHover(); return }
    const element = document.elementFromPoint(event.clientX, event.clientY)
    const group = element?.closest<HTMLElement>('.panel-group')
    const tab = element?.closest<HTMLElement>('.panel-tab')
    if (!group) { clearHover(); return }
    if (panels.drag.kind === 'document' && tab?.dataset.tabId) {
      panels.dropGroupId = group.dataset.groupId ?? null; panels.dropTabId = tab.dataset.tabId; event.preventDefault(); return
    }
    const box = group.querySelector<HTMLElement>(':scope > .panel-group-content')?.getBoundingClientRect()
    if (box && event.clientX >= box.left && event.clientX < box.right && event.clientY >= box.top && event.clientY < box.bottom) {
      panels.dropGroupId = group.dataset.groupId ?? null; panels.dropTabId = null; event.preventDefault()
    } else clearHover()
  }
  const leave = (event: DragEvent) => {
    const next = event.relatedTarget
    if (next instanceof Element && !next.closest('.panel-group')) clearHover()
    else if (!next && (event.target === document.documentElement || event.clientX <= 0 || event.clientY <= 0 || event.clientX >= innerWidth || event.clientY >= innerHeight)) clearHover()
  }
  // A capture listener's microtask can run before the target's drop handler.
  // Use a new event-loop turn so the target can consume the drag session first.
  const drop = () => { window.clearTimeout(endTimer); endTimer = window.setTimeout(endWorkspaceDrag, 0) }
  const escape = (event: KeyboardEvent) => { if (event.key === 'Escape') endWorkspaceDrag() }
  document.addEventListener('dragover', over, true); document.addEventListener('dragleave', leave, true)
  document.addEventListener('drop', drop, true); document.addEventListener('dragend', endWorkspaceDrag, true)
  document.addEventListener('keydown', escape, true); window.addEventListener('blur', endWorkspaceDrag)
  return () => {
    document.removeEventListener('dragover', over, true); document.removeEventListener('dragleave', leave, true)
    document.removeEventListener('drop', drop, true); document.removeEventListener('dragend', endWorkspaceDrag, true)
    document.removeEventListener('keydown', escape, true); window.removeEventListener('blur', endWorkspaceDrag)
    endWorkspaceDrag()
  }
}
