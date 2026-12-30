<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, onUpdated, ref, shallowRef, watch } from 'vue'
import { Compartment, EditorSelection, EditorState, StateEffect, StateField, Text } from '@codemirror/state'
import { Decoration, EditorView, keymap, type DecorationSet } from '@codemirror/view'
import { defaultKeymap, history, historyKeymap, invertedEffects } from '@codemirror/commands'
import { markdown } from '@codemirror/lang-markdown'
import { Button } from '@/components/ui/button'
import ReaderMarkdownWindow from './ReaderMarkdownWindow.vue'
import type { ReaderAnnotation, ReaderLocation, ReaderSelection, TextRange } from '../../../electron/reader-contracts'
import {
  markdownRenderedSelection, markdownSourceSelection, renderReaderMarkdown,
  readerMarkdownBackgroundThreshold, readerMarkdownPreviewSourceLimit,
  type MarkdownProjection,
} from '../../domain/readerMarkdown'
import { startReaderMarkdownWork, type ReaderMarkdownBlock, type ReaderMarkdownPreviewPart } from '../../domain/readerMarkdownBackground'
import { readerAnnotationClasses, readerSelection, textOffsetIndex, type ReaderPreviewAnchor, type ReaderTextViewState } from '../../domain/readerText'

const props = withDefaults(defineProps<{
  text: string
  version: string
  format: 'plain' | 'markdown'
  editable: boolean
  annotations: ReaderAnnotation[]
  highlights?: TextRange[]
  fontSize?: number
  active?: boolean
  hideReadOnly?: boolean
}>(), { highlights: () => [], fontSize: 18, active: true, hideReadOnly: false })
const emit = defineEmits<{
  change: [text: string]
  'annotations-change': [annotations: ReaderAnnotation[]]
  selection: [selection: ReaderSelection]
  jump: [location: Pick<ReaderLocation, 'ranges' | 'textVersion'>]
}>()
const host = ref<HTMLElement | null>(null)
const preview = ref<HTMLElement | null>(null)
const windowed = ref<InstanceType<typeof ReaderMarkdownWindow> | null>(null)
const mode = ref<'source' | 'preview'>(props.format === 'markdown' && !props.editable
  && props.text.length < readerMarkdownBackgroundThreshold ? 'preview' : 'source')
