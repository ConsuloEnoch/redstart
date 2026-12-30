<script setup lang="ts">
import { computed, nextTick } from 'vue'
import { ChevronDown, ChevronLeft, ChevronRight, ChevronUp } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { TableCell, TableRow } from '@/components/ui/table'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import type { VectorSpanLocation } from '../../electron/contracts'
import { vectorizationNeeded } from '../domain/catalogue'
import { previewKey } from '../domain/vectorPreview'
import { usePanelStore } from '../stores/panels'
import { useVectorSearchStore } from '../stores/vectorSearch'
import { useWorkbenchStore } from '../stores/workbench'
import VectorPassageContent from './VectorPassageContent.vue'

const vector = useVectorSearchStore()
const workbench = useWorkbenchStore()
const panels = usePanelStore()
const props = defineProps<{ row: (typeof vector.rows)[number]; index: number }>()
defineEmits<{ embed: [id: number] }>()
const doc = computed(() => props.row.hit.document)
const byPassage = computed(() => vector.resultRankBy === 'passage')
const expanded = computed(() => props.row.expanded)
const current = computed(() => vector.activeRowKey === props.row.key)

function locate(span: VectorSpanLocation | undefined, newTab = false) {
  if (!span) return
  vector.activeRowKey = props.row.key
  panels.openVectorLocation(doc.value, span, { newTab })
}

function move(step: -1 | 1) {
  if (byPassage.value || !(step === 1 ? props.row.canNext : props.row.canPrevious)) return
  vector.activeRowKey = props.row.key
  void vector.movePassage(props.row.target, step)
}

function onRowKeydown(event: KeyboardEvent) {
  // Row shortcuts must never consume keyboard actions on the paging or preview controls.
  if (event.target !== event.currentTarget || event.altKey || event.ctrlKey || event.metaKey) return
  if (event.key === 'Enter') {
    event.preventDefault()
    locate(props.row.passage.spans[0], true)
  } else if (event.key === ' ' && byPassage.value && props.row.canExpand) {
    event.preventDefault()
    vector.toggleExpand(props.row.target)
  } else if (!byPassage.value && (event.key === 'ArrowLeft' || event.key === 'ArrowRight')) {
    event.preventDefault()
    move(event.key === 'ArrowLeft' ? -1 : 1)
  } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    const next = props.index + (event.key === 'ArrowDown' ? 1 : -1)
    const body = (event.currentTarget as HTMLElement).closest('tbody')
    const row = vector.rows[next]
    if (!row) return
    vector.activeRowKey = row.key
    void nextTick(() => body?.querySelectorAll<HTMLElement>('[data-vector-row]')[next]?.focus())
  }
}
</script>

