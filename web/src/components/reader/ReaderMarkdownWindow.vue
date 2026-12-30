<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { defaultRangeExtractor, useVirtualizer } from '@tanstack/vue-virtual'
import { Search } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import type { ReaderSelection, TextRange } from '../../../electron/reader-contracts'
import { readerMarkdownWindowBatchLimit, type MarkdownMark } from '../../domain/readerMarkdown'
import type { ReaderMarkdownBlock, ReaderMarkdownPoint, ReaderMarkdownTasks, ReaderMarkdownWindowBlock, startReaderMarkdownWork } from '../../domain/readerMarkdownBackground'
import type { ReaderPreviewAnchor } from '../../domain/readerText'

const props = defineProps<{
  blocks: ReaderMarkdownBlock[]
  work: ReturnType<typeof startReaderMarkdownWork>
  marks: MarkdownMark[]
  fontSize: number
}>()
const emit = defineEmits<{
  selection: [ReaderSelection | undefined]
  source: [offset: number]
  annotation: [id: string]
  failure: [reason: unknown]
}>()
const viewport = ref<HTMLElement | null>(null)
const findOpen = ref(false), findForm = ref<HTMLElement | null>(null), query = ref('')
const findMessage = ref(''), selectionMessage = ref('')
type FindResult = NonNullable<ReaderMarkdownTasks['findInSource']['output']>
const findMatch = shallowRef<FindResult>()
const findNeedsSource = ref(false)
const windowMarks = computed<MarkdownMark[]>(() => findMatch.value
  ? [...props.marks, { ranges: [findMatch.value.range], className: 'reader-search-hit' }] : props.marks)
let lastQuery = ''
let findRevision = 0, positionRevision = 0, selectionRevision = 0
let disposed = false, loading = false
let selectionTimer: ReturnType<typeof setTimeout> | undefined
let resizeTimer: ReturnType<typeof setTimeout> | undefined
let resizeObserver: ResizeObserver | undefined
let resizeAnchor: ReaderPreviewAnchor | undefined
let remembered: ReaderPreviewAnchor | undefined
let positionFrame = 0, positionAttempts = 0, stableFrames = 0
interface Position { index: number; within: number; leafId?: string; anchor?: string; center?: boolean }
const pendingPosition = shallowRef<Position>()
const pins = shallowRef<number[]>([])
let pointerStart: number | undefined
let capturedSelection: { key: string; value: ReaderSelection } | undefined
let contextSelectionRevision: number | undefined
const paneWidth = ref(640)
const cache = shallowRef(new Map<number, { revision: number; block: ReaderMarkdownWindowBlock }>())
let markRevision = 0
const overscan = 3, cacheLimit = 48
const virtualizer = useVirtualizer<HTMLElement, HTMLElement>(computed(() => {
  const retained = pins.value
  const pending = pendingPosition.value?.index
  const scale = Math.max(.65, 640 / paneWidth.value) * props.fontSize / 18
  return {
    count: props.blocks.length,
    getScrollElement: () => viewport.value,
    estimateSize(index: number) {
      const block = props.blocks[index]
      if (!block || block.fallback) return 88
      return Math.max(32, Math.min(40_000, block.estimate * scale))
    },
    overscan,
    paddingStart: 16,
    paddingEnd: 16,
    rangeExtractor(range) {
      const indexes = defaultRangeExtractor(range)
      return [...new Set([...indexes, ...retained, ...(pending === undefined ? [] : [pending])])].sort((a, b) => a - b)
    },
  }
}))
const rows = computed(() => virtualizer.value.getVirtualItems())
const totalHeight = computed(() => virtualizer.value.getTotalSize())
const shownBlocks = computed(() => rows.value.map(row => cache.value.get(row.index)?.block))
const hasUnmapped = computed(() => shownBlocks.value.some(block => block?.unmappedLeaves))

function measure(element: unknown) {
  if (element instanceof HTMLElement) virtualizer.value.measureElement(element)
}

function rowElement(index: number) {
  return viewport.value?.querySelector<HTMLElement>(`[data-reader-block="${index}"]`)
}

