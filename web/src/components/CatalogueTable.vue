<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import { ArrowDown, ArrowUp, GripVertical } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { ContextMenu, ContextMenuContent, ContextMenuTrigger } from '@/components/ui/context-menu'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { useCatalogueOverlay } from './useCatalogueOverlay'
import { resizeWithKeys, useHorizontalResize } from './useHorizontalResize'
import StatusDot from './StatusDot.vue'
import CatalogueHitPages from './CatalogueHitPages.vue'
import { queryTextTerms, vectorCoverageState, vectorCoverageDescription, type ColumnDefinition, type DemoDocument } from '../domain/catalogue'
import { useWorkbenchStore } from '../stores/workbench'
import { beginDocumentDrag, endWorkspaceDrag } from '../workspaceDrag'
import type { EditionHit } from '../catalogueAdmin'

const emit = defineEmits<{ expand: [id: number]; openHit: [id: number, page: number]; edition: [doc: DemoDocument, hit: EditionHit]; context: [event: MouseEvent, doc: DemoDocument] }>()
const store = useWorkbenchStore()
const occurrencePlaceholder = computed(() => {
  switch (store.statisticsState) {
    case 'limited': return '未统计'
    case 'running': return '统计中'
    case 'error': return '待重试'
    case 'paused': return '未完成'
    default: return '—'
  }
})
const table = ref<InstanceType<typeof Table>>()
const scrollHost = computed(() => table.value?.scrollHost)
const columnDrag = useHorizontalResize()
watch([() => store.pageIndex, () => store.pageSize, () => store.queryRevision], () => {
  if (scrollHost.value) scrollHost.value.scrollTop = 0
}, { flush: 'post' })
watch(() => store.loading, loading => {
  if (loading) columnDrag.cancel()
})
const overlay = useCatalogueOverlay()
const target = shallowRef<{ doc: DemoDocument; row: HTMLElement }>()
const numeric = new Set(['year', 'pages', 'hits', 'occurrences', 'id'])

function rowMenu(event: MouseEvent, doc: DemoDocument) {
  if (!(event.currentTarget instanceof HTMLElement)) return
  target.value = { doc: { ...doc }, row: event.currentTarget }
  emit('context', event, target.value.doc)
}
const tableWidth = computed(() => store.visibleColumns.reduce((sum, column) => sum + (store.preferences.columnWidths[column.key] ?? column.width), 0))
const terms = computed(() => queryTextTerms(store.applied))
function snippetSegments(text: string) {
  const normalized = text.toLocaleLowerCase('zh-CN')
  const term = terms.value.find(item => normalized.includes(item))
  if (!term) return [{ text, hit: false }]
  const start = normalized.indexOf(term)
  const end = start + term.length
  return [
    { text: text.slice(0, start), hit: false },
    { text: text.slice(start, end), hit: true },
    { text: text.slice(end), hit: false },
  ]
}

function cellText(doc: DemoDocument, column: ColumnDefinition) {
  if (column.key.startsWith('custom.')) return doc.customValues?.[column.key.slice(7)]?.display ?? ''
  if (column.key === 'ocr' && doc.entryOrigin === 'manual' && !doc.pages) return '仅题录'
  if (column.key === 'ocr') return doc.pages > 0 && doc.ocrDone === doc.pages ? '已完成' : '未完成'
  if (column.key === 'vector') return vectorCoverageState(doc).label
  if (column.key === 'year') return doc.year === null ? '不详' : String(doc.year)
  if (column.key === 'itemTime') return doc.itemTime?.rawText || '未标注'
  return String(doc[column.key as keyof DemoDocument] ?? '')
}
function itemTimeTitle(doc: DemoDocument) {
  const t = doc.itemTime
  if (!t) return '未标注条目时间（右键“编辑题录”设置）'
  const cal = t.calendar === 'gregorian' ? '公历' : t.calendar === 'lunar' ? '阴历（仅年区间）' : '未明历法（仅年区间）'
  const span = t.startIso === t.endIso ? t.startIso : `${t.startIso} – ${t.endIso}`
  return `${t.rawText}（${span}，${cal}）`
}
function keydown(event: KeyboardEvent, doc: DemoDocument, row: number) {
  if (store.loading || event.target !== event.currentTarget) return
  if (event.key === ' ') { event.preventDefault(); store.toggleChecked(doc.id, row, event.shiftKey) }
  else if (event.key === 'Enter') { event.preventDefault(); emit('expand', doc.id) }
  else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault(); const next = Math.max(0, Math.min(store.pageRows.length - 1, row + (event.key === 'ArrowDown' ? 1 : -1)))
    const id = store.pageRows[next].id
    store.activate(id)
    void nextTick(() => scrollHost.value?.querySelector<HTMLElement>(`[data-row-id="${id}"]`)?.focus())
  }
}
function revealRow(event: FocusEvent) {
  const host = scrollHost.value
  const row = event.target instanceof Element ? event.target.closest('tr[data-row-id]') : null
  const header = host?.querySelector('thead th')
  if (!row || !host || !header) return
  const overlap = header.getBoundingClientRect().bottom - row.getBoundingClientRect().top
  if (overlap > 0) host.scrollTop -= Math.ceil(overlap)
}
function columnWidth(column: ColumnDefinition) {
  return store.preferences.columnWidths[column.key] ?? column.width
}
function startResize(event: PointerEvent, column: ColumnDefinition) {
  const width = columnWidth(column)
  columnDrag.start(event, delta => store.updateColumnWidth(column.key, width + delta))
}
function dragDocument(event: DragEvent, doc: DemoDocument) {
  if ((event.target as Element).closest('input,button,select,.resize-handle')) { event.preventDefault(); return }
  const ids = store.checkedIds.has(doc.id) && store.selectedCount > 1 ? [...store.checkedIds] : undefined
  beginDocumentDrag(event, doc.id, doc.title, 1, ids)
}
defineExpose({ getScroll: () => ({ top: scrollHost.value?.scrollTop ?? 0, left: scrollHost.value?.scrollLeft ?? 0 }),
  setScroll: (value: { top: number; left: number }) => { if (scrollHost.value) { scrollHost.value.scrollTop = value.top; scrollHost.value.scrollLeft = value.left } } })