<template>
  <TableRow
    :data-vector-row="row.key" :data-vector-doc="row.hit.docId" tabindex="0"
    class="cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
    :class="{ 'bg-accent/50': current }"
    @click="vector.activeRowKey = row.key" @focus="vector.activeRowKey = row.key"
    @dblclick="locate(row.passage.spans[0], true)" @keydown="onRowKeydown"
  >
    <TableCell class="result-cell align-top">
      <VectorPassageContent :passage="row.passage" :ranked-hit="byPassage ? row.hit : undefined" @locate="locate">
        <div class="flex min-w-0 items-start gap-2">
          <span
            class="shrink-0 text-sm leading-6 tabular-nums"
            :class="current ? 'font-semibold text-primary' : 'text-muted-foreground'"
          >#{{ row.hit.rank }}</span>
          <strong class="min-w-0 font-semibold text-foreground" :style="workbench.resultTextStyle">{{ doc.title }}</strong>
        </div>
        <span class="text-xs leading-6 text-muted-foreground">
          {{ [doc.author, doc.year ?? '出版年不详', doc.type].filter(Boolean).join(' · ') }}
        </span>
        <template #actions>
          <Button
            v-if="vectorizationNeeded(doc)" type="button" variant="ghost" size="sm"
            @click.stop="$emit('embed', doc.id)" @dblclick.stop
          >补向量化</Button>
          <Button
            v-if="byPassage && row.canExpand" type="button" variant="ghost" size="xs"
            :aria-expanded="Boolean(expanded?.open)" data-vector-overlap
            :disabled="vector.isStale && !expanded?.open && !expanded?.passages.length"
            @click.stop="vector.toggleExpand(row.target)" @dblclick.stop
          >
            <component :is="expanded?.open ? ChevronUp : ChevronDown" class="size-4" aria-hidden="true" />
            {{ expanded?.open ? '收起' : '另有' }} {{ row.hit.passageCount - 1 }} 个重叠片段
          </Button>
          <div
            v-else-if="!byPassage && row.total !== 1" role="group" aria-label="同篇片段"
            class="flex min-w-0 flex-wrap items-center gap-2 text-xs leading-6 text-muted-foreground"
            @dblclick.stop
          >
            <span>同篇片段</span>
            <Tooltip>
              <TooltipTrigger as-child>
                <Button
                  type="button" size="icon-sm" variant="outline" aria-label="上一片段"
                  :disabled="!row.canPrevious" @click.stop="move(-1)"
                ><ChevronLeft class="size-4" aria-hidden="true" /></Button>
              </TooltipTrigger>
              <TooltipContent>上一片段</TooltipContent>
            </Tooltip>
            <span class="tabular-nums" aria-live="polite">
              {{ expanded?.loading ? '加载中…' : row.total === null ? '第 ' + row.position + ' 段' : row.position + ' / ' + row.total }}
            </span>
            <Tooltip>
              <TooltipTrigger as-child>
                <Button
                  type="button" size="icon-sm" variant="outline" aria-label="下一片段"
                  :disabled="!row.canNext" @click.stop="move(1)"
                ><ChevronRight class="size-4" aria-hidden="true" /></Button>
              </TooltipTrigger>
              <TooltipContent>下一片段</TooltipContent>
            </Tooltip>
          </div>
        </template>
      </VectorPassageContent>
      <div v-if="!byPassage && expanded?.error" role="alert" class="flex flex-wrap items-center gap-2 text-sm text-destructive">
        {{ expanded.error }}
        <Button v-if="!vector.isStale" type="button" size="sm" variant="outline" @click.stop="move(1)" @dblclick.stop>
          重试加载
        </Button>
      </div>
    </TableCell>
  </TableRow>
  <TableRow v-if="byPassage && expanded?.open" class="bg-muted/30">
    <TableCell class="result-cell">
      <div class="grid min-w-0 gap-2 border-l-2 border-border pl-4" :data-vector-expanded="row.target">
        <div class="flex flex-wrap items-center gap-2 text-xs leading-6 text-muted-foreground">
          本条重叠片段（已加载 {{ expanded.passages.length }} / {{ expanded.total || row.hit.passageCount - 1 }} 段）
          <span v-if="vector.isStale" class="text-warning">资料库正文已更新，定位时将核对版本</span>
        </div>
        <div v-if="expanded.error" role="alert" class="flex flex-wrap items-center gap-2 text-sm text-destructive">
          {{ expanded.error }}
          <Button
            v-if="!vector.isStale" type="button" size="sm" variant="outline"
            @click="vector.loadPassages(row.target, expanded.passages.length === 0)"
          >重试加载</Button>
        </div>
        <VectorPassageContent
          v-for="(passage, i) in expanded.passages" :key="previewKey(passage)"
          :passage="passage" class="border-t border-border pt-2" @locate="locate"
        >
          <span class="text-sm text-muted-foreground">第 {{ i + 1 }} 段</span>
        </VectorPassageContent>
        <span v-if="expanded.loading" class="text-xs text-muted-foreground" role="status">正在加载片段…</span>
        <Button
          v-else-if="expanded.hasMore && !vector.isStale && !expanded.error"
          type="button" variant="outline" size="sm" class="justify-self-start" @click="vector.loadPassages(row.target, false)"
        >继续加载 5 段</Button>
      </div>
    </TableCell>
  </TableRow>
</template>

<style scoped>
@container catalogue (max-width: 399px) {
  .result-cell { padding-inline: 8px; }
}
</style>