function getAnchor(): ReaderPreviewAnchor | undefined {
  if (pendingPosition.value) {
    const { index, within } = pendingPosition.value
    const block = props.blocks[index]
    if (block) return { offset: block.from, within }
  }
  if (resizeAnchor) return resizeAnchor
  const element = viewport.value
  if (!element || !element.clientHeight) return remembered
  const y = element.scrollTop + 16
  const row = virtualizer.value.getVirtualItemForOffset(y)
  const block = row && props.blocks[row.index]
  if (!row || !block) return remembered
  return { offset: block.from, within: Math.min(1, Math.max(0, (y - row.start) / Math.max(1, row.size))) }
}

function rememberAnchor() {
  if (!pendingPosition.value && !resizeTimer) remembered = getAnchor()
}

function indexAt(offset: number) {
  // Footnote definitions display at the end even when their source occurs earlier.
  let nearest = 0, nearestOffset = -1
  for (const block of props.blocks) {
    if (block.from === offset) return block.id
    if (block.from < offset && block.from > nearestOffset) {
      nearest = block.id
      nearestOffset = block.from
    }
  }
  return nearest
}

async function seek(target: Position) {
  if (!props.blocks[target.index]) return
  cancelResize()
  cancelAnimationFrame(positionFrame)
  positionFrame = positionAttempts = stableFrames = 0
  pendingPosition.value = target
  await nextTick()
  if (disposed || pendingPosition.value !== target) return
  const approximate = virtualizer.value.getOffsetForIndex(target.index, target.center ? 'center' : 'start')
  if (approximate && viewport.value) viewport.value.scrollTop = approximate[0]
  finishPosition()
}

function finishPosition() {
  const target = pendingPosition.value
  if (positionFrame || !target || !cache.value.has(target.index)) return
  positionFrame = requestAnimationFrame(() => {
    positionFrame = 0
    if (disposed || pendingPosition.value !== target) return
    const element = viewport.value, row = rowElement(target.index)
    if (!element || !row) return
    const leaf = target.leafId
      ? row.querySelector<HTMLElement>(`[data-reader-leaf="${CSS.escape(target.leafId)}"]`)
      : target.anchor ? row.querySelector<HTMLElement>(`#${CSS.escape(target.anchor)}`) : undefined
    const box = (leaf ?? row).getBoundingClientRect()
    const top = box.top - element.getBoundingClientRect().top
    const wanted = element.scrollTop + (target.center ? top - element.clientHeight * .35 : top + box.height * target.within - 16)
    const offset = Math.min(Math.max(0, element.scrollHeight - element.clientHeight), Math.max(0, wanted))
    const waitingForRows = loading || rows.value.some(item => cache.value.get(item.index)?.revision !== markRevision)
    const targetVisible = top + box.height > 0 && top < element.clientHeight
    if (Math.abs(offset - element.scrollTop) > 1) {
      element.scrollTop = offset
      stableFrames = 0
    } else if (!waitingForRows && targetVisible) stableFrames++
    else stableFrames = 0
    // Keep the destination mounted while actual heights replace estimates.
    // Each completed block batch schedules another position check.
    if (waitingForRows) return
    if (stableFrames < 2 && ++positionAttempts < 12) {
      finishPosition()
      return
    }
    pendingPosition.value = undefined
    remembered = getAnchor()
  })
}

function restore(anchor: ReaderPreviewAnchor | undefined, legacyScroll: number) {
  if (anchor) void seek({ index: indexAt(anchor.offset), within: anchor.within })
  else if (viewport.value) viewport.value.scrollTop = legacyScroll
}

async function jumpTo(range: TextRange) {
  const revision = ++positionRevision
  const located = await props.work.run('locateBlock', { range: { start: range.start, end: range.end } })
  if (disposed || revision !== positionRevision || !located) return false
  await seek({ index: located.blockId, leafId: located.leafId, within: 0, center: true })
  return !!located.leafId
}

async function fillWindow() {
  if (loading || disposed) return
  const shown = rows.value.map(row => row.index)
  const revision = markRevision
  const request = shown.filter(id => cache.value.get(id)?.revision !== revision).slice(0, readerMarkdownWindowBatchLimit)
  if (!request.length) return
  loading = true
  try {
    const result = await props.work.run('windowBlocks', { ids: request, marks: windowMarks.value })
    if (!disposed && revision === markRevision) {
      const updated = new Map(cache.value)
      for (const block of result) {
        updated.delete(block.id)
        updated.set(block.id, { revision, block })
      }
      const current = new Set(rows.value.map(row => row.index))
      for (const id of updated.keys()) {
        if (updated.size <= Math.max(cacheLimit, current.size)) break
        if (!current.has(id)) updated.delete(id)
      }
      cache.value = updated
      finishPosition()
    }
  } catch (error) {
    if (!disposed) emit('failure', error)
    return
  } finally {
    loading = false
  }
  void fillWindow()
}

