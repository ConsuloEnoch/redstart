<script setup lang="ts">
import { ChevronDown, Plus, Search, SlidersHorizontal, X } from '@lucide/vue'
import { computed, ref } from 'vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { fieldLabels, operatorLabels } from '../domain/catalogue'
import { useWorkbenchStore } from '../stores/workbench'
import AppliedFilters from './AppliedFilters.vue'
import CatalogueFilters from './CatalogueFilters.vue'
import { useCatalogueOverlay } from './useCatalogueOverlay'
import type { Condition, FieldKey, Junction, Operator } from '../domain/catalogue'

const store = useWorkbenchStore()
defineProps<{ compact?: boolean }>()
const optionsOpen = ref(false)
const overlay = useCatalogueOverlay()
const operators = ['contains', 'eq', 'prefix', 'not'] as const
const rows = computed<Condition[]>(() => [
  {
    id: 'keyword',
    field: store.draft.keywordField ?? 'fulltext',
    op: store.draft.keywordOp ?? 'contains',
    value: store.draft.keyword,
  },
  ...store.draft.conditions,
])

function addCondition() {
  store.draft.conditions.push({ id: crypto.randomUUID(), junction: 'AND', field: 'fulltext', op: 'contains', value: '' })
}

function removeCondition(id: string) {
  store.draft.conditions = store.draft.conditions.filter(row => row.id !== id)
}

function update(row: Condition, patch: Partial<Condition>) {
  if (row.id !== 'keyword') {
    Object.assign(row, patch)
    return
  }
  if (patch.value !== undefined) store.draft.keyword = patch.value
  if (patch.field) store.draft.keywordField = patch.field
  if (patch.op) store.draft.keywordOp = patch.op
}

function invalid(row: Condition) {
  return store.validationField === (row.id === 'keyword' ? 'keyword' : 'condition-' + row.id)
}
</script>