const preserveLines = ref(false)
const content = ref(props.text)
const offsets = computed(() => textOffsetIndex(content.value))
const largeMarkdown = computed(() => props.format === 'markdown' && content.value.length >= readerMarkdownBackgroundThreshold)
const lastSelection = shallowRef<ReaderSelection>(readerSelection(props.text, []))
interface Mark { from: number; to: number; className: string; id?: string }
const marks = shallowRef<Mark[]>([])
const copyAnnotations = (annotations: ReaderAnnotation[]) => annotations.map(annotation => ({ ...annotation, ranges: annotation.ranges.map(range => ({ ...range })) }))
let workingAnnotations = copyAnnotations(props.annotations)
let view: EditorView | undefined
let observer: ResizeObserver | undefined
let applyingExternal = false
let disposed = false
let pendingState: Partial<ReaderTextViewState> | undefined
let drawnProjection: MarkdownProjection | undefined
const background = shallowRef<ReturnType<typeof startReaderMarkdownWork>>()
let selectionRevision = 0
let selectionTimer: ReturnType<typeof setTimeout> | undefined
let previewRevision = 0
let pendingPreviewJump: TextRange | undefined
let previewScrollTop = 0
let previewAnchor: ReaderPreviewAnchor | undefined
const backgroundIndex = shallowRef<ReaderMarkdownBlock[]>()
const previewBusy = ref(false)
const previewMessage = ref('')
const readOnly = new Compartment(), language = new Compartment(), wrapping = new Compartment(), typography = new Compartment()
const replaceMarks = StateEffect.define<Mark[]>()
const accessibleContent = () => EditorView.contentAttributes.of({ 'aria-label': props.editable ? '正文校对编辑器' : '正文源码阅读', tabindex: '0' })
const replaceAnnotations = StateEffect.define<ReaderAnnotation[]>()
const annotationField = StateField.define<ReaderAnnotation[]>({
  create: () => copyAnnotations(workingAnnotations),
  update(value, transaction) {
    let result = value
    if (transaction.docChanged && value.length) {
      const previousIndex = textOffsetIndex(transaction.startState.doc.toString())
      const nextText = transaction.newDoc.toString(), nextIndex = textOffsetIndex(nextText)
      result = value.map(annotation => {
        let touched = false
        const ranges = annotation.ranges.flatMap(range => {
          const from = previousIndex.toUtf16(range.start), to = previousIndex.toUtf16(range.end)
          touched ||= Boolean(transaction.changes.touchesRange(from, to))
          const start = transaction.changes.mapPos(from, 1), end = transaction.changes.mapPos(to, -1)
          return end > start ? [{ start: nextIndex.toCodePoint(start), end: nextIndex.toCodePoint(end) }] : []
        })
        const status: ReaderAnnotation['status'] = !ranges.length ? 'orphaned' : touched ? 'needs_review' : annotation.status
        // A lost/edited quotation remains evidence for manual review. Do not
        // replace it with an empty string or a different surviving fragment.
        return { ...annotation, ...(status === 'resolved' ? readerSelection(nextText, ranges) : { ranges }), status }
      })
    }
    for (const effect of transaction.effects) if (effect.is(replaceAnnotations)) result = copyAnnotations(effect.value)
    return result
  },
})
const markField = StateField.define<DecorationSet>({
  create: () => Decoration.none,
  update(value, transaction) {
    let next = value.map(transaction.changes)
    for (const effect of transaction.effects) if (effect.is(replaceMarks)) {
      next = Decoration.set(effect.value.filter(mark => mark.to > mark.from).map(mark => Decoration.mark({
        class: mark.className, ...(mark.id ? { attributes: { 'data-reader-annotation': mark.id } } : {}),
      }).range(mark.from, mark.to)), true)
    }
    return next
  },
  provide: field => EditorView.decorations.from(field),
})
const projectionMarks = computed(() => {
  const index = offsets.value
  return marks.value.map(mark => ({
    ranges: [{ start: index.toCodePoint(mark.from), end: index.toCodePoint(mark.to) }], className: mark.className, id: mark.id,
  }))
})
const projection = computed(() => renderReaderMarkdown(content.value, projectionMarks.value))
const visiblePreview = computed(() => largeMarkdown.value ? undefined : projection.value)
function markdownWork() {
  return background.value ??= startReaderMarkdownWork(content.value)
}
function stopMarkdownWork() {
  selectionRevision++
  previewRevision++
  clearTimeout(selectionTimer)
  pendingPreviewJump = undefined
  background.value?.stop()
  background.value = undefined
  backgroundIndex.value = undefined
  previewBusy.value = false
  drawnProjection = undefined
}
function setSelection(selection: ReaderSelection) {
  lastSelection.value = selection
  emit('selection', selection)
}
function clearSelection() {
  if (lastSelection.value.ranges.length) setSelection(readerSelection(content.value, []))
}
function acceptWindowSelection(selection: ReaderSelection | undefined) {
  if (selection?.ranges.length) setSelection(selection)
  else clearSelection()
}
function showPreview() {
  previewMessage.value = ''
  if (content.value.length > readerMarkdownPreviewSourceLimit) {
    previewMessage.value = '此 Markdown 超出排版预览大小，可继续阅读完整源码。'
    return
  }
  mode.value = 'preview'
}

function showSourceAt(offset: number) {
  mode.value = 'source'
  void nextTick(() => {
    const position = Math.min(offset, view?.state.doc.length ?? 0)
    view?.dispatch({ selection: EditorSelection.cursor(position), effects: EditorView.scrollIntoView(position, { y: 'start' }) })
    view?.focus()
  })
}

function windowFailure(reason: unknown) {
  if (!props.active || mode.value !== 'preview') return
  mode.value = 'source'
  previewMessage.value = reason instanceof Error ? reason.message : String(reason)
}

function fontTheme() {
  return EditorView.theme({
    '&': { height: '100%', fontSize: `${Math.max(14, Math.min(28, props.fontSize))}px`, color: 'var(--foreground)' },
    '.cm-scroller': { overflow: 'auto', overscrollBehavior: 'contain', fontFamily: 'var(--font-serif)', lineHeight: '1.8' },
    '.cm-content': { padding: '16px', minHeight: '100%', caretColor: 'var(--primary)' },
    '.cm-content::selection, .cm-content ::selection': { backgroundColor: 'var(--accent)', color: 'var(--accent-foreground)' },
    '&.cm-focused': { outline: '2px solid var(--ring)', outlineOffset: '-2px' },
    '.cm-cursor': { borderLeftColor: 'var(--primary)' },
    '.cm-selectionBackground': { backgroundColor: 'var(--accent)' },
    '.cm-activeLine': { backgroundColor: 'transparent' },
  })
}

