<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { BookOpenText, CircleHelp, Columns2, FileImage, ListTree, PanelRightClose, Pin, Plus, SquarePlus, X } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { ContextMenu, ContextMenuCheckboxItem, ContextMenuContent, ContextMenuItem, ContextMenuSeparator, ContextMenuTrigger } from '@/components/ui/context-menu'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { groups, type DropZone, type PanelGroup, type PanelKind } from '../../domain/panels'
import { usePanelStore } from '../../stores/panels'
import { beginTabDrag, endWorkspaceDrag } from '../../workspaceDrag'
import { suppressNativeViews } from '../../nativeViews'
import PanelRenderer from './PanelRenderer.vue'

const props = defineProps<{ group: PanelGroup }>()
const panels = usePanelStore()
const root = ref<HTMLElement | null>(null)
const active = computed(() => props.group.tabs.find((tab) => tab.id === props.group.activeTabId) ?? props.group.tabs[0])
const menuReason = `menu:${props.group.id}`
function toggleMenu(open: boolean) {
  if (open) panels.focusGroup(props.group.id)
  suppressNativeViews(open, menuReason)
}
onBeforeUnmount(() => suppressNativeViews(false, menuReason))
const icons = { document: BookOpenText, source: FileImage, diff: Columns2, taskLog: ListTree, help: CircleHelp, start: SquarePlus } satisfies Record<PanelKind, unknown>

function tabButton(id: string) { return [...(root.value?.querySelectorAll<HTMLButtonElement>('[role="tab"]') ?? [])].find((button) => button.dataset.tabId === id) }
watch(() => active.value?.id, async (id) => {
  await nextTick()
  if (id) tabButton(id)?.closest('.panel-tab')?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
}, { immediate: true })
async function keyTab(event: KeyboardEvent, id: string) {
  const index = props.group.tabs.findIndex((tab) => tab.id === id)
  let nextId: string | undefined
  if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') nextId = props.group.tabs[(index + (event.key === 'ArrowRight' ? 1 : -1) + props.group.tabs.length) % props.group.tabs.length]?.id
  else if (event.key === 'Home' || event.key === 'End') nextId = props.group.tabs[event.key === 'Home' ? 0 : props.group.tabs.length - 1]?.id
  else if (event.key === 'Delete') { if (!panels.close(id)) return; nextId = props.group.activeTabId ?? undefined }
  else return
  event.preventDefault()
  if (nextId) { panels.activate(nextId); await nextTick(); tabButton(nextId)?.focus() }
}
function closeMiddle(event: MouseEvent, id: string) { if (event.button === 1) { event.preventDefault(); panels.close(id) } }
function dragStart(event: DragEvent, id: string, title: string) {
  if ((event.target as Element).closest('.tab-close,.tab-pin')) { event.preventDefault(); return }
  beginTabDrag(event, id, title)
}
function dragEnd() { endWorkspaceDrag() }
function dropOnTab(id: string, index: number) {
  if (panels.drag?.kind === 'document') { panels.focusGroup(props.group.id);if(panels.drag.docIds)panels.openDocuments(panels.drag.docIds,props.group.id,id);else panels.openDocumentInTab(id, panels.drag.docId, panels.drag.page); dragEnd() }
  else drop('center', index)
}
function over(event: DragEvent) { if (panels.drag) { event.preventDefault(); if (event.dataTransfer) event.dataTransfer.dropEffect = panels.drag.kind === 'tab' ? 'move' : 'copy' } }
function dropContent(event: DragEvent) {
  if (panels.drag?.kind === 'document' && panels.dropGroupId === props.group.id && !panels.dropTabId) {
    event.preventDefault();if(panels.drag.docIds)panels.openDocuments(panels.drag.docIds,props.group.id);else panels.openDocument(panels.drag.docId, panels.drag.page, true, props.group.id)
  }
  dragEnd()
}
function drop(zone: DropZone, index?: number) {
  const id = panels.draggingTabId; if (!id) { dragEnd(); return }
  const rect = root.value?.getBoundingClientRect()
  if (rect && ['left', 'right'].includes(zone) && rect.width < 565) {
    const limit = Math.max(320, innerWidth - 500); const needed = panels.dockWidth + (565 - rect.width) + 10
    if (needed > Math.min(1000, limit)) { dragEnd(); return }
    panels.resizeDock(needed)
  }
  if (rect && ['top', 'bottom'].includes(zone) && rect.height < 365) { dragEnd(); return }
  panels.move(id, props.group.id, zone, index); dragEnd()
}
</script>