<template>
  <TooltipProvider>
    <form class="search-builder grid min-w-0 gap-4" aria-label="条件检索" @submit.prevent="store.applyDraft">
      <div
        v-for="(row, index) in rows"
        :key="row.id"
        class="query-row grid min-w-0 items-center gap-2"
        :class="index ? 'condition-query' : ['primary-query', { 'quick-query': compact && !optionsOpen }]"
      >
        <Select
          v-if="index"
          :model-value="row.junction || 'AND'"
          @update:open="overlay(row.id + '-join', $event)"
          @update:model-value="update(row, { junction: $event as Junction })"
        >
          <SelectTrigger class="query-junction w-full" :aria-label="'第 ' + (index + 1) + ' 行条件关系'">
            <SelectValue />
          </SelectTrigger>
          <SelectContent class="search-modern">
            <SelectItem v-for="join in ['AND', 'OR', 'NOT']" :key="join" :value="join">{{ join }}</SelectItem>
          </SelectContent>
        </Select>
        <Select
          v-if="index || !compact || optionsOpen"
          :model-value="row.field"
          @update:open="overlay(row.id + '-field', $event)"
          @update:model-value="update(row, { field: $event as FieldKey })"
        >
          <SelectTrigger
            class="query-field w-full"
            :aria-label="index ? '第 ' + (index + 1) + ' 行字段' : '主检索字段'"
          >
            <SelectValue />
          </SelectTrigger>
          <SelectContent class="search-modern">
            <SelectItem v-for="(label, key) in fieldLabels" :key="key" :value="key">{{ label }}</SelectItem>
          </SelectContent>
        </Select>
        <Input
          class="query-input"
          :model-value="row.value"
          :aria-label="index ? '第 ' + (index + 1) + ' 行' + fieldLabels[row.field] + '关键词' : '全文检索式'"
          placeholder="输入关键词"
          :aria-invalid="invalid(row)"
          :aria-describedby="invalid(row) ? 'search-validation-error' : undefined"
          @update:model-value="update(row, { value: String($event) })"
        />
        <Select
          v-if="index || !compact || optionsOpen"
          :model-value="row.op"
          @update:open="overlay(row.id + '-op', $event)"
          @update:model-value="update(row, { op: $event as Operator })"
        >
          <SelectTrigger
            class="query-operator w-full"
            :aria-label="index ? '第 ' + (index + 1) + ' 行匹配方式' : '主检索匹配方式'"
          >
            <SelectValue />
          </SelectTrigger>
          <SelectContent class="search-modern">
            <SelectItem v-for="op in operators" :key="op" :value="op">{{ operatorLabels[op] }}</SelectItem>
          </SelectContent>
        </Select>
        <Button v-if="!index" class="search-submit" type="submit" :aria-busy="store.loading">
          <Search class="size-4" aria-hidden="true" />
          {{ store.loading ? '查询中…' : '检索' }}
        </Button>
        <Tooltip v-else>
          <TooltipTrigger as-child>
            <Button
              class="remove-condition"
              type="button"
              variant="ghost"
              size="icon"
              :aria-label="'移除第 ' + (index + 1) + ' 行条件'"
              @click="removeCondition(row.id)"
            ><X class="size-4" aria-hidden="true" /></Button>
          </TooltipTrigger>
          <TooltipContent>移除本行条件</TooltipContent>
        </Tooltip>
      </div>
      <div v-if="compact" class="flex min-w-0 flex-wrap items-center justify-between gap-2">
        <Button
          type="button" size="sm" variant="ghost" aria-label="检索选项"
          :aria-expanded="optionsOpen" aria-controls="query-tools" @click="optionsOpen = !optionsOpen"
        >
          {{ optionsOpen ? '收起选项' : fieldLabels[rows[0].field] + ' · ' + operatorLabels[rows[0].op] }}
          <ChevronDown class="size-4" :class="{ 'rotate-180': optionsOpen }" aria-hidden="true" />
        </Button>
        <span v-if="store.draftDirty" class="draft-inline text-xs text-muted-foreground">条件已修改，尚未应用</span>
        <AppliedFilters v-if="store.scopeIds === null && !store.appliedChips.length" />
      </div>
      <div v-show="!compact || optionsOpen" id="query-tools" class="query-tools flex min-w-0 flex-wrap items-center gap-2">
        <Button class="add-condition" type="button" size="sm" variant="outline" @click="addCondition">
          <Plus class="size-4" aria-hidden="true" />添加条件
        </Button>
        <Button
          class="filter-toggle"
          type="button"
          size="sm"
          :variant="store.advancedOpen ? 'secondary' : 'outline'"
          :aria-expanded="store.advancedOpen"
          @click="store.advancedOpen = !store.advancedOpen"
        ><SlidersHorizontal class="size-4" aria-hidden="true" />其他筛选</Button>
        <label class="flex min-w-0 flex-wrap items-center gap-2 text-sm text-muted-foreground">
          匹配范围
          <Select
            :model-value="store.draft.matchUnit || 'page'"
            @update:open="overlay('unit', $event)"
            @update:model-value="store.draft.matchUnit = $event as 'page' | 'paragraph'"
          >
            <SelectTrigger size="sm" class="w-24" aria-label="全文匹配范围"><SelectValue /></SelectTrigger>
            <SelectContent class="search-modern">
              <SelectItem value="page">同页</SelectItem>
              <SelectItem value="paragraph">同段落</SelectItem>
            </SelectContent>
          </Select>
        </label>
        <slot name="version" />
        <Button
          v-if="store.appliedChips.length || store.draftDirty"
          class="clear-query"
          type="button"
          variant="ghost"
          size="sm"
          @click="store.resetQuery"
        >清空条件</Button>
        <span v-if="!compact && store.draftDirty" class="draft-inline text-xs text-muted-foreground">条件已修改，尚未应用</span>
        <AppliedFilters v-if="!compact && store.scopeIds === null && !store.appliedChips.length" class="ml-auto" />
      </div>
      <CatalogueFilters
        v-if="store.advancedOpen"
        :filters="store.draft"
        @change="Object.assign(store.draft, $event)"
      />
      <p v-if="store.validationError" id="search-validation-error" role="alert" class="text-sm text-destructive">
        {{ store.validationError }}
      </p>
    </form>
  </TooltipProvider>
</template>

<style scoped>
.search-builder { container: search-form / inline-size; }
.query-row { grid-template-columns: minmax(0, 1fr); }
@container catalogue (width < 480px) {
  .search-builder { gap: 8px; }
}
@container search-form (min-width: 176px) and (max-width: 359px) {
  .primary-query { grid-template-columns: 88px minmax(0, 1fr); }
  .primary-query [data-slot="select-trigger"], .query-input, .search-submit { padding-inline: 8px; }
}
@container search-form (min-width: 360px) and (max-width: 543px) {
  .query-row { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .primary-query { grid-template-columns: 128px minmax(0, 1fr); }
  .condition-query .query-input { grid-column: 1 / -1; }
  .remove-condition { justify-self: end; }
}
@container search-form (min-width: 544px) {
  .primary-query { grid-template-columns: 120px minmax(0, 1fr) 128px 112px; }
  .condition-query { grid-template-columns: 96px 120px minmax(0, 1fr) 128px 40px; }
}
.primary-query.quick-query { grid-template-columns: minmax(0, 1fr) auto; }
.quick-query .search-submit, .quick-query .query-input { padding-inline: 8px; }
@container search-form (width < 224px) {
  .quick-query .search-submit svg { display: none; }
}
</style>