function initialState(text: string) {
  return EditorState.create({
    doc: Text.of(text.split('\n')),
    extensions: [
      EditorState.lineSeparator.of('\n'), history(), keymap.of([...defaultKeymap, ...historyKeymap]), markField, annotationField,
      invertedEffects.of(transaction => transaction.docChanged ? [replaceAnnotations.of(transaction.startState.field(annotationField))] : []),
      readOnly.of([EditorState.readOnly.of(!props.editable), EditorView.editable.of(props.editable), accessibleContent()]),
      language.of(props.format === 'markdown' && props.active && mode.value === 'source' && !largeMarkdown.value ? markdown() : []),
      wrapping.of(preserveLines.value ? [] : EditorView.lineWrapping), typography.of(fontTheme()),
      EditorView.updateListener.of(update => {
        if (update.docChanged) {
          workingAnnotations = update.state.field(annotationField)
          const nextText = update.state.doc.toString()
          const searchMarks = marks.value.filter(mark => !mark.id).map(mark => ({
            ...mark, from: update.changes.mapPos(mark.from, 1), to: update.changes.mapPos(mark.to, -1),
          })).filter(mark => mark.to > mark.from)
          content.value = nextText
          marks.value = [...searchMarks, ...workingAnnotations.filter(annotation => annotation.status === 'resolved')
            .flatMap(annotation => annotation.ranges.map(range => ({ from: offsets.value.toUtf16(range.start), to: offsets.value.toUtf16(range.end), className: readerAnnotationClasses(annotation.kind, annotation.color), id: annotation.id })))]
          if (!applyingExternal) {
            emit('annotations-change', copyAnnotations(workingAnnotations))
            emit('change', content.value)
          }
          const state = update.state
          queueMicrotask(() => { if (view?.state === state) view.dispatch({ effects: replaceMarks.of(marks.value) }) })
        }
        if (update.selectionSet || update.docChanged) emitSourceSelection()
      }),
    ],
  })
}

function applyAnnotations() {
  if (!view) return
  const index = offsets.value
  marks.value = [
    ...props.annotations.filter(annotation => annotation.status === 'resolved' && annotation.textVersion === props.version)
      .flatMap(annotation => annotation.ranges.map(range => ({
        from: index.toUtf16(range.start), to: index.toUtf16(range.end),
        className: readerAnnotationClasses(annotation.kind, annotation.color), id: annotation.id,
      }))),
    ...props.highlights.map(range => ({ from: index.toUtf16(range.start), to: index.toUtf16(range.end), className: 'reader-search-hit' })),
  ]
  view.dispatch({ effects: [replaceMarks.of(marks.value), replaceAnnotations.of(copyAnnotations(props.annotations))] })
}

function emitSourceSelection() {
  if (!view || applyingExternal || !props.active || mode.value !== 'source') return
  const revision = ++selectionRevision
  clearTimeout(selectionTimer)
  const nonempty = view.state.selection.ranges.filter(range => !range.empty)
  if (!nonempty.length) { clearSelection(); return }
  const index = offsets.value
  const ranges = nonempty
    .map(range => ({ start: index.toCodePoint(range.from), end: index.toCodePoint(range.to) }))
  if (!largeMarkdown.value) {
    setSelection(props.format === 'markdown' ? markdownSourceSelection(projection.value, ranges) : readerSelection(content.value, ranges))
    return
  }
  if (content.value.length > readerMarkdownPreviewSourceLimit) {
    setSelection(readerSelection(content.value, ranges))
    previewMessage.value = '此 Markdown 超出排版预览大小，标记将使用所选源码原文。'
    return
  }
  clearSelection()
  selectionTimer = setTimeout(async () => {
    try {
      const selected = await markdownWork().run('sourceSelection', { ranges })
      if (revision === selectionRevision) setSelection(selected)
    } catch (error) {
      if (revision === selectionRevision) previewMessage.value = error instanceof Error ? error.message : String(error)
    }
  }, 75)
}