<template>
  <section ref="root" class="panel-group" :data-group-id="group.id" :class="{ 'focused-group': panels.activeGroupId === group.id }" @pointerdown.capture="panels.focusGroup(group.id)" @focusin="panels.focusGroup(group.id)" @dragover="over" @drop="dropContent">
    <TooltipProvider>
      <div class="panel-group-toolbar browser-tabbar import-modern">
        <nav class="panel-tabs" role="tablist" aria-label="阅览标签">
          <ContextMenu v-for="(tab, index) in group.tabs" :key="tab.id" @update:open="toggleMenu">
            <ContextMenuTrigger as-child>
              <div :data-tab-id="tab.id" class="panel-tab" draggable="true"
                :class="{ active: tab.id === active?.id, preview: tab.preview, pinned: tab.pinned, 'document-drop-target': panels.dropTabId === tab.id }"
                @dragstart="dragStart($event, tab.id, tab.title)" @dragend="dragEnd" @drop.stop.prevent="dropOnTab(tab.id, index)"
                @dragover="over" @mousedown.middle.prevent @auxclick="closeMiddle($event, tab.id)">
                <Button variant="ghost" size="sm" class="panel-tab-main" type="button" role="tab" :id="`tab-button-${tab.id}`"
                  :data-tab-id="tab.id" :aria-selected="tab.id === active?.id" :aria-controls="`tab-content-${group.id}`"
                  :tabindex="tab.id === active?.id ? 0 : -1" :title="tab.title"
                  @click="panels.activate(tab.id)" @dblclick="panels.promote(tab.id)" @keydown="keyTab($event, tab.id)">
                  <component :is="icons[tab.kind]" class="size-4 panel-tab-icon" aria-hidden="true" />
                  <span class="panel-tab-title">{{ tab.title }}</span>
                  <span v-if="tab.dirty" class="tab-dirty" aria-label="未保存">●</span>
                </Button>
                <span v-if="tab.pinned" class="tab-pinned-icon" role="img" aria-label="已固定标签" title="批量关闭时保留">
                  <Pin class="size-4" aria-hidden="true" />
                </span>
                <Tooltip>
                  <TooltipTrigger as-child>
                    <Button class="tab-close" type="button" variant="ghost" size="icon-sm" :aria-label="`关闭 ${tab.title}`" @click.stop="panels.close(tab.id)">
                      <X class="size-4" aria-hidden="true" />
                    </Button>
                  </TooltipTrigger>
                  <TooltipContent>关闭标签</TooltipContent>
                </Tooltip>
              </div>
            </ContextMenuTrigger>
            <ContextMenuContent class="tab-context-menu import-modern" aria-label="标签页菜单" :collision-padding="16">
              <ContextMenuItem @select="panels.close(tab.id)">关闭本页</ContextMenuItem>
              <ContextMenuItem @select="panels.closeGroup(group.id, 'others', tab.id)">关闭除本页以外其他标签页</ContextMenuItem>
              <ContextMenuItem @select="panels.closeGroup(group.id, 'all', tab.id)">关闭所有标签页</ContextMenuItem>
              <ContextMenuSeparator />
              <ContextMenuCheckboxItem :model-value="tab.pinned" @select="panels.togglePin(tab.id)">固定标签页</ContextMenuCheckboxItem>
            </ContextMenuContent>
          </ContextMenu>
        </nav>
        <Tooltip>
          <TooltipTrigger as-child>
            <Button class="new-tab-button" variant="ghost" size="icon-sm" type="button" aria-label="新建标签页" @click="panels.openNewTab(group.id)">
              <Plus class="size-4" aria-hidden="true" />
            </Button>
          </TooltipTrigger>
          <TooltipContent>新建标签页</TooltipContent>
        </Tooltip>
        <Tooltip v-if="groups(panels.layout.root)[0]?.id === group.id">
          <TooltipTrigger as-child>
            <Button class="dock-collapse" variant="ghost" size="icon-sm" type="button" aria-label="收起工作区" @click="panels.toggleDock">
              <PanelRightClose class="size-4" aria-hidden="true" />
            </Button>
          </TooltipTrigger>
          <TooltipContent>收起工作区</TooltipContent>
        </Tooltip>
      </div>
    </TooltipProvider>
    <div v-if="active" :id="`tab-content-${group.id}`" class="panel-group-content" role="tabpanel" :aria-labelledby="`tab-button-${active.id}`"><PanelRenderer :key="active.id" :tab="active" /></div>
    <p v-if="panels.openError && panels.activeGroupId === group.id" class="panel-open-error" role="alert">{{ panels.openError }}</p>
    <div v-if="panels.dropGroupId === group.id && panels.drag?.kind === 'tab'" class="drop-zones import-modern">
      <Button v-for="(label, zone) in { top: '上', left: '左', center: '加入', right: '右', bottom: '下' }"
        :key="zone" :class="zone" variant="outline" class="drop-zone" @drop.stop.prevent="drop(zone)">{{ label }}</Button>
    </div>
    <div v-if="panels.dropGroupId === group.id && panels.drag?.kind === 'document' && !panels.dropTabId" class="document-drop-overlay"><span>{{ panels.drag.docIds ? `在此分栏打开 ${panels.drag.docIds.length} 部文献` : '在此分栏打开文献' }}</span></div>
  </section>
</template>

<style scoped>
.drop-zones .drop-zone {
  height: 100%;
  border: 1px dashed var(--primary);
  border-radius: var(--radius-control);
  background: var(--card);
  color: var(--primary-hover);
}
</style>
