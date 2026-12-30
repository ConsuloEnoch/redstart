<script setup lang="ts">
import { computed, ref } from 'vue'
import { BookOpen, ChevronDown, ChevronUp } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import type { VectorDocumentHit, VectorPassage, VectorSpanLocation } from '../../electron/contracts'
import { useVectorSearchStore } from '../stores/vectorSearch'
import { useWorkbenchStore } from '../stores/workbench'
import VectorInlinePreview from './VectorInlinePreview.vue'

const props = defineProps<{
  passage: VectorPassage
  // Fusion and reranking score the representative hit, not its original vector.
  rankedHit?: VectorDocumentHit
}>()
defineEmits<{ locate: [span: VectorSpanLocation, newTab?: boolean] }>()
const vector = useVectorSearchStore()
const workbench = useWorkbenchStore()
const open = ref(false)
const retrievalNames = { vector: '向量', hybrid: '全文与向量', fulltext: '全文' }
const evidence = computed(() => props.rankedHit ?? props.passage)
const scoreLabel = computed(() => {
  const { score, scoreKind } = evidence.value
  if (!Number.isFinite(score)) return ''
  if (scoreKind === 'rrf') return '融合分 ' + score.toFixed(5)
  if (scoreKind === 'rerank') return '重排分 ' + score.toFixed(4)
  return '相关度 ' + score.toFixed(2)
})
</script>

<template>
  <div class="grid min-w-0 gap-2">
    <div class="flex min-w-0 flex-wrap items-center gap-2">
      <slot />
      <div class="flex min-w-0 flex-wrap items-center gap-2 text-xs leading-6 text-muted-foreground">
        <Button
          v-for="(span, i) in passage.spans"
          :key="span.pageId + '-' + i"
          type="button" variant="ghost" size="xs"
          class="h-auto min-h-8 max-w-full whitespace-normal text-primary"
          :title="`定位至扫描第 ${span.pageNo} 页`"
          @click.stop="$emit('locate', span)" @dblclick.stop
        >
          {{ span.bookPageLabel ? `${span.bookPageLabel}（扫描 ${span.pageNo}）` : `扫描第 ${span.pageNo} 页` }}
        </Button>
        <span v-if="passage.pageNos.length > 1">跨 {{ passage.pageNos.length }} 页片段</span>
        <span v-if="passage.granularity === 'page'">页级相似</span>
        <span v-if="evidence.retrieval && (vector.lastResult?.retrieval === 'hybrid' || evidence.retrieval !== vector.lastResult?.retrieval)">
          {{ retrievalNames[evidence.retrieval] }}
        </span>
        <span v-if="scoreLabel" class="tabular-nums" title="仅用于同类结果的排序参考，不代表概率">{{ scoreLabel }}</span>
      </div>
      <div class="ml-auto flex min-w-0 flex-wrap items-center justify-end gap-2">
        <slot name="actions" />
        <Button
          type="button" variant="ghost" size="sm" :disabled="!passage.spans.length"
          @click.stop="$emit('locate', passage.spans[0], true)" @dblclick.stop
        >
          <BookOpen class="size-4" aria-hidden="true" />新标签阅读
        </Button>
        <Button
          type="button" size="sm" :variant="open ? 'secondary' : 'outline'"
          :aria-expanded="open" data-vector-preview-toggle @click.stop="open = !open" @dblclick.stop
        >
          {{ open ? '收起原文' : '展开原文' }}
          <component :is="open ? ChevronUp : ChevronDown" class="size-4" aria-hidden="true" />
        </Button>
      </div>
    </div>
    <p v-if="!open" class="m-0 line-clamp-3 text-foreground" :style="workbench.resultTextStyle" data-vector-snippet>
      {{ passage.snippet }}
    </p>
    <VectorInlinePreview
      :passage="passage" :open="open" :stale="vector.isStale"
      :generation="workbench.generation"
    />
  </div>
</template>