function offsetWithin(element: Element, container: Node, offset: number) {
  const range = element.ownerDocument.createRange()
  range.selectNodeContents(element)
  range.setEnd(container, offset)
  return range.toString().length
}

function capturePreviewSelection() {
  const selected = preview.value?.ownerDocument.getSelection()
  if (!preview.value || !selected?.rangeCount || selected.isCollapsed) { clearSelection(); return }
  if (drawnProjection?.source !== content.value) return
  const range = selected.getRangeAt(0)
  if (!preview.value.contains(range.commonAncestorContainer)) return
  const parts: ReaderMarkdownPreviewPart[] = []
  for (const leaf of preview.value.querySelectorAll<HTMLElement>('[data-reader-leaf]')) {
    if (!range.intersectsNode(leaf)) continue
    parts.push({
      leafId: leaf.dataset.readerLeaf!,
      from: leaf.contains(range.startContainer) ? offsetWithin(leaf, range.startContainer, range.startOffset) : 0,
      to: leaf.contains(range.endContainer) ? offsetWithin(leaf, range.endContainer, range.endOffset) : (leaf.textContent?.length ?? 0),
    })
  }
  setSelection(markdownRenderedSelection(drawnProjection, parts, selected.toString()))
}

function clickPreview(event: MouseEvent) {
  const element = event.target instanceof Element ? event.target : null
  if (element?.closest('a')) event.preventDefault()
  const id = element?.closest<HTMLElement>('[data-reader-annotation]')?.dataset.readerAnnotation?.split(' ')[0]
  if (id) jumpToAnnotation(id)
}
function jumpToAnnotation(id: string) {
  const annotation = props.annotations.find(item => item.id === id)
  if (annotation) emit('jump', { ranges: annotation.ranges, textVersion: props.version })
}

function getViewState(): ReaderTextViewState {
  const index = offsets.value
  const anchor = windowed.value?.getAnchor() ?? previewAnchor
  return {
    mode: mode.value, scrollTop: view?.scrollDOM.scrollTop ?? 0, scrollLeft: view?.scrollDOM.scrollLeft ?? 0,
    previewScrollTop: windowed.value?.getScrollTop() ?? preview.value?.scrollTop ?? previewScrollTop,
    ...(anchor ? { previewAnchor: anchor } : {}), preserveLines: preserveLines.value,
    selection: { anchor: index.toCodePoint(view?.state.selection.main.anchor ?? 0), head: index.toCodePoint(view?.state.selection.main.head ?? 0) },
  }
}

async function setViewState(state: Partial<ReaderTextViewState>) {
  pendingState = state
  if (!view) return
  if (state.mode === 'source') mode.value = 'source'
  else if (state.mode === 'preview' && props.format === 'markdown') showPreview()
  previewAnchor = state.previewAnchor
  if (state.preserveLines !== undefined) preserveLines.value = state.preserveLines
  previewScrollTop = Math.max(0, Number(state.previewScrollTop) || 0)
  await nextTick()
  if (!view || disposed) return
  if (state.selection) {
    const index = offsets.value
    view.dispatch({ selection: EditorSelection.single(index.toUtf16(state.selection.anchor), index.toUtf16(state.selection.head)) })
  }
  view.scrollDOM.scrollTop = Math.max(0, Number(state.scrollTop) || 0)
  view.scrollDOM.scrollLeft = Math.max(0, Number(state.scrollLeft) || 0)
  if (preview.value) preview.value.scrollTop = previewScrollTop
  windowed.value?.restore(previewAnchor, previewScrollTop)
  view.requestMeasure()
  pendingState = undefined
}

