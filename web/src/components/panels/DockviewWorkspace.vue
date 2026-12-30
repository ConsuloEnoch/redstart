<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import {
  DockviewVue,
  themeLight,
  type DockviewApi,
  type DockviewDidDropEvent,
  type DockviewReadyEvent,
  type IDockviewPanel,
  type SerializedDockview,
} from 'dockview-vue'
import { Columns2, Plus, Rows2 } from '@lucide/vue'
import { Button } from '../ui/button'
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '../ui/tooltip'
import { usePanelStore, type DockAdapter } from '../../stores/panels'
import {
  legacyToDockview,
  validateWorkspaceV2,
} from '../../domain/dockviewState'
import { suppressNativeViews } from '../../nativeViews'
import { endWorkspaceDrag } from '../../workspaceDrag'
import DockviewContent from './DockviewContent.vue'
import DockviewTab from './DockviewTab.vue'
import PanelNodeView from './PanelNodeView.vue'
import 'dockview-vue/dist/styles/dockview.css'
import '../../import-ui.css'

const props = withDefaults(defineProps<{ visible?: boolean }>(), { visible: true })
const panels = usePanelStore(),
  error = ref('')
const viewport = ref<HTMLElement | null>(null)
const gridSize = ref<{ width: number; height: number } | null>(null)
let api: DockviewApi | undefined,
  detach = () => {},
  subscriptions: Array<{ dispose(): void }> = []
let restoring = false
let observer: ResizeObserver | undefined
let layoutFrame = 0
let shouldReveal = false
const dragReason = 'dockview-workspace-drag'
const endDrag = () => suppressNativeViews(false, dragReason)

// Keyboard context menus target Dockview's focusable tab, outside the slot
// containing our Reka trigger. Forward only that case, never a child menu.
function tabMenu(event: MouseEvent) {
  const tab = event.target
  if (!(tab instanceof HTMLElement) || !tab.matches('.dv-tab[role="tab"]')) return
  const trigger = tab.querySelector<HTMLElement>('.reader-dock-tab')
  if (!trigger) return
  event.preventDefault()
  const bounds = trigger.getBoundingClientRect()
  trigger.dispatchEvent(new MouseEvent('contextmenu', {
    bubbles: true, cancelable: true, button: 2,
    clientX: bounds.left + 8, clientY: bounds.bottom,
  }))
}

function revealActiveGroup(view: DockviewApi, element: HTMLElement) {
  const group = view.activeGroup?.element
  if (!group) return
  const viewportRect = element.getBoundingClientRect()
  const groupRect = group.getBoundingClientRect()
  function displacement(start: number, end: number, edge: number, size: number) {
    if (end - start > size) return start <= edge && end > edge ? 0 : start - edge
    if (start < edge) return start - edge
    return Math.max(0, end - edge - size)
  }
  element.scrollLeft += displacement(groupRect.left, groupRect.right, viewportRect.left, element.clientWidth)
  element.scrollTop += displacement(groupRect.top, groupRect.bottom, viewportRect.top, element.clientHeight)
}

function scheduleLayout(reveal = false) {
  shouldReveal ||= reveal
  if (layoutFrame || !props.visible) return
  layoutFrame = requestAnimationFrame(() => {
    layoutFrame = 0
    const element = viewport.value
    const view = api
    if (!props.visible || !element?.clientWidth || !element.clientHeight || !view) return
    // clientWidth and clientHeight round to integers. At fractional DPI,
    // rounding up makes the grid overflow by a fraction of a pixel. Its
    // scrollbar then changes the next ResizeObserver measurement.
    const box = element.getBoundingClientRect()
    const scrollbarWidth = element.offsetWidth - element.clientWidth
    const scrollbarHeight = element.offsetHeight - element.clientHeight
    const width = Math.max(1, Math.floor(box.width - scrollbarWidth), view.minimumWidth)
    const height = Math.max(1, Math.floor(box.height - scrollbarHeight), view.minimumHeight)
    if (gridSize.value?.width !== width || gridSize.value?.height !== height)
      gridSize.value = { width, height }
    if (view.width !== width || view.height !== height) view.layout(width, height)
    if (shouldReveal) void nextTick(() => {
      if (props.visible && element.isConnected) revealActiveGroup(view, element)
    })
    shouldReveal = false
  })
}

function externalDocument(event: DragEvent | PointerEvent) {
  if (panels.drag?.kind === 'document') return panels.drag
  try {
    const raw = (event as DragEvent).dataTransfer?.getData(
      'application/x-shiliao-document',
    )
    if (!raw) return null
    const data = JSON.parse(raw)
    if (
      !Number.isSafeInteger(data.docId) ||
      data.docId < 1 ||
      (data.docIds &&
        (!Array.isArray(data.docIds) ||
          data.docIds.length > 4096 ||
          data.docIds.some(
            (id: unknown) => !Number.isSafeInteger(id) || Number(id) < 1,
          )))
    )
      return null
    return {
      kind: 'document' as const,
      docId: data.docId as number,
      page: Number.isSafeInteger(data.page) && data.page > 0 ? data.page : 1,
      docIds: data.docIds as number[] | undefined,
    }
  } catch {
    return null
  }
}

