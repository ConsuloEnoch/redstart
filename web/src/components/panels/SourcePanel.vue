<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { WrapText } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import type { PanelTab } from '../../domain/panels'
import type { SourceResource } from '../../../electron/contracts'
import { demoDocuments } from '../../domain/catalogue'
import { useLibraryStore } from '../../stores/library'

const props = defineProps<{ tab: PanelTab }>(), library = useLibraryStore()
const sources = ref<SourceResource[]>([]), selected = ref<SourceResource | null>(null)
const error = ref(''), text = ref(''), loading = ref(false), body = ref<HTMLElement | null>(null)
const doc = computed(() => demoDocuments.find(item => item.id === Number(props.tab.state.docId)))
const real = computed(() => Boolean(props.tab.state.libraryPath))
const textSource = computed(() => !!selected.value && ['.txt', '.md'].includes(selected.value.format))
const preserveLines = computed({
  get: () => props.tab.state.preserveLines === true,
  set: (value: boolean) => { props.tab.state.preserveLines = value },
})
let request = 0, disposed = false
const currentRequest = (ticket: number, generation: string) => !disposed && ticket === request && generation === library.value.generation
async function choose(file: SourceResource) {
  const ticket = ++request, generation = library.value.generation
  const sameFile = props.tab.state.fileId === file.file_id
  const top = sameFile ? Number(props.tab.state.scrollTop) || 0 : 0
  const left = sameFile ? Number(props.tab.state.scrollLeft) || 0 : 0
  loading.value = true
  if (!sameFile) { props.tab.state.scrollTop = 0; props.tab.state.scrollLeft = 0 }
  selected.value = file
  props.tab.state.fileId = file.file_id
  props.tab.title = file.name
  text.value = ''
  error.value = ''
  try {
    if (['.txt', '.md'].includes(file.format)) {
      const response = await fetch(file.url)
      if (!response.ok) throw new Error('原件不可读取')
      const value = await response.text()
      if (!currentRequest(ticket, generation)) return
      text.value = value
    }
    await nextTick()
    if (!currentRequest(ticket, generation)) return
    if (body.value) {
      body.value.scrollTop = top
      body.value.scrollLeft = preserveLines.value ? left : 0
    }
  } catch (exc) {
    if (currentRequest(ticket, generation)) error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (currentRequest(ticket, generation)) loading.value = false
  }
}
async function load() {
  const ticket = ++request, generation = library.value.generation
  loading.value = false
  if (!real.value) return
  if (!library.ready || library.value.path !== props.tab.state.libraryPath) {
    error.value = '请先打开该原件所属的资料库。'
    return
  }
  loading.value = true
  try {
    let offset = 0
    do {
      const value = await window.shiliao!.catalogue.sources!(generation, [Number(props.tab.state.docId)], offset)
      if (!currentRequest(ticket, generation)) return
      sources.value = value.rows
      const wanted = value.rows.find(file => file.file_id === props.tab.state.fileId)
      if (wanted) { await choose(wanted); break }
      if (!props.tab.state.fileId) break
      offset += value.rows.length
      if (offset >= value.total) break
    } while (true)
  } catch (exc) {
    if (currentRequest(ticket, generation)) error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (currentRequest(ticket, generation)) loading.value = false
  }
}
function onScroll() {
  if (body.value && !loading.value && !disposed && library.ready && library.value.path === props.tab.state.libraryPath) {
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
onMounted(load)
watch(() => library.value.generation, load)
onBeforeUnmount(() => { disposed = true; request++ })
</script>

<template>
  <section class="panel-content source-panel import-modern">
    <header>
      <div class="source-heading">
        <strong>{{ real ? selected?.name || '原件选择' : doc?.title + ' · 原件' }}</strong>
        <small v-if="real">只读原件，不执行文件</small><small v-else>扫描页 {{ Number(tab.state.page) || 1 }}</small>
      </div>
      <TooltipProvider v-if="textSource">
        <Tooltip>
          <TooltipTrigger as-child>
            <Button type="button" variant="ghost" size="sm" class="reader-wrap-toggle" aria-label="保留原行" :aria-pressed="preserveLines" @click="togglePreserveLines">
              <WrapText class="size-4" aria-hidden="true" />保留原行
            </Button>
          </TooltipTrigger>
          <TooltipContent>{{ preserveLines ? '关闭保留原行，恢复随阅读栏宽度自动折行。' : '按原始行宽显示，较长的行可横向滚动；不会修改原件。' }}</TooltipContent>
        </Tooltip>
      </TooltipProvider>
    </header>
    <p v-if="error" class="error-text">{{ error }}</p>
    <template v-if="real">
      <nav class="source-panel-choices" aria-label="选择原件">
        <Button v-for="file in sources" :key="file.file_id" :variant="selected?.file_id === file.file_id ? 'secondary' : 'ghost'"
          size="sm" class="max-w-full" :aria-pressed="selected?.file_id === file.file_id" @click="choose(file)">
          <span class="truncate" :title="file.name">{{ file.name }}</span>
        </Button>
      </nav>
      <div ref="body" class="source-actual-content" @scroll="onScroll">
        <iframe v-if="selected?.format === '.pdf'" :src="selected.url" title="原件 PDF" />
        <img v-else-if="selected && ['.png', '.jpg', '.jpeg'].includes(selected.format)" :src="selected.url" :alt="selected.name" />
        <pre v-else-if="textSource" class="source-reader-text" :class="{ 'preserve-lines': preserveLines }">{{ text }}</pre>
        <p v-else-if="selected">此格式无内置预览；原件已保留，不自动执行或启动外部程序。</p>
      </div>
    </template>
    <div v-else class="source-sheet"><span>合成原件示意</span><strong>{{ doc?.title }}</strong><p>合成演示，非真实文件。</p></div>
  </section>
</template>

<style scoped>
.source-panel .source-heading { min-width: 0; overflow-wrap: anywhere; }
.source-panel .source-actual-content { min-width: 0; }
.source-panel .source-reader-text { box-sizing: border-box; min-width: 0; max-width: 100%; overflow: visible; white-space: pre-wrap; overflow-wrap: anywhere; }
.source-panel .source-reader-text.preserve-lines { width: max-content; min-width: 100%; max-width: none; white-space: pre; overflow-wrap: normal; }
</style>