watch(windowMarks, () => { markRevision++; void fillWindow() }, { flush: 'post' })
watch(rows, () => { void fillWindow(); finishPosition() }, { flush: 'post' })

function blockId(node: EventTarget | Node | null) {
  const element = node instanceof Element ? node : node instanceof Node ? node.parentElement : null
  const row = element?.closest<HTMLElement>('[data-reader-block]')
  return row && viewport.value?.contains(row) ? Number(row.dataset.readerBlock) : undefined
}

function trackPointer(event: PointerEvent) {
  if (event.button !== 0) return
  cancelSeek()
  contextSelectionRevision = undefined
  pointerStart = blockId(event.target)
  pins.value = pointerStart === undefined ? [] : [pointerStart]
}

function cancelSeek() {
  cancelResize()
  if (!pendingPosition.value) return
  cancelAnimationFrame(positionFrame)
  positionFrame = 0
  pendingPosition.value = undefined
}

function cancelResize() {
  clearTimeout(resizeTimer)
  resizeTimer = undefined
  resizeAnchor = undefined
}

function endpoint(range: Range, start: boolean): ReaderMarkdownPoint | undefined {
  const container = start ? range.startContainer : range.endContainer
  const boundary = start ? range.startOffset : range.endOffset
  const element = container instanceof Element ? container : container.parentElement
  let leaf = element?.closest<HTMLElement>('[data-reader-leaf]')
  if (!leaf) {
    const candidates = Array.from(viewport.value?.querySelectorAll<HTMLElement>('[data-reader-leaf]') ?? [])
    if (!start) candidates.reverse()
    leaf = candidates.find(item => range.intersectsNode(item))
    if (!leaf) return
    return { leafId: leaf.dataset.readerLeaf!, offset: start ? 0 : (leaf.textContent?.length ?? 0) }
  }
  const prefix = leaf.ownerDocument.createRange()
  prefix.selectNodeContents(leaf)
  prefix.setEnd(container, boundary)
  return { leafId: leaf.dataset.readerLeaf!, offset: prefix.toString().length }
}

function endpoints() {
  const element = viewport.value, selected = element?.ownerDocument.getSelection()
  if (!element || !selected?.rangeCount || selected.isCollapsed ||
      !element.contains(selected.anchorNode) || !element.contains(selected.focusNode)) return
  const range = selected.getRangeAt(0)
  const anchor = endpoint(range, true), head = endpoint(range, false)
  if (anchor && head) return { anchor, head }
}

function capture(immediate = false) {
  if (!immediate && contextSelectionRevision !== undefined) return
  clearTimeout(selectionTimer)
  const selected = viewport.value?.ownerDocument.getSelection()
  const points = endpoints()
  const revision = ++selectionRevision
  if (!points) {
    pins.value = pointerStart === undefined ? [] : [pointerStart]
    capturedSelection = undefined
    selectionMessage.value = ''
    emit('selection', undefined)
    return
  }
  const indexes = [blockId(selected?.anchorNode ?? null), blockId(selected?.focusNode ?? null)]
    .filter((index): index is number => index !== undefined)
  const next = [...new Set(indexes)]
  if (next.join() !== pins.value.join()) pins.value = next
  const key = JSON.stringify(points)
  if (capturedSelection?.key === key) return
  emit('selection', undefined)
  const map = async () => {
    try {
      const selection = await props.work.run('windowSelection', points)
      if (disposed || revision !== selectionRevision) return
      capturedSelection = { key, value: selection }
      selectionMessage.value = selection.ranges.length ? '' : '此选区未能映射到原文。'
      emit('selection', selection)
    } catch (error) {
      if (!disposed && revision === selectionRevision)
        selectionMessage.value = error instanceof Error ? error.message : String(error)
    } finally {
      if (contextSelectionRevision === revision) contextSelectionRevision = undefined
    }
  }
  if (immediate) {
    contextSelectionRevision = revision
    void map()
  } else selectionTimer = setTimeout(map, 40)
}