async function jumpTo(ranges: TextRange[]) {
  if (!ranges.length || !view) return
  const index = offsets.value, first = ranges[0]!
  view.dispatch({
    selection: EditorSelection.single(index.toUtf16(first.start), index.toUtf16(first.end)),
    scrollIntoView: mode.value === 'source',
  })
  if (mode.value === 'preview') {
    if (largeMarkdown.value) {
      if (windowed.value) await locateBackground(first)
      else pendingPreviewJump = first
      return
    }
    await nextTick()
    const from = index.toUtf16(first.start), to = index.toUtf16(first.end)
    const leaf = projection.value.leaves.find(item => item.units.some(unit => unit.sourceFrom < to && unit.sourceTo > from))
    if(leaf&&preview.value){
      const element=preview.value.querySelector(`[data-reader-leaf="${leaf.id}"]`)
      if(element){
        const unit=leaf.units.find(item=>item.sourceFrom<to&&item.sourceTo>from)!
        let offset=unit.from+(unit.literal?Math.max(0,from-unit.sourceFrom):0)
        const walker=document.createTreeWalker(element,NodeFilter.SHOW_TEXT)
        let node:Node|null,rect=element.getBoundingClientRect()
        while((node=walker.nextNode())){
          const length=node.textContent?.length??0
          if(offset>length){offset-=length;continue}
          const range=document.createRange();range.setStart(node,Math.min(offset,length));range.setEnd(node,Math.min(offset+1,length))
          rect=range.getBoundingClientRect();break
        }
        const viewport=preview.value.getBoundingClientRect()
        preview.value.scrollTop+=rect.top-viewport.top-(preview.value.clientHeight-Math.min(rect.height,32))/2
      }
    }
    else {mode.value='source';view.dispatch({scrollIntoView:true})}
  }
}

let backgroundJump=0
async function locateBackground(range: TextRange) {
  const current=++backgroundJump
  try {
    const located=await windowed.value?.jumpTo(range)
    if(located===false&&current===backgroundJump&&props.active&&mode.value==='preview') {
      mode.value='source';view?.dispatch({scrollIntoView:true})
    }
  } catch { /* A subsequent tab or mode can cancel the position lookup. */ }
}

function flush() { return content.value }
function focus() { if (mode.value === 'source') view?.focus(); else if (windowed.value) windowed.value.focus(); else preview.value?.focus() }
function togglePreserveLines() { preserveLines.value = !preserveLines.value }
function getCursorOffset() {
  return mode.value === 'source' && view ? offsets.value.toCodePoint(view.state.selection.main.head) : undefined
}
defineExpose({ getViewState, setViewState, flush, focus, jumpTo, preserveLines, togglePreserveLines, getCursorOffset, getSelection: () => lastSelection.value })

onMounted(() => {
  if (!host.value) return
  view = new EditorView({ parent: host.value, state: initialState(content.value) })
  applyAnnotations()
  if (typeof ResizeObserver !== 'undefined') {
    observer = new ResizeObserver(() => view?.requestMeasure())
    observer.observe(host.value)
  }
  if (pendingState) void setViewState(pendingState)
  if (props.active && mode.value === 'preview' && !largeMarkdown.value) drawnProjection = projection.value
})
onUpdated(() => { if (props.active && mode.value === 'preview' && !largeMarkdown.value) drawnProjection = projection.value })
onBeforeUnmount(() => { disposed = true; stopMarkdownWork(); observer?.disconnect(); view?.destroy(); view = undefined })
watch(() => props.text, text => {
  if (text === content.value || !view) return
  applyingExternal = true
  workingAnnotations = copyAnnotations(props.annotations)
  if (text.length >= readerMarkdownBackgroundThreshold && content.value.length < readerMarkdownBackgroundThreshold)
    mode.value = 'source'
  previewScrollTop = 0
  previewAnchor = undefined
  content.value = text
  view.setState(initialState(text))
  applyAnnotations()
  lastSelection.value = readerSelection(text, [])
  applyingExternal = false
})
watch(() => [props.annotations, props.highlights, props.version], () => {
  workingAnnotations = copyAnnotations(props.annotations)
  applyAnnotations()
}, { deep: true })
watch(() => props.editable, editable => {
  view?.dispatch({ effects: readOnly.reconfigure([EditorState.readOnly.of(!editable), EditorView.editable.of(editable), accessibleContent()]) })
  if (editable) mode.value = 'source'
})
watch([() => props.format, largeMarkdown, () => props.active, mode], ([format, large, active, currentMode]) => {
  view?.dispatch({ effects: language.reconfigure(format === 'markdown' && active && !large && currentMode === 'source' ? markdown() : []) })
  if (format === 'plain') mode.value = 'source'
})
watch(() => props.fontSize, () => view?.dispatch({ effects: typography.reconfigure(fontTheme()) }))
watch(preserveLines, preserve => view?.dispatch({ effects: wrapping.reconfigure(preserve ? [] : EditorView.lineWrapping) }))
watch(mode, async value => { await nextTick(); if (value === 'source') view?.requestMeasure() })
watch(preview, element => { if (element) element.scrollTop = previewScrollTop }, { flush: 'post' })
watch([() => props.active, mode, () => props.format, content], ([, , format, text], [, previousMode, previousFormat, previousText]) => {
  if (previousMode === 'preview' && text === previousText && format === previousFormat && windowed.value) {
    previewAnchor = windowed.value.getAnchor() ?? previewAnchor
    previewScrollTop = windowed.value.getScrollTop()
  }
  stopMarkdownWork()
  clearSelection()
  previewMessage.value = ''
}, { flush: 'sync' })
watch([() => props.active, mode, largeMarkdown, content], async ([active, currentMode, large]) => {
  if (!active || currentMode !== 'preview' || !large) return
  const current = ++previewRevision
  previewBusy.value = true
  try {
    const result = await markdownWork().run('windowIndex', null)
    if (current !== previewRevision) return
    backgroundIndex.value = result
    await nextTick()
    if (current !== previewRevision) return
    const jump = pendingPreviewJump
    pendingPreviewJump = undefined
    if (jump) await locateBackground(jump)
    else windowed.value?.restore(previewAnchor, previewScrollTop)
  } catch (error) {
    if (current !== previewRevision) return
    windowFailure(error)
  } finally {
    if (current === previewRevision) previewBusy.value = false
  }
}, { immediate: true, flush: 'post' })
</script>

