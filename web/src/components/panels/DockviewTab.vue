<script setup lang="ts">
import { computed, onBeforeUnmount } from 'vue'
import type { DockviewPanelApi } from 'dockview-vue'
import {
  BookOpenText,
  CircleHelp,
  Copy,
  FileImage,
  ListTree,
  Pin,
  PinOff,
  SquarePlus,
  X,
} from '@lucide/vue'
import { Button } from '../ui/button'
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
  ContextMenuTrigger,
} from '../ui/context-menu'
import { Tooltip, TooltipContent, TooltipTrigger } from '../ui/tooltip'
import { usePanelStore } from '../../stores/panels'
import { suppressNativeViews } from '../../nativeViews'

const props = defineProps<{ api: DockviewPanelApi }>()
const panels = usePanelStore()
const tab = computed(() =>
  panels.allTabs.find((item) => item.id === props.api.id),
)
const icon = computed(
  () =>
    ({
      document: BookOpenText,
      source: FileImage,
      diff: BookOpenText,
      taskLog: ListTree,
      help: CircleHelp,
      start: SquarePlus,
    })[tab.value?.kind ?? 'start'],
)
const reason = `dockview-menu:${props.api.id}`
function middle(event: MouseEvent) {
  if (event.button === 1) {
    event.preventDefault()
    event.stopPropagation()
    void panels.requestClose(props.api.id)
  }
}
onBeforeUnmount(() => suppressNativeViews(false, reason))
</script>

<template>
  <ContextMenu @update:open="suppressNativeViews($event, reason)">
    <ContextMenuTrigger as-child>
      <div
        v-if="tab"
        class="reader-dock-tab panel-tab import-modern"
        :class="{ preview: tab.preview }"
        :data-pinned="tab.pinned"
        :data-tab-id="tab.id"
        :title="tab.title"
        @dblclick="panels.promote(tab.id)"
        @mousedown="middle"
        @auxclick.prevent.stop
        @keydown.delete.prevent.stop="panels.requestClose(tab.id)"
      >
        <component :is="icon" class="size-4" aria-hidden="true" />
        <span class="reader-dock-title"
          >{{ tab.title
          }}<span
            v-if="tab.dirty"
            class="reader-dock-dirty"
            aria-label="有未正式保存的草稿"
          >
            ·</span
          ></span
        >
        <Tooltip>
          <TooltipTrigger as-child>
            <Button
              variant="ghost"
              size="icon-sm"
              class="reader-tab-button reader-tab-pin"
              :aria-label="tab.pinned ? '取消固定标签页' : '固定标签页'"
              :aria-pressed="tab.pinned"
              @pointerdown.stop
              @mousedown.stop
              @click.stop="panels.togglePin(tab.id)"
              ><Pin class="size-4" aria-hidden="true"
            /></Button>
          </TooltipTrigger>
          <TooltipContent>{{
            tab.pinned ? '取消固定标签页' : '固定标签页'
          }}</TooltipContent>
        </Tooltip>
        <Tooltip>
          <TooltipTrigger as-child>
            <Button
              variant="ghost"
              size="icon-sm"
              class="reader-tab-button"
              :aria-label="`关闭 ${tab.title}`"
              @pointerdown.stop
              @mousedown.stop
              @click.stop="panels.requestClose(tab.id)"
              ><X class="size-4" aria-hidden="true"
            /></Button>
          </TooltipTrigger>
          <TooltipContent>关闭此标签</TooltipContent>
        </Tooltip>
      </div>
    </ContextMenuTrigger>
    <ContextMenuContent class="import-modern">
      <ContextMenuItem
        v-if="tab && ['document', 'source', 'diff'].includes(tab.kind)"
        @select="panels.copyTab(api.id)"
        ><Copy class="size-4" aria-hidden="true" />复制本标签页</ContextMenuItem
      >
      <ContextMenuItem @select="panels.requestClose(api.id)"
        ><X class="size-4" aria-hidden="true" />关闭本页</ContextMenuItem
      >
      <ContextMenuItem
        @select="panels.requestCloseGroup(api.group.id, 'others', api.id)"
        ><X class="size-4" aria-hidden="true" />关闭其他标签页</ContextMenuItem
      >
      <ContextMenuItem @select="panels.requestCloseGroup(api.group.id, 'all')"
        ><X class="size-4" aria-hidden="true" />关闭此分栏的标签页</ContextMenuItem
      >
      <ContextMenuSeparator />
      <ContextMenuItem @select="panels.togglePin(api.id)">
        <PinOff v-if="tab?.pinned" class="size-4" aria-hidden="true" />
        <Pin v-else class="size-4" aria-hidden="true" />{{
        tab?.pinned ? '取消固定标签页' : '固定标签页'
      }}</ContextMenuItem>
    </ContextMenuContent>
  </ContextMenu>
</template>

<style scoped>
.reader-dock-tab {
  display: flex;
  align-items: center;
  gap: 8px;
  height: 40px;
  font-size: 14px;
  line-height: 24px;
  min-width: 176px;
  max-width: clamp(176px, 100cqi - 192px, 320px);
  padding: 0 8px;
  border: 0;
  background: transparent;
}
.reader-dock-title {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
@container (width < 392px) {
  .reader-dock-tab > svg { display: none; }
  .reader-dock-tab {
    min-width: 120px;
    max-width: clamp(120px, 100cqi - 192px, 176px);
    padding-inline: 0;
  }
  /* Keep the middle of short tabs available for activation and dragging. */
  .reader-tab-pin { order: -1; }
}
.reader-dock-tab.preview .reader-dock-title {
  font-style: italic;
}
.reader-dock-tab[data-pinned="true"] {
  box-shadow: inset 0 2px var(--primary);
}
.reader-tab-button {
  flex: 0 0 32px;
}
.reader-tab-button[aria-pressed="true"] {
  color: var(--primary);
  background: var(--accent);
}
.reader-dock-dirty {
  color: var(--warning);
}
</style>
