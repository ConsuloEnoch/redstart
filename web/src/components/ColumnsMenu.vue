<script setup lang="ts">
import { computed } from 'vue'
import { ArrowDown, ArrowUp, RotateCcw } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Checkbox } from '@/components/ui/checkbox'
import { DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { columns } from '../domain/catalogue'
import { usePanelStore } from '../stores/panels'
import { useWorkbenchStore } from '../stores/workbench'

defineEmits<{ close: [] }>()
const store = useWorkbenchStore()
const panels = usePanelStore()
const definitions = new Map(columns.map(column => [column.key, column]))
const ordered = computed(() => store.preferences.columnOrder.map(key => definitions.get(key)!))
const custom = computed(() => store.customFields.filter(field => field.active))
function setWidth(event: Event, key?: string) {
  const input = event.currentTarget
  if (!(input instanceof HTMLInputElement)) return
  const requested = input.valueAsNumber
  if (Number.isFinite(requested)) {
    if (key) store.updateColumnWidth(key, requested)
    else panels.resizeDock(requested)
  }
  // Reflect clamping even when it did not change the value already in the store.
  input.value = String(key ? store.preferences.columnWidths[key] ?? definitions.get(key)?.width ?? 120 : panels.dockWidth)
}
function finishWidth(event: KeyboardEvent) {
  if (event.target instanceof HTMLInputElement) event.target.blur()
}
const moves = [
  { offset: -1, label: '上移', icon: ArrowUp },
  { offset: 1, label: '下移', icon: ArrowDown },
] as const

function reset() {
  store.resetCustomColumns()
  store.preferences.hiddenColumns = columns.filter(column => !column.defaultVisible).map(column => column.key)
  store.preferences.columnOrder = columns.map(column => column.key)
  store.preferences.columnWidths = Object.fromEntries(columns.map(column => [column.key, column.width]))
}
</script>

<template>
  <DialogContent
    class="search-modern columns-menu flex flex-col gap-2 p-4 sm:gap-4 sm:p-6"
    :show-close-button="false"
    @keydown.esc.capture.stop.prevent="$emit('close')"
  >
    <DialogHeader class="shrink-0 text-left">
      <DialogTitle>列设置</DialogTitle>
      <DialogDescription>勾选显示列，用箭头排序。宽度单位为像素。</DialogDescription>
    </DialogHeader>
    <div class="column-list min-h-0 overflow-y-auto">
      <label v-if="panels.dockOpen" class="flex min-h-12 flex-wrap items-center justify-between gap-2 border-b border-border px-2 text-sm">
        阅览工作区宽度
        <Input
          class="h-8 w-24 px-2 tabular-nums" type="number" aria-label="阅览工作区宽度"
          min="320" max="1000" :model-value="panels.dockWidth"
          @change="setWidth($event)" @keydown.enter.prevent="finishWidth"
        />
      </label>
      <div
        v-for="(column, index) in ordered"
        :key="column.key"
        class="column-option flex flex-wrap items-center justify-between gap-2 border-b border-border px-2"
        :class="column.key === 'checked' ? 'min-h-8' : 'min-h-12'"
      >
        <label class="flex items-center gap-2 text-sm">
          <Checkbox
            :model-value="!store.preferences.hiddenColumns.includes(column.key)"
            :disabled="column.key === 'checked' || column.key === 'title'"
            @update:model-value="store.toggleColumn(column.key)"
          />
          {{ column.label }}
        </label>
        <span v-if="column.key === 'checked'" class="text-xs text-muted-foreground">固定选择列</span>
        <div v-else class="flex items-center gap-2">
          <Input
            type="number"
            class="h-8 w-20 px-2 tabular-nums"
            :aria-label="column.label + '列宽'"
            :min="column.minWidth"
            max="600"
            :model-value="store.preferences.columnWidths[column.key] ?? column.width"
            @change="setWidth($event, column.key)"
            @keydown.enter.prevent="finishWidth"
          />
          <Tooltip v-for="move in moves" :key="move.offset">
            <TooltipTrigger as-child>
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                :disabled="index === 0 || index + move.offset <= 0 || index + move.offset >= ordered.length"
                :aria-label="move.label + column.label"
                @click="store.moveColumn(column.key, move.offset)"
              ><component :is="move.icon" class="size-4" aria-hidden="true" /></Button>
            </TooltipTrigger>
            <TooltipContent>{{ move.label }}</TooltipContent>
          </Tooltip>
        </div>
      </div>
      <div
        v-for="field in custom"
        :key="field.id"
        class="column-option flex min-h-12 items-center gap-2 border-b border-border px-2 text-sm wrap-anywhere"
      >
        <label class="flex min-w-0 flex-1 items-center gap-2">
          <Checkbox :model-value="!store.hiddenCustom.includes(field.id)" @update:model-value="store.toggleCustom(field.id)" />
          {{ field.name }}
        </label>
        <Input
          v-if="!store.hiddenCustom.includes(field.id)"
          type="number"
          class="h-8 w-20 px-2 tabular-nums"
          :aria-label="field.name + '列宽'"
          min="80" max="600"
          :model-value="store.preferences.columnWidths['custom.' + field.id] ?? 120"
          @change="setWidth($event, 'custom.' + field.id)"
          @keydown.enter.prevent="finishWidth"
        />
      </div>
    </div>
    <DialogFooter class="shrink-0 flex-row justify-end">
      <Button type="button" variant="outline" @click="reset"><RotateCcw class="size-4" aria-hidden="true" />恢复默认</Button>
      <Button type="button" aria-label="关闭列设置" @click="$emit('close')">完成</Button>
    </DialogFooter>
  </DialogContent>
</template>