function dropped(event: DockviewDidDropEvent) {
  const payload = externalDocument(event.nativeEvent)
  if (!payload || !api) return
  try {
    const target = (
      event.nativeEvent.target as Element | null
    )?.closest<HTMLElement>('.reader-dock-tab')?.dataset.tabId
    if (target && !payload.docIds) {
      panels.openDocumentInTab(target, payload.docId, payload.page)
      return
    }
    const ids = payload.docIds?.length ? payload.docIds : [payload.docId]
    let groupId = event.group?.id
    const first = panels.openDocument(
      ids[0]!,
      payload.page,
      true,
      groupId,
      event.position === 'center',
    )
    if (first && groupId && event.position !== 'center') {
      panels.move(first, groupId, event.position)
      groupId = api.getPanel(first)?.group.id
    }
    if (ids.length > 1) panels.openDocuments(ids.slice(1), groupId)
    if (first) panels.activate(first)
  } finally {
    endWorkspaceDrag()
    endDrag()
  }
}

function split(groupId: string, direction: 'right' | 'bottom') {
  const id = panels.openNewTab(groupId)
  if (id) panels.move(id, groupId, direction)
}

function ready(event: DockviewReadyEvent) {
  api = event.api
  const view = api
  const protect = (panel: IDockviewPanel) => {
    panel.api.close = () => {
      void panels.requestClose(panel.id)
    }
  }
  const adapter: DockAdapter = {
    activeGroupId: () => view.activeGroup?.id ?? null,
    group: (id) => {
      const group = id
        ? view.getGroup(id)
        : (view.activeGroup ?? view.groups[0])
      return group
        ? {
            id: group.id,
            tabs: group.panels.flatMap((panel) => {
              const tab = panels.sessionTabs.find(
                (item) => item.id === panel.id,
              )
              return tab ? [tab] : []
            }),
            activeTabId: group.activePanel?.id ?? null,
          }
        : undefined
    },
    groupForTab: (id) => view.getPanel(id)?.group.id ?? null,
    add: (tab, groupId, index) => {
      const group = groupId ? view.getGroup(groupId) : view.activeGroup
      const panel = view.addPanel({
        id: tab.id,
        title: tab.title,
        component: 'reader-content',
        tabComponent: 'reader-tab',
        params: { sessionId: tab.id },
        renderer: 'always',
        minimumWidth: 280,
        minimumHeight: 180,
        ...(group
          ? {
              position: {
                referenceGroup: group.id,
                direction: 'within' as const,
                index,
              },
            }
          : {}),
      })
      protect(panel)
    },
    remove: (id) => {
      const panel = view.getPanel(id)
      if (panel) view.removePanel(panel)
    },
    activate: (id) => view.getPanel(id)?.api.setActive(),
    focus: (id) => view.getGroup(id)?.api.setActive(),
    update: (tab) => view.getPanel(tab.id)?.api.setTitle(tab.title),
    move: (id, groupId, zone, index) => {
      const panel = view.getPanel(id),
        group = view.groups.find((item) => item.id === groupId)
      if (
        !panel ||
        !group ||
        (panel.group.id === groupId &&
          zone !== 'center' &&
          group.panels.length === 1)
      )
        return false
      panel.api.moveTo({ group, position: zone, index })
      return true
    },
    restore: (input) => {
      restoring = true
      try {
        const saved =
          input.version === 2
            ? (validateWorkspaceV2(input).dockview as SerializedDockview)
            : legacyToDockview(
                input,
                view.width || input.dockWidth,
                view.height || 800,
              )
        view.fromJSON(saved)
        view.panels.forEach(protect)
        view.groups.forEach((group) => {
          group.api.close = () => {
            void panels.requestCloseGroup(group.id, 'all')
          }
        })
      } finally {
        restoring = false
      }
    },
    snapshot: () => view.toJSON(),
  }
  try {
    detach = panels.installDockAdapter(adapter)
  } catch (exc) {
    error.value = `工作区迁移未完成，已保留原布局：${exc instanceof Error ? exc.message : String(exc)}`
    return
  }
  subscriptions = [
    view.onDidLayoutChange(() => {
      if (!restoring) panels.geometryChanged()
      scheduleLayout()
    }),
    view.onDidActiveGroupChange(() => {
      panels.geometryChanged()
      scheduleLayout(true)
    }),
    view.onDidActivePanelChange(() => scheduleLayout(true)),
    view.onDidAddPanel(protect),
    view.onDidAddGroup((group) => {
      group.api.close = () => {
        void panels.requestCloseGroup(group.id, 'all')
      }
    }),
    view.onUnhandledDragOver((event) => {
      if (
        panels.drag?.kind === 'document' ||
        (event.nativeEvent as DragEvent).dataTransfer?.types.includes(
          'application/x-shiliao-document',
        )
      )
        event.accept()
    }),
    view.onDidDrop(dropped),
    view.onWillDragPanel(() => suppressNativeViews(true, dragReason)),
    view.onWillDragGroup(() => suppressNativeViews(true, dragReason)),
  ]
  if (viewport.value) {
    observer = new ResizeObserver(() => scheduleLayout(true))
    observer.observe(viewport.value)
  }
  scheduleLayout(true)
  document.addEventListener('dragend', endDrag, true)
  document.addEventListener('drop', endDrag, true)
  window.addEventListener('blur', endDrag)
}

