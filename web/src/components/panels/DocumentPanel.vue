<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ChevronLeft, ChevronRight, Columns2, FileImage, Pin, Search, WrapText } from '@lucide/vue'
import { Input } from '@/components/ui/input'
import { Button } from '@/components/ui/button'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { demoDocuments, emptyQuery, queryTextTerms, type CatalogueDocument } from '../../domain/catalogue'
import type { PanelTab } from '../../domain/panels'
import { usePanelStore } from '../../stores/panels'
import { useWorkbenchStore } from '../../stores/workbench'
import { useLibraryStore } from '../../stores/library'
import { readSearchContext } from '../../domain/hitNavigation'
import HitNavigator from './HitNavigator.vue'

const props = defineProps<{ tab: PanelTab }>()
const panels = usePanelStore(), workbench = useWorkbenchStore(), library = useLibraryStore()
const body = ref<HTMLElement | null>(null), container = ref<HTMLElement | null>(null)
const loaded = ref<CatalogueDocument | null>(null)
const real = computed(() => Boolean(props.tab.state.libraryPath))
const loading = ref(false), error = ref(''), pageLabel = ref<string | null>(null), ocrStatus = ref('')
const searchContext = computed(() => readSearchContext(props.tab))
const doc = computed(() => real.value
  ? loaded.value ?? props.tab.state.document as CatalogueDocument | undefined
  : demoDocuments.find(item => item.id === Number(props.tab.state.docId)))
const byline = computed(() => [doc.value?.author || '责任者不详', doc.value?.year ?? '出版年不详', doc.value?.publisher || '出版者不详'].join(' · '))
const page = computed({
  get: () => Number(props.tab.state.page) || 1,
  set: (value: number) => {
    const numeric = Number(value)
    props.tab.state.page = Number.isFinite(numeric) ? Math.max(1, Math.min(doc.value?.pages ?? 1, Math.trunc(numeric))) : 1
    props.tab.state.scrollTop = 0
    props.tab.state.scrollLeft = 0
  },
})
const preserveLines = computed({
  get: () => props.tab.state.preserveLines === true,
  set: (value: boolean) => { props.tab.state.preserveLines = value },
})
const wrapHint = computed(() => preserveLines.value
  ? '关闭保留原行，恢复随阅读栏宽度自动折行。'
  : '按原始行宽显示，较长的行可横向滚动；不会修改正文。')
const realSegments = ref<Array<{ text: string; hit: boolean }>>([])
let request = 0, disposed = false
const text = computed(() => {
  if (!library.demo) return '合成标签仅在演示模式中可用。'
  return doc.value?.searchPages.find(item => item.pageNo === page.value)?.text ?? doc.value?.body ?? '文献不可用。'
})
const segments = computed(() => {
  if (real.value) return realSegments.value
  const terms = queryTextTerms(searchContext.value?.query ?? workbench.applied)
  const normalized = text.value.toLocaleLowerCase('zh-CN'), out: Array<{ text: string; hit: boolean }> = []
  let start = 0
  while (start < text.value.length) {
    const candidates = terms.map(term => ({ index: normalized.indexOf(term, start), length: term.length }))
      .filter(hit => hit.index >= 0 && hit.length > 0).sort((a, b) => a.index - b.index || b.length - a.length)
    const hit = candidates[0]
    if (!hit) { out.push({ text: text.value.slice(start), hit: false }); break }
    if (hit.index > start) out.push({ text: text.value.slice(start, hit.index), hit: false })
    out.push({ text: text.value.slice(hit.index, hit.index + hit.length), hit: true })
    start = hit.index + hit.length
  }
  return out
})

const metadataRevision = () => Number(props.tab.state.metadataRevision) || 0
function synchronizeMetadata() {
  const current = props.tab.state.document as CatalogueDocument | undefined
  if (real.value && current?.id === Number(props.tab.state.docId)) loaded.value = current
}
watch([() => props.tab.state.document, metadataRevision], synchronizeMetadata, { deep: true })

