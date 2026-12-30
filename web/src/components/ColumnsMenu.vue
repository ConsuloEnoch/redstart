<script setup lang="ts">
import { ArrowDown, ArrowUp, RotateCcw } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { columns } from '../domain/catalogue'
import { useWorkbenchStore } from '../stores/workbench'

defineEmits<{ close: [] }>()
const store = useWorkbenchStore()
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
    class="search-modern columns-menu flex flex-col"
    :show-close-button="false"
    @keydown.esc.capture.stop.prevent="$emit('close')"
  >
    <DialogHeader>
      <DialogTitle>列设置</DialogTitle>
      <DialogDescription>勾选要显示的列，使用箭头调整顺序。可在表头拖动分隔线调整宽度。</DialogDescription>
    </DialogHeader>
    <div class="column-list min-h-0 overflow-y-auto">
      <div
        v-for="(key, index) in store.preferences.columnOrder"
        :key="key"
        class="column-option flex min-h-12 items-center justify-between gap-4 border-b border-border px-2"
      >
        <label class="flex items-center gap-2 text-sm">
          <Checkbox
            :model-value="!store.preferences.hiddenColumns.includes(key)"
            :disabled="key === 'checked' || key === 'title'"
            @update:model-value="store.toggleColumn(key)"
          />
          {{ columns.find(column => column.key === key)?.label }}
        </label>
        <div class="flex gap-2">
          <Tooltip v-for="move in moves" :key="move.offset">
            <TooltipTrigger as-child>
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                :disabled="index + move.offset < 0 || index + move.offset >= store.preferences.columnOrder.length"
                :aria-label="move.label + columns.find(column => column.key === key)?.label"
                @click="store.moveColumn(key, move.offset)"
              ><component :is="move.icon" class="size-4" aria-hidden="true" /></Button>
            </TooltipTrigger>
            <TooltipContent>{{ move.label }}</TooltipContent>
          </Tooltip>
        </div>
      </div>
      <label
        v-for="field in store.customFields.filter(f => f.active)"
        :key="field.id"
        class="column-option flex min-h-12 items-center gap-2 border-b border-border px-2 text-sm wrap-anywhere"
      >
        <Checkbox :model-value="!store.hiddenCustom.includes(field.id)" @update:model-value="store.toggleCustom(field.id)" />
        {{ field.name }}
      </label>
    </div>
    <DialogFooter>
      <Button type="button" variant="outline" @click="reset"><RotateCcw class="size-4" aria-hidden="true" />恢复默认</Button>
      <Button type="button" aria-label="关闭列设置" @click="$emit('close')">完成</Button>
    </DialogFooter>
  </DialogContent>
</template>