<template>
  <section
    class="reader-text-kernel"
    :data-format="format"
  >
    <nav
      v-if="format === 'markdown' || (!editable && !hideReadOnly)"
      class="reader-text-tools import-modern"
      aria-label="正文显示方式"
    >
      <template v-if="format === 'markdown'">
        <Button
          type="button"
          variant="ghost"
          size="sm"
          :aria-pressed="mode === 'source'"
          @click="mode = 'source'"
        >Markdown 源码</Button>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          :aria-pressed="mode === 'preview'"
          @click="showPreview"
        >排版预览</Button>
      </template>
      <span
        v-if="!editable && !hideReadOnly"
        class="reader-text-hint"
      >只读</span>
    </nav>
    <div
      v-show="mode === 'source'"
      ref="host"
      class="reader-editor-host"
    />
    <article
      v-if="active && format === 'markdown' && mode === 'preview' && visiblePreview"
      ref="preview"
      class="reader-markdown-preview"
      :style="{ fontSize: `${fontSize}px` }"
      tabindex="0"
      aria-label="Markdown 排版预览"
      @mouseup="capturePreviewSelection"
      @keyup="capturePreviewSelection"
      @click="clickPreview"
      @scroll="previewScrollTop = ($event.currentTarget as HTMLElement).scrollTop"
      v-html="visiblePreview.html"
    />
    <ReaderMarkdownWindow
      v-if="active && format === 'markdown' && mode === 'preview' && backgroundIndex && background"
      ref="windowed"
      :blocks="backgroundIndex"
      :work="background"
      :marks="projectionMarks"
      :font-size="fontSize"
      @selection="acceptWindowSelection"
      @source="showSourceAt"
      @annotation="jumpToAnnotation"
      @failure="windowFailure"
    />
    <p
      v-if="active && (previewBusy || previewMessage)"
      class="reader-projection-note"
      role="status"
    >{{ previewMessage || '正在生成排版预览…' }}</p>
    <p
      v-else-if="active && format === 'markdown' && mode === 'preview' && visiblePreview?.unmappedLeaves"
      class="reader-projection-note"
      role="status"
    >部分扩展内容暂不能建立精确文字标记；原文仍可阅读。</p>
  </section>
</template>

<style scoped>
.reader-text-kernel { display: flex; flex: 1; flex-direction: column; min-width: 0; min-height: 0; height: 100%; background: var(--card); color: var(--foreground); }
.reader-text-tools { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; flex: none; padding: 8px; border-bottom: 1px solid var(--border); font-family: var(--font-sans); }
.reader-text-tools [aria-pressed="true"] { background: var(--accent); color: var(--accent-foreground); }
.reader-text-hint { color: var(--muted-foreground); font-size: 12px; }
.reader-editor-host { flex: 1; min-width: 0; min-height: 0; overflow: clip; }
.reader-markdown-preview:not([data-windowed]) { padding-block: 16px; }
.reader-projection-note { flex: none; margin: 0; padding: 8px 16px; color: var(--warning); font-size: 12px; }
</style>