async function load() {
  if (!real.value) return
  const ticket = ++request, generation = library.value.generation, pno = page.value
  const id = Number(props.tab.state.docId), startingMetadataRevision = metadataRevision()
  realSegments.value = []
  error.value = ''
  loading.value = true
  if (loaded.value?.id !== id) loaded.value = null
  if (!window.shiliao || !library.ready || props.tab.state.libraryGeneration !== generation) {
    error.value = '请先明确打开此标签所属的资料库。'
    loading.value = false
    return
  }
  try {
    let offset = 0, version: string | undefined
    const collected: Array<{ text: string; hit: boolean }> = []
    do {
      const response = await window.shiliao.catalogue.page(generation, id, pno, searchContext.value?.query ?? emptyQuery(), offset, version)
      if (disposed || ticket !== request || generation !== library.value.generation || props.tab.state.libraryGeneration !== generation) return
      const published = props.tab.state.document as CatalogueDocument | undefined
      // A metadata save may finish while a page request is in flight. Its
      // canonical record wins over the older metadata attached to that page.
      const current = metadataRevision() !== startingMetadataRevision && published?.id === id ? published : response.doc
      loaded.value = current
      props.tab.state.document = current
      props.tab.title = current.title
      workbench.registerRecords([current])
      pageLabel.value = response.label
      ocrStatus.value = response.status
      collected.push(...response.segments)
      version = response.textVersion
      offset = response.nextOffset
      if (offset >= response.totalChars) break
    } while (true)
    realSegments.value = collected
    await nextTick()
    if (body.value) {
      body.value.scrollTop = Number(props.tab.state.scrollTop) || 0
      body.value.scrollLeft = preserveLines.value ? Number(props.tab.state.scrollLeft) || 0 : 0
    }
  } catch (exc) {
    if (ticket === request) error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (ticket === request) loading.value = false
  }
}
watch(() => [props.tab.id, props.tab.state.docId, page.value, props.tab.state.libraryGeneration,
  library.value.generation, library.value.mode, JSON.stringify(searchContext.value)], () => void load(), { immediate: true })
onMounted(() => {
  if (!real.value && body.value) {
    body.value.scrollTop = Number(props.tab.state.scrollTop) || 0
    body.value.scrollLeft = preserveLines.value ? Number(props.tab.state.scrollLeft) || 0 : 0
  }
})
onBeforeUnmount(() => { disposed = true; request++ })
watch(page, () => void nextTick(() => {
  if (body.value) { body.value.scrollTop = 0; body.value.scrollLeft = 0 }
}))
function onScroll() {
  if (body.value && !loading.value) {
    props.tab.state.scrollTop = body.value.scrollTop
    props.tab.state.scrollLeft = body.value.scrollLeft
  }
}
async function togglePreserveLines() {
  const top = body.value?.scrollTop ?? (Number(props.tab.state.scrollTop) || 0)
  const left = body.value?.scrollLeft ?? (Number(props.tab.state.scrollLeft) || 0)
  preserveLines.value = !preserveLines.value
  await nextTick()
  if (body.value) {
    body.value.scrollTop = top
    body.value.scrollLeft = preserveLines.value ? left : 0
    onScroll()
  }
}
function showHits() {
  const value = props.tab.state.hitNavigator as { open: boolean; collapsed: boolean } | undefined
  if (value) { value.open = true; value.collapsed = false }
}
</script>