function captureSelection() { capture() }
function releasePointer(event: PointerEvent) {
  if (event.button !== 0) return
  pointerStart = undefined
  capture()
}

function copySelection(event: ClipboardEvent) {
  const points = endpoints()
  if (!points) return
  const key = JSON.stringify(points)
  if (capturedSelection?.key === key && capturedSelection.value.ranges.length && event.clipboardData) {
    const selected = capturedSelection.value
    event.clipboardData.setData('text/plain', selected.displayExact ?? selected.exact)
    event.preventDefault()
  } else if (event.clipboardData && viewport.value?.ownerDocument.getSelection()?.toString()) {
    event.preventDefault()
    selectionMessage.value = '正在映射所选文字，完成后可复制。'
    capture()
  }
}

async function click(event: MouseEvent) {
  const target = event.target instanceof Element ? event.target : null
  const link = target?.closest<HTMLAnchorElement>('a')
  if (link) {
    event.preventDefault()
    const href = link.getAttribute('href')
    if (href?.startsWith('#')) {
      const anchor = href.slice(1)
      const revision = ++positionRevision
      const index = await props.work.run('anchorBlock', { anchor }).catch(() => undefined)
      if (index !== undefined && !disposed && revision === positionRevision)
        await seek({ index, anchor, within: 0, center: true })
    }
    return
  }
  const id = target?.closest<HTMLElement>('[data-reader-annotation]')?.dataset.readerAnnotation?.split(' ')[0]
  if (id) emit('annotation', id)
}

async function openFind() {
  findOpen.value = true
  await nextTick()
  findForm.value?.querySelector('input')?.focus()
}

function closeFind() {
  findRevision++
  positionRevision++
  findOpen.value = false
  findMatch.value = undefined
  findNeedsSource.value = false
  findMessage.value = ''
  viewport.value?.focus()
}

async function find(direction: 1 | -1) {
  if (!query.value) return
  const wanted = query.value, revision = ++findRevision
  const previous = wanted === lastQuery ? findMatch.value : undefined
  const current = getAnchor()?.offset ?? 0
  const from = previous ? previous.from + direction : current
  try {
    const result = await props.work.run('findInSource', { query: wanted, from, direction })
    if (disposed || revision !== findRevision || wanted !== query.value) return
    findMatch.value = result
    lastQuery = wanted
    const mapped = result && await jumpTo(result.range)
    if (disposed || revision !== findRevision || wanted !== query.value) return
    findNeedsSource.value = !!result && !mapped
    findMessage.value = !result ? '未找到匹配。' : mapped ? '已定位原文匹配。' : '匹配位于源码中。'
  } catch (error) {
    if (!disposed && revision === findRevision) findMessage.value = error instanceof Error ? error.message : String(error)
  }
}

function keydown(event: KeyboardEvent) {
  if (!(event.ctrlKey || event.metaKey)) return
  if (event.key.toLowerCase() === 'f') {
    event.preventDefault()
    event.stopPropagation()
    void openFind()
  }
  if (event.key.toLowerCase() === 'a' && event.target instanceof Node && viewport.value?.contains(event.target)) {
    event.preventDefault()
    event.stopPropagation()
    selectionMessage.value = '切换到 Markdown 源码可选择全文。'
  }
}

function focus() { viewport.value?.focus() }
function getScrollTop() { return viewport.value?.scrollTop ?? 0 }
defineExpose({ getAnchor, getScrollTop, restore, jumpTo, focus })

onMounted(() => {
  const element = viewport.value
  if (!element) return
  if (element.clientWidth) paneWidth.value = element.clientWidth
  element.ownerDocument.addEventListener('selectionchange', captureSelection)
  element.ownerDocument.addEventListener('pointerup', releasePointer)
  if (typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => {
      const width = element.clientWidth
      if (!width || width === paneWidth.value) return
      if (!resizeTimer && !pendingPosition.value) resizeAnchor = remembered ?? getAnchor()
      const revision = positionRevision
      paneWidth.value = width
      clearTimeout(resizeTimer)
      if (pendingPosition.value) {
        cancelResize()
        return
      }
      resizeTimer = setTimeout(() => {
        const anchor = resizeAnchor
        cancelResize()
        if (disposed || pendingPosition.value || revision !== positionRevision) return
        virtualizer.value.measure()
        if (anchor) restore(anchor, 0)
      }, 120)
    })
    resizeObserver.observe(element)
  }
  void fillWindow()
})

