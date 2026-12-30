<script setup lang="ts">
import { computed } from 'vue'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { useWorkbenchStore } from '../stores/workbench'
import { vectorTextFields, vectorTextKeys } from '../stores/vectorSearch'
import { useCatalogueOverlay } from './useCatalogueOverlay'
import type { VectorFilters } from '../../electron/contracts'

// Both search modes expose the same bibliographic fields. Each parent retains
// ownership of its draft, submission rules and scope.
const props = defineProps<{ filters: Partial<VectorFilters>; vector?: boolean }>()
const emit = defineEmits<{ change: [patch: Partial<VectorFilters>, options?: { debounce?: boolean }] }>()
const store = useWorkbenchStore()
const overlay = useCatalogueOverlay()
const choices = computed(() => [
  { key: 'docType', label: '类型', items: store.typeOptions },
  { key: 'tag', label: '标签', items: store.tagOptions },
] as const)

function choicesFor(values: string[], current = '') {
  return [...new Set([...values, current].filter(Boolean))]
}
</script>

<template>
  <section
    class="catalogue-filters grid min-w-0 items-start gap-4 border-t border-border pt-4"
    :aria-label="vector ? '向量模式筛选条件' : '其他筛选'"
  >
    <template v-if="vector">
      <label v-for="key in vectorTextKeys" :key="key" class="grid min-w-0 gap-2 text-sm leading-6">
        {{ vectorTextFields[key] }}
        <Input
          :aria-label="vectorTextFields[key]"
          placeholder="包含"
          maxlength="500"
          :model-value="filters[key] ?? ''"
          @update:model-value="emit('change', { [key]: String($event) }, { debounce: true })"
        />
      </label>
    </template>
    <label v-for="field in choices" :key="field.key" class="grid min-w-0 gap-2 text-sm leading-6">
      {{ field.label }}
      <Select
        :model-value="filters[field.key] || 0"
        @update:open="overlay(field.key, $event)"
        @update:model-value="emit('change', { [field.key]: $event === 0 ? '' : String($event) })"
      >
        <SelectTrigger class="w-full min-w-0" :aria-label="field.label">
          <SelectValue class="truncate" />
        </SelectTrigger>
        <SelectContent class="search-modern max-w-[min(24rem,calc(100vw-2rem))]">
          <SelectItem :value="0">不限</SelectItem>
          <SelectItem
            v-for="option in choicesFor(field.items, filters[field.key])"
            :key="option"
            :value="option"
            class="break-all"
          >{{ option }}</SelectItem>
        </SelectContent>
      </Select>
    </label>
    <label class="grid min-w-0 gap-2 text-sm leading-6">
      ISBN
      <Input
        aria-label="ISBN"
        placeholder="不限"
        :model-value="filters.isbn"
        @update:model-value="emit('change', { isbn: String($event) }, vector ? { debounce: true } : undefined)"
      />
    </label>
    <div class="year-group grid min-w-0 gap-2" role="group" aria-label="出版年">
      <span class="text-sm leading-6">出版年</span>
      <div class="year-pair grid gap-2">
        <Input
          aria-label="出版年起"
          inputmode="numeric"
          placeholder="起年"
          :disabled="vector && filters.unknownYearOnly"
          :model-value="filters.pubFrom"
          @update:model-value="emit('change', { pubFrom: String($event) }, vector ? { debounce: true } : undefined)"
        />
        <Input
          aria-label="出版年止"
          inputmode="numeric"
          placeholder="止年"
          :disabled="vector && filters.unknownYearOnly"
          :model-value="filters.pubTo"
          @update:model-value="emit('change', { pubTo: String($event) }, vector ? { debounce: true } : undefined)"
        />
      </div>
      <label v-if="vector" class="flex items-center gap-2 text-xs leading-6 text-muted-foreground">
        <Checkbox
          :model-value="filters.unknownYearOnly"
          @update:model-value="emit('change', { unknownYearOnly: $event === true })"
        />
        仅出版年不详
      </label>
    </div>
    <div class="year-group grid min-w-0 gap-2" role="group" aria-label="条目时间">
      <span class="text-sm leading-6">条目时间</span>
      <div class="year-pair grid gap-2">
        <Input
          aria-label="条目时间起"
          placeholder="如 1936 或 1936-03"
          :model-value="filters.itemTimeFrom ?? ''"
          @update:model-value="emit('change', { itemTimeFrom: String($event) }, vector ? { debounce: true } : undefined)"
        />
        <Input
          aria-label="条目时间止"
          placeholder="如 1938 或 1938-12"
          :model-value="filters.itemTimeTo ?? ''"
          @update:model-value="emit('change', { itemTimeTo: String($event) }, vector ? { debounce: true } : undefined)"
        />
      </div>
    </div>
    <div class="year-group grid min-w-0 gap-2" role="group" aria-label="页面记载年代">
      <span class="text-sm leading-6">页面记载年代</span>
      <div class="year-pair grid gap-2">
        <Input
          aria-label="年代起"
          inputmode="numeric"
          placeholder="起年"
          :model-value="filters.timeFrom"
          @update:model-value="emit('change', { timeFrom: String($event) }, vector ? { debounce: true } : undefined)"
        />
        <Input
          aria-label="年代止"
          inputmode="numeric"
          placeholder="止年"
          :model-value="filters.timeTo"
          @update:model-value="emit('change', { timeTo: String($event) }, vector ? { debounce: true } : undefined)"
        />
      </div>
      <label class="flex items-center gap-2 text-xs leading-6 text-muted-foreground">
        <Checkbox
          :model-value="filters.confirmedOnly"
          @update:model-value="emit('change', { confirmedOnly: $event === true })"
        />
        仅已确认时间标注
      </label>
    </div>
  </section>
</template>

<style scoped>
.catalogue-filters { grid-template-columns: minmax(0, 1fr); }
.year-group { container-type: inline-size; }
.year-pair { grid-template-columns: minmax(0, 1fr); }
@container (min-width: 184px) {
  .year-pair { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container search-form (min-width: 640px) {
  .catalogue-filters { grid-template-columns: repeat(6, minmax(0, 1fr)); }
  .catalogue-filters > label { grid-column: span 2; }
  .year-group { grid-column: span 3; }
}
@container search-form (min-width: 960px) {
  .catalogue-filters { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .catalogue-filters > label, .year-group { grid-column: auto; }
}
</style>