watch(
  () => panels.allTabs.map((tab) => [tab.id, tab.title]),
  () => {
    if (api)
      for (const tab of panels.allTabs)
        if (api.getPanel(tab.id)?.api.title !== tab.title)
          api.getPanel(tab.id)?.api.setTitle(tab.title)
  },
  { deep: true },
)
watch(() => props.visible, (visible) => {
  if (visible) scheduleLayout(true)
}, { flush: 'post' })
onBeforeUnmount(() => {
  observer?.disconnect()
  if (layoutFrame) cancelAnimationFrame(layoutFrame)
  subscriptions.forEach((subscription) => subscription.dispose())
  detach()
  endDrag()
  document.removeEventListener('dragend', endDrag, true)
  document.removeEventListener('drop', endDrag, true)
  window.removeEventListener('blur', endDrag)
})
</script>

<template>
  <TooltipProvider>
    <div class="dockview-workspace import-modern" role="group" aria-label="多标签阅览工作区">
      <p v-if="error" class="reader-workspace-error" role="alert">
        {{ error }}
      </p>
      <PanelNodeView
        v-if="error && panels.layout.root"
        :node="panels.layout.root"
      />
      <div
        v-show="!error"
        ref="viewport"
        class="reader-dockview-viewport"
        role="group"
        aria-label="分栏滚动区域"
        tabindex="0"
        @contextmenu.capture="tabMenu"
      >
      <DockviewVue
        class="reader-dockview"
        :style="gridSize ? { width: `${gridSize.width}px`, height: `${gridSize.height}px` } : undefined"
        :theme="themeLight"
        default-renderer="always"
        :disable-auto-resizing="true"
        :disable-floating-groups="true"
        :keyboard-navigation="true"
        @ready="ready"
      >
        <template #panel-reader-content="slot"
          ><DockviewContent :api="slot.api" :workspace-visible="visible"
        /></template>
        <template #tab-reader-tab="slot"
          ><DockviewTab :api="slot.api"
        /></template>
        <template #rightHeaderActions="slot">
          <div class="reader-group-actions import-modern">
            <Tooltip
              ><TooltipTrigger as-child
                ><Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label="新建标签页"
                  @click="panels.openNewTab(slot.group.id)"
                  ><Plus
                    class="size-4"
                    aria-hidden="true" /></Button></TooltipTrigger
              ><TooltipContent>新建标签页</TooltipContent></Tooltip
            >
            <Tooltip
              ><TooltipTrigger as-child
                ><Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label="向右新建分栏"
                  @click="split(slot.group.id, 'right')"
                  ><Columns2
                    class="size-4"
                    aria-hidden="true" /></Button></TooltipTrigger
              ><TooltipContent>向右新建分栏</TooltipContent></Tooltip
            >
            <Tooltip
              ><TooltipTrigger as-child
                ><Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label="向下新建分栏"
                  @click="split(slot.group.id, 'bottom')"
                  ><Rows2
                    class="size-4"
                    aria-hidden="true" /></Button></TooltipTrigger
              ><TooltipContent>向下新建分栏</TooltipContent></Tooltip
            >
          </div>
        </template>
        <template #watermark
          ><div class="reader-workspace-empty">
            <p>打开文献，或把文献拖到此处。</p>
            <Button variant="outline" @click="panels.openNewTab()"
              >新建标签页</Button
            >
          </div></template
        >
      </DockviewVue>
      </div>
      <p v-if="panels.openError" class="reader-workspace-error" role="alert">
        {{ panels.openError }}
      </p>
    </div>
  </TooltipProvider>
</template>

<style scoped>
.dockview-workspace {
  position: relative;
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
}
.reader-dockview-viewport {
  container-type: inline-size;
  flex: 1 1 0;
  min-width: 0;
  min-height: 0;
  overflow: auto;
  overscroll-behavior: contain;
}
.reader-group-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 8px;
}
.reader-workspace-empty {
  display: grid;
  justify-items: center;
  align-content: center;
  height: 100%;
  gap: 16px;
  padding: 24px;
  color: var(--muted-foreground);
}
.reader-workspace-error {
  flex: 0 0 auto;
  padding: 8px 16px;
  color: var(--destructive);
  background: var(--destructive-soft);
}
</style>