onBeforeUnmount(() => {
  disposed = true
  clearTimeout(selectionTimer)
  cancelResize()
  cancelAnimationFrame(positionFrame)
  resizeObserver?.disconnect()
  viewport.value?.ownerDocument.removeEventListener('selectionchange', captureSelection)
  viewport.value?.ownerDocument.removeEventListener('pointerup', releasePointer)
})
</script>

<template>
  <div class="markdown-window-shell" @keydown="keydown">
    <div class="markdown-find-tools import-modern">
      <Button v-if="!findOpen" variant="ghost" size="sm" type="button" @click="openFind">
        <Search class="size-4" aria-hidden="true" />在 Markdown 中查找
      </Button>
      <form v-else ref="findForm" class="markdown-find-form" @submit.prevent="find(1)" @keydown.esc.stop.prevent="closeFind">
        <Input v-model="query" class="h-8 px-2 py-0" type="search" aria-label="查找 Markdown" placeholder="按源码查找全文" />
        <Button variant="ghost" size="sm" type="button" @click="find(-1)">上一处</Button>
        <Button variant="ghost" size="sm" type="submit">下一处</Button>
        <Button variant="ghost" size="sm" type="button" @click="closeFind">关闭查找</Button>
        <span v-if="findMessage" role="status">{{ findMessage }}</span>
        <Button v-if="findNeedsSource && findMatch" variant="ghost" size="sm" type="button" @click="emit('source', findMatch.from)">查看源码匹配</Button>
      </form>
    </div>
    <article
      ref="viewport"
      class="reader-markdown-preview reader-markdown-window"
      :style="{ fontSize: `${fontSize}px` }"
      tabindex="0"
      aria-label="Markdown 排版预览"
      data-windowed
      @scroll="rememberAnchor"
      @wheel.passive="cancelSeek"
      @pointerdown="trackPointer"
      @keyup="captureSelection"
      @contextmenu="capture(true)"
      @click="click"
      @copy="copySelection"
    >
      <div class="markdown-window-space" :style="{ height: `${totalHeight}px` }">
        <div
          v-for="(row, slot) in rows"
          :key="row.index"
          :ref="measure"
          class="markdown-window-row"
          :data-index="row.index"
          :data-reader-block="row.index"
          :style="{ transform: `translateY(${row.start}px)`, minHeight: shownBlocks[slot] ? undefined : `${row.size}px` }"
        >
          <template v-if="shownBlocks[slot]?.fallback || (shownBlocks[slot] && blocks[row.index]?.fallback)">
            <p>此结构较大，可在完整源码中阅读。</p>
            <Button type="button" size="sm" variant="outline" @click.stop="emit('source', blocks[row.index]!.from)">定位到完整源码</Button>
          </template>
          <div v-else-if="shownBlocks[slot]" v-html="shownBlocks[slot]?.html" />
        </div>
      </div>
      <p v-if="blocks.length === 0">此文档没有可排版的内容。</p>
    </article>
    <p v-if="selectionMessage || hasUnmapped" class="markdown-window-note" role="status">
      {{ selectionMessage || '当前视口有扩展内容无法精确映射，可在完整源码中阅读。' }}
    </p>
  </div>
</template>

<style scoped>
.markdown-window-shell { display: flex; flex: 1; flex-direction: column; min-width: 0; min-height: 0; }
.markdown-find-tools { flex: none; padding: 8px; border-bottom: 1px solid var(--border); }
.markdown-find-form { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 14px; line-height: 24px; }
.markdown-find-form [data-slot="input"] { flex: 1 1 160px; max-width: 320px; }
.reader-markdown-window { overflow-anchor: none; scrollbar-gutter: stable; padding-block: 0; }
.markdown-window-space { position: relative; }
.markdown-window-row { position: absolute; inset: 0 0 auto; display: flow-root; min-width: 0; padding-bottom: 8px; }
.markdown-window-row > div { display: flow-root; }
.markdown-window-note { flex: none; margin: 0; padding: 8px 16px; color: var(--warning); font-size: 12px; }
</style>