</script>

<template>
  <ContextMenu @update:open="overlay('row', $event)">
    <Table
      ref="table"
      class="catalogue-data table-fixed border-separate border-spacing-0"
      :table-style="{ minWidth: tableWidth + 'px' }"
      :container-attrs="{
        class: ['table-wrap web1-table min-h-0 flex-1', { 'catalogue-loading': store.loading }],
        'aria-busy': store.loading,
        inert: store.loading,
        'data-testid': 'catalogue-scroll',
      }"
    >
      <colgroup>
        <col
          v-for="column in store.visibleColumns"
          :key="column.key"
          :style="{ width: columnWidth(column) + 'px' }"
        />
      </colgroup>
      <TableHeader>
        <TableRow>
          <TableHead
            v-for="column in store.visibleColumns"
            :key="column.key"
            class="sticky top-0 z-10 border-b border-border bg-muted pl-2 pr-4"
            :aria-sort="column.sortKey && store.preferences.sortKey === column.sortKey ? store.preferences.descending ? 'descending' : 'ascending' : undefined"
            :class="{ 'check-col text-center': column.key === 'checked', sortable: column.sortKey, 'text-right': numeric.has(column.key) }"
          >
            <Checkbox
              v-if="column.key === 'checked'"
              aria-label="选择当前页"
              :model-value="store.pageCheckState === 'some' ? 'indeterminate' : store.pageCheckState === 'all'"
              @update:model-value="store.togglePage()"
            />
            <Button
              v-else-if="column.sortKey"
              type="button"
              variant="ghost"
              size="sm"
              class="sort-column max-w-full px-0"
              :title="column.label"
              :disabled="store.loading || (column.sortKey === 'occurrences' && store.statisticsState === 'limited')"
              @click="store.sortBy(column.sortKey)"
            >
              <span class="truncate">{{ column.label }}</span>
              <component
                :is="store.preferences.descending ? ArrowDown : ArrowUp"
                v-if="store.preferences.sortKey === column.sortKey"
                class="size-4"
                aria-hidden="true"
              />
            </Button>
            <span v-else>{{ column.label }}</span>
            <span
              v-if="column.key !== 'checked'"
              class="resize-handle"
              role="separator"
              tabindex="0"
              aria-orientation="vertical"
              :aria-label="'调整' + column.label + '列宽'"
              :aria-valuenow="columnWidth(column)"
              :aria-valuemin="column.minWidth"
              :aria-valuemax="600"
              :aria-valuetext="columnWidth(column) + ' 像素'"
              :title="'拖动调整' + column.label + '列宽'"
              @pointerdown="startResize($event, column)"
              @keydown="resizeWithKeys($event, columnWidth(column), column.minWidth, 600, 1, width => store.updateColumnWidth(column.key, width))"
            ><GripVertical class="size-4" aria-hidden="true" /></span>
          </TableHead>
        </TableRow>
      </TableHeader>
      <!-- One anchor per menu. Concurrent row anchors compete when the target changes. -->
      <ContextMenuTrigger as-child>
        <TableBody @contextmenu.self.prevent @focusin="revealRow">
          <TableRow
            v-for="(doc, row) in store.pageRows"
            :key="doc.id"
            :data-row-id="doc.id"
            tabindex="0"
            draggable="true"
            :class="{ current: store.activeId === doc.id, checked: store.checkedIds.has(doc.id) }"
            @dragstart="dragDocument($event, doc)"
            @dragend="endWorkspaceDrag"
            @click="store.activate(doc.id)"
            @dblclick="emit('expand', doc.id)"
            @contextmenu.capture="rowMenu($event, doc)"
            @keydown="keydown($event, doc, row)"
          >
            <TableCell
              v-for="column in store.visibleColumns"
              :key="column.key"
              class="min-w-0 overflow-hidden border-b border-border px-2"
              :style="store.resultTextStyle"
              :class="{
                'check-col text-center': column.key === 'checked',
                'title-cell': column.key === 'title',
                'text-right tabular-nums': numeric.has(column.key),
              }"
            >
              <Checkbox
                v-if="column.key === 'checked'"
                :model-value="store.checkedIds.has(doc.id)"
                :aria-label="'选择 ' + doc.title"
                @click.stop="store.toggleChecked(doc.id, row, $event.shiftKey)"
                @dblclick.stop
              />
              <template v-else-if="column.key === 'title'">
                <strong class="block truncate font-medium" :title="doc.title">{{ doc.title }}</strong>
                <small class="block truncate text-xs text-muted-foreground" :title="'文献 #' + doc.id + (doc.type ? ' · ' + doc.type : '')">
                  #{{ String(doc.id).padStart(4, '0') }}<template v-if="doc.type"> · {{ doc.type }}</template>
                </small>
              </template>
              <strong v-else-if="column.key === 'hits'" class="hit-total text-info">
                {{ doc.highestPages ?? store.hitMap.get(doc.id)?.length ?? 0 }}
              </strong>
              <strong v-else-if="column.key === 'occurrences'" class="occurrence-total" :title="store.occurrenceDescription(doc.id)">
                {{ store.occurrenceCount(doc.id) ?? occurrencePlaceholder }}
              </strong>
              <div v-else-if="column.key === 'hitPages' && doc.versionHits?.length" class="hit-pages flex gap-2 overflow-x-scroll" role="group" aria-label="分版命中">
                <Button
                  v-for="hit in doc.versionHits"
                  :key="hit.version"
                  type="button"
                  size="sm"
                  variant="secondary"
                  @click.stop="emit('edition', doc, hit)"
                  @dblclick.stop
                >{{ hit.name }} · {{ hit.hitPages }} 页 · {{ hit.count }} 次</Button>
              </div>
              <CatalogueHitPages
                v-else-if="column.key === 'hitPages'"
                :key="store.queryRevision"
                :hits="store.hitMap.get(doc.id) || []"
                @open="emit('openHit', doc.id, $event)"
              />
              <span v-else-if="column.key === 'hitSnippet'" class="hit-snippet line-clamp-2 break-words">
                <template v-if="store.hitPreviews.get(doc.id)?.[0]">{{ doc.versionHits?.[0]?.name ?? '扫描' }} {{ store.hitPreviews.get(doc.id)![0].pageNo }}：</template>
                <template
                  v-for="(segment, index) in (store.real ? store.hitPreviews.get(doc.id)?.[0]?.segments || [] : snippetSegments(store.hitPreviews.get(doc.id)?.[0]?.snippet || ''))"
                  :key="index"
                ><mark v-if="segment.hit" class="bg-search-hit text-search-hit-foreground">{{ segment.text }}</mark><template v-else>{{ segment.text }}</template></template>
              </span>
              <StatusDot v-else-if="column.key === 'ocr'" :tone="doc.pages > 0 && doc.ocrDone === doc.pages ? 'ok' : 'muted'" :label="cellText(doc, column)" />
              <span v-else-if="column.key === 'vector'" class="vector-coverage" :title="vectorCoverageDescription(doc)">
                <StatusDot :tone="vectorCoverageState(doc).tone" :label="cellText(doc, column)" />
                <small v-if="doc.vectorEligible !== undefined && doc.vectorEligible > 0" class="block text-xs text-muted-foreground">
                  {{ doc.vectorDone }} / {{ doc.vectorEligible }} 正文页
                </small>
              </span>
              <span v-else-if="column.key === 'tag'" class="tag inline-block max-w-full truncate rounded-full bg-muted px-2 align-middle text-xs leading-6 text-muted-foreground" :title="doc.tag">{{ doc.tag }}</span>
              <span v-else-if="column.key === 'itemTime'" class="cell-text block truncate" :class="{ 'text-muted-foreground': !doc.itemTime }" :title="itemTimeTitle(doc)">{{ cellText(doc, column) }}</span>
              <span v-else class="cell-text block truncate" :title="cellText(doc, column)">{{ cellText(doc, column) }}</span>
            </TableCell>
          </TableRow>
        </TableBody>
      </ContextMenuTrigger>
    </Table>
    <ContextMenuContent v-if="target" aria-label="文献操作" class="search-modern min-w-48">
      <slot name="actions" :doc="target.doc" :row="target.row" />
    </ContextMenuContent>
  </ContextMenu>
</template>

<style scoped>
.resize-handle {
  position: absolute;
  right: 0;
  top: 8px;
  display: grid;
  place-content: center;
  width: 16px;
  height: 32px;
  cursor: col-resize;
  touch-action: none;
  color: var(--input);
}
.resize-handle:is(:hover, :focus-visible) { color: var(--ring); background: var(--info-soft); }
.catalogue-data tr[data-row-id]:focus-visible { outline-offset: -2px; }
@container catalogue (width < 360px) {
  .title-cell > strong, .title-cell > small { max-width: calc(100cqi - 88px); }
}
.current { background: var(--info-soft); }
.checked {
  background: var(--accent);
  --success: var(--success-on-accent);
}
.current > :first-child { box-shadow: inset 3px 0 var(--primary); }
.hit-pages { scrollbar-width: thin; }
</style>