<template>
  <section ref="container" class="panel-content document-panel">
    <TooltipProvider>
      <header class="import-modern">
        <div class="document-heading">
          <strong :title="doc?.title || tab.title">{{ doc?.title || tab.title }}</strong>
          <small :title="byline">{{ byline }}</small>
        </div>
        <div class="document-actions">
          <Tooltip>
            <TooltipTrigger as-child>
              <Button type="button" size="icon-sm" variant="ghost" :aria-label="tab.pinned ? '取消固定标签页' : '固定标签页'" :aria-pressed="tab.pinned" @click="panels.togglePin(tab.id)">
                <Pin class="size-4" aria-hidden="true" />
              </Button>
            </TooltipTrigger>
            <TooltipContent>{{ tab.pinned ? '取消固定标签页' : '固定标签页' }}</TooltipContent>
          </Tooltip>
          <Tooltip v-if="searchContext">
            <TooltipTrigger as-child>
              <Button type="button" size="icon-sm" variant="ghost" aria-label="打开命中导航" @click="showHits">
                <Search class="size-4" aria-hidden="true" />
              </Button>
            </TooltipTrigger>
            <TooltipContent>打开命中导航</TooltipContent>
          </Tooltip>
          <template v-if="!real">
            <Tooltip>
              <TooltipTrigger as-child>
                <Button type="button" size="icon-sm" variant="ghost" aria-label="原件预览（合成占位）" @click="panels.openSource(Number(tab.state.docId), page)">
                  <FileImage class="size-4" aria-hidden="true" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>原件预览（合成占位）</TooltipContent>
            </Tooltip>
            <Tooltip>
              <TooltipTrigger as-child>
                <Button type="button" size="icon-sm" variant="ghost" aria-label="校对差异（合成占位）" @click="panels.openDiff(Number(tab.state.docId))">
                  <Columns2 class="size-4" aria-hidden="true" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>校对差异（合成占位）</TooltipContent>
            </Tooltip>
          </template>
        </div>
      </header>
      <nav class="document-pagebar import-modern" aria-label="文献翻页">
        <div class="flex items-center gap-2">
          <Tooltip>
            <TooltipTrigger as-child>
              <Button type="button" size="icon-sm" variant="ghost" aria-label="文献上一页" :disabled="page <= 1" @click="page--">
                <ChevronLeft class="size-4" aria-hidden="true" />
              </Button>
            </TooltipTrigger>
            <TooltipContent>文献上一页</TooltipContent>
          </Tooltip>
          <label class="flex items-center gap-2 whitespace-nowrap">扫描页
            <Input class="h-8 w-16 px-2 py-0 text-center" v-model.number="page" aria-label="文献扫描页" type="number" min="1" :max="doc?.pages || 1" />
            / {{ doc?.pages || 0 }}
          </label>
          <Tooltip>
            <TooltipTrigger as-child>
              <Button type="button" size="icon-sm" variant="ghost" aria-label="文献下一页" :disabled="page >= (doc?.pages || 1)" @click="page++">
                <ChevronRight class="size-4" aria-hidden="true" />
              </Button>
            </TooltipTrigger>
            <TooltipContent>文献下一页</TooltipContent>
          </Tooltip>
        </div>
        <Tooltip>
          <TooltipTrigger as-child>
            <Button type="button" variant="ghost" size="sm" class="reader-wrap-toggle" aria-label="保留原行" :aria-pressed="preserveLines" @click="togglePreserveLines">
              <WrapText class="size-4" aria-hidden="true" />保留原行
            </Button>
          </TooltipTrigger>
          <TooltipContent>{{ wrapHint }}</TooltipContent>
        </Tooltip>
      </nav>
    </TooltipProvider>
    <article ref="body" class="panel-scroll document-text" @scroll="onScroll">
      <p class="page-kicker">扫描第 {{ page }} 页 · {{ real ? 'OCR 文本' : '合成内容' }}<span v-if="pageLabel"> · 原书页码 {{ pageLabel }}</span></p>
      <p v-if="loading" role="status">正在载入正文…</p>
      <p v-else-if="error" class="error-text import-modern" role="alert">{{ error }} <Button variant="outline" size="sm" @click="load">重新载入</Button></p>
      <p v-else-if="real && !segments.length">{{ ocrStatus === 'done' ? '本页没有正文。' : '本页尚未完成 OCR。' }}</p>
      <p v-else class="reader-text" :class="{ 'preserve-lines': preserveLines }"><template v-for="(segment, index) in segments" :key="index"><mark v-if="segment.hit">{{ segment.text }}</mark><template v-else>{{ segment.text }}</template></template></p>
    </article>
    <HitNavigator :tab="tab" :page="page" :container="container" :content-ready="!loading" @jump="page = $event" />
  </section>
</template>

<style scoped>
.document-panel .document-heading { flex: 1 1 160px; min-width: 0; overflow-wrap: anywhere; }
.document-panel .document-pagebar { flex-wrap: wrap; gap: 8px; }
/* The session restores scroll offsets. A late font swap must not move them again. */
.document-panel .document-text { overflow: auto; overflow-anchor: none; }
.document-panel .page-kicker { margin: 0 0 16px; line-height: 24px; }
.document-panel .reader-text { margin: 0; min-width: 0; max-width: 100%; white-space: pre-wrap; overflow-wrap: anywhere; }
.document-panel .reader-text.preserve-lines { width: max-content; min-width: 100%; max-width: none; white-space: pre; overflow-wrap: normal; }
.document-panel > header { flex-wrap: wrap; align-items: center; }
.document-panel .document-heading strong, .document-panel .document-heading small {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
