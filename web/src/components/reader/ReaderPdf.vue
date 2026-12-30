<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { getDocument, GlobalWorkerOptions, TextLayer, type PDFDocumentLoadingTask, type PDFDocumentProxy, type PDFPageProxy, type RenderTask } from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.mjs?url'
import '../../pdf-text-layer.css'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Slider } from '@/components/ui/slider'
import { createPdfRangeTransport, DEFAULT_PDF_RANGE_CHUNK_SIZE } from '@/domain/pdfRange'

const props = withDefaults(defineProps<{ url: string; page?: number; pageCount?: number; linked?: boolean; resizing?: boolean }>(), { page: 1 })
const emit = defineEmits<{ 'page-change': [page: number]; error: [message: string]; loaded: [value: { pageCount: number }] }>()
const viewport = ref<HTMLElement | null>(null), frameHost = ref<HTMLElement | null>(null)
const loading = ref(true), error = ref(''), currentPage = ref(props.page), count = ref(props.pageCount ?? 0)
const frameVisible = ref(false), renderError = ref('')
const zoom = ref(1), fitWidth = ref(true), pageWidth = ref(0), pageHeight = ref(0)
const renderedZoom = ref(1)
const minZoom = 25, maxZoom = 400
const zoomPercent = computed(() => Math.round((fitWidth.value ? renderedZoom.value : zoom.value) * 100))
const sliderPercent = computed(() => Math.max(minZoom, Math.min(maxZoom, zoomPercent.value)))
let loadingTask: PDFDocumentLoadingTask | undefined, document: PDFDocumentProxy | undefined
let sourceAbort: AbortController | undefined
let rangeTransport: Awaited<ReturnType<typeof createPdfRangeTransport>> | undefined
interface PageFrame {
  source: PDFDocumentProxy
  pageNo: number
  canvas: HTMLCanvasElement
  text: HTMLDivElement
  layer?: TextLayer
  task?: RenderTask
  fitWidth: number | null
  scale: number
  outputScale: number
}
let displayedFrame: PageFrame | undefined, stagingFrame: PageFrame | undefined
let cachedPage: { source: PDFDocumentProxy; pageNo: number; proxy: PDFPageProxy } | undefined
let observer: ResizeObserver | undefined
let resizeTimer: number | undefined
let widthSequence = 0
const resizeQuietMs = 120
let zoomFrame = 0
let loadSequence = 0, renderSequence = 0, disposed = false
interface PdfViewState { page: number; zoom: number; fitWidth: boolean; scrollTop: number; scrollLeft: number }
let pendingState: Partial<PdfViewState> | undefined

// PDF.js (Apache-2.0): worker, fonts, CMaps and decoders are build assets.
// Never resolve runtime resources against a CDN or a remote PDF's origin.
GlobalWorkerOptions.workerSrc = workerUrl
const binaryAssets = import.meta.glob<string>([
  '../../../node_modules/pdfjs-dist/cmaps/*.bcmap',
  '../../../node_modules/pdfjs-dist/standard_fonts/*.{pfb,ttf}',
  '../../../node_modules/pdfjs-dist/wasm/*.{wasm,js}',
], { query: '?url', import: 'default', eager: true })
class LocalPdfBinaryDataFactory {
  async fetch({ kind, filename }: { kind: string; filename: string }) {
    const directory = ({ cMapUrl: 'cmaps', standardFontDataUrl: 'standard_fonts', wasmUrl: 'wasm' } as Record<string, string>)[kind]
    const entry = Object.entries(binaryAssets).find(([path]) => directory && path.endsWith(`/${directory}/${filename}`))
    if (!entry) throw new Error(`PDF 运行资源不可用：${filename}`)
    const response = await fetch(entry[1])
    if (!response.ok) throw new Error(`PDF 运行资源未能载入：${filename}`)
    return new Uint8Array(await response.arrayBuffer())
  }
}

function cancelRender() {
  renderSequence++
  stagingFrame?.task?.cancel()
  stagingFrame?.layer?.cancel()
}
function cancelFitResize() {
  window.clearTimeout(resizeTimer)
  resizeTimer = undefined
}
function releaseFrame(frame: PageFrame | undefined) {
  if (!frame) return
  frame.layer?.cancel()
  frame.layer = undefined
  // PDF.js does not own our canvas backing bitmap.
  frame.canvas.width = 0
  frame.canvas.height = 0
  frame.text.replaceChildren()
}
function clearDisplayedFrame() {
  frameVisible.value = false
  releaseFrame(displayedFrame)
  displayedFrame = undefined
}
function scheduleFitResize(width: number) {
  cancelFitResize()
  if (props.resizing || !width || !fitWidth.value || !document ||
      displayedFrame?.source !== document || displayedFrame.pageNo !== currentPage.value ||
      (displayedFrame.fitWidth !== null && Math.abs(width - displayedFrame.fitWidth) < 1)) return
  resizeTimer = window.setTimeout(() => {
    resizeTimer = undefined
    if (fitWidth.value && Math.abs((viewport.value?.clientWidth ?? 0) - width) < 1)
      void renderPage(width)
  }, resizeQuietMs)
}
async function destroyDocument() {
  cancelFitResize()
  cancelAnimationFrame(zoomFrame)
  zoomFrame = 0
  cancelRender()
  const task = loadingTask, activeRender = stagingFrame?.task
  loadingTask = undefined
  sourceAbort?.abort()
  sourceAbort = undefined
  rangeTransport?.abort()
  rangeTransport = undefined
  document = undefined
  cachedPage = undefined
  clearDisplayedFrame()
  await Promise.allSettled([activeRender?.promise, task?.destroy()])
}
function message(reason: unknown) { return reason instanceof Error ? reason.message : String(reason) }

async function load() {
  const ticket = ++loadSequence
  await destroyDocument()
  if (disposed || ticket !== loadSequence) return
  error.value = ''
  renderError.value = ''
  loading.value = true
  count.value = props.pageCount ?? 0
  let rangeFailure: unknown
  try {
    const controller = new AbortController()
    sourceAbort = controller
    const transport = await createPdfRangeTransport(props.url, {
      signal: controller.signal,
      onError: (reason: unknown) => {
        if (disposed || ticket !== loadSequence || rangeFailure) return
        rangeFailure = reason
        error.value = `PDF 未能载入：${message(reason)}`
        loading.value = false
        emit('error', error.value)
        void destroyDocument()
      },
    })
    if (disposed || ticket !== loadSequence) { transport.abort(); return }
    rangeTransport = transport
    const task = getDocument({
      url: props.url, enableXfa: false, useWorkerFetch: false,
      BinaryDataFactory: LocalPdfBinaryDataFactory, cMapPacked: true, useSystemFonts: true,
      range: transport, rangeChunkSize: DEFAULT_PDF_RANGE_CHUNK_SIZE,
      disableAutoFetch: true, disableStream: true,
    })
    loadingTask = task
    const pdf = await task.promise
    if (disposed || ticket !== loadSequence) { await task.destroy(); return }
    document = pdf
    count.value = pdf.numPages
    const requestedPage = Math.max(1, Math.trunc(props.page) || 1)
    currentPage.value = props.linked ? requestedPage : Math.min(pdf.numPages, requestedPage)
    if (!props.linked && currentPage.value !== props.page) emit('page-change', currentPage.value)
    emit('loaded', { pageCount: pdf.numPages })
    await nextTick()
    await renderPage()
  } catch (reason) {
    if (disposed || ticket !== loadSequence || rangeFailure) return
    error.value = `PDF 未能载入：${message(reason)}`
    loading.value = false
    emit('error', error.value)
    await destroyDocument()
  }
}

async function renderPage(resizeWidth?: number) {
  const source = document, host = frameHost.value, scroller = viewport.value
  if (!source || !host || !scroller || disposed) return
  const pageNo = currentPage.value
  const previous = stagingFrame
  const samePage = displayedFrame?.source === source && displayedFrame.pageNo === pageNo
  if (resizeWidth !== undefined && (!samePage || !fitWidth.value)) return
  if (resizeWidth === undefined) cancelFitResize()
  cancelAnimationFrame(zoomFrame)
  zoomFrame = 0
  cancelRender()
  const ticket = renderSequence
  const resizeTicket = widthSequence
  const isCurrent = () => !disposed && ticket === renderSequence && document === source &&
    currentPage.value === pageNo && frameHost.value === host &&
    (resizeWidth === undefined || (fitWidth.value && resizeTicket === widthSequence &&
      Math.abs(scroller.clientWidth - resizeWidth) < 1))
  if (!samePage) clearDisplayedFrame()
  loading.value = !samePage
  error.value = ''
  renderError.value = ''
  let readingPage = true
  let next: PageFrame | undefined
  try {
    await previous?.task?.promise.catch(() => undefined)
    if (!isCurrent()) return
    if (props.linked && pageNo > source.numPages) {
      throw new Error(`原件中没有第 ${pageNo} 页。`)
    }
    let page: PDFPageProxy
    if (cachedPage?.source === source && cachedPage.pageNo === pageNo) page = cachedPage.proxy
    else {
      page = await source.getPage(pageNo)
      if (!isCurrent()) return
      cachedPage?.proxy.cleanup()
      cachedPage = { source, pageNo, proxy: page }
    }
    readingPage = false
    const intrinsic = page.getViewport({ scale: 1 })
    const width = fitWidth.value ? (resizeWidth ?? scroller.clientWidth) : null
    const scale = width === null ? zoom.value : Math.min(maxZoom / 100, Math.max(160, width - 32) / intrinsic.width)
    const outputScale = Math.min(2, window.devicePixelRatio || 1)
    if (resizeWidth !== undefined && displayedFrame && displayedFrame.scale === scale &&
        displayedFrame.outputScale === outputScale) {
      displayedFrame.fitWidth = width
      return
    }
    const pageViewport = page.getViewport({ scale })
    // Stage both layers outside the live frame. Resizing its canvas in place
    // would erase the last usable bitmap before the replacement finishes.
    const target = host.ownerDocument.createElement('canvas')
    target.style.display = 'block'
    target.setAttribute('aria-label', 'PDF 页面图像')
    target.style.width = `${pageViewport.width}px`
    target.style.height = `${pageViewport.height}px`
    target.width = Math.max(1, Math.floor(pageViewport.width * outputScale))
    target.height = Math.max(1, Math.floor(pageViewport.height * outputScale))
    const text = host.ownerDocument.createElement('div')
    text.className = 'textLayer'
    text.style.setProperty('--scale-factor', String(scale))
    text.style.setProperty('--total-scale-factor', String(scale * (page.userUnit || 1)))
    next = { source, pageNo, canvas: target, text, fitWidth: width, scale, outputScale }
    stagingFrame = next
    const context = target.getContext('2d')
    if (!context) throw new Error('当前环境无法创建 PDF 画布。')
    next.task = page.render({ canvas: target, canvasContext: context, viewport: pageViewport,
      ...(outputScale === 1 ? {} : { transform: [outputScale, 0, 0, outputScale, 0, 0] }) })
    await next.task.promise
    if (!isCurrent()) return
    next.layer = new TextLayer({ textContentSource: page.streamTextContent(), container: text, viewport: pageViewport })
    await next.layer.render()
    if (!isCurrent()) return
    next.task = undefined
    host.replaceChildren(target, text)
    releaseFrame(displayedFrame)
    displayedFrame = next
    frameVisible.value = true
    renderedZoom.value = scale
    pageWidth.value = pageViewport.width
    pageHeight.value = pageViewport.height
    if (pendingState) {
      const position = pendingState
      pendingState = undefined
      await nextTick()
      if (displayedFrame === next && !disposed) {
        scroller.scrollTop = Math.max(0, Number(position.scrollTop) || 0)
        scroller.scrollLeft = Math.max(0, Number(position.scrollLeft) || 0)
      }
    }
    // An initial render may have finished after a width change arrived.
    if (resizeWidth === undefined && displayedFrame === next) scheduleFitResize(scroller.clientWidth)
  } catch (reason) {
    if (!isCurrent() || message(reason).includes('cancelled')) return
    const detail = `${samePage ? 'PDF 显示调整失败' : 'PDF 页面未能显示'}：${message(reason)}`
    if (readingPage) {
      error.value = detail
      emit('error', detail)
    } else renderError.value = detail
  } finally {
    if (next && displayedFrame !== next) releaseFrame(next)
    if (stagingFrame === next) stagingFrame = undefined
    if (ticket === renderSequence) loading.value = false
  }
}

function goPage(value: number, notify = true) {
  const requestedPage = Math.max(1, Math.trunc(Number(value)) || 1)
  const page = props.linked ? requestedPage : Math.min(count.value || requestedPage, requestedPage)
  if (page === currentPage.value) return false
  currentPage.value = page
  if (viewport.value) { viewport.value.scrollTop = 0; viewport.value.scrollLeft = 0 }
  if (notify && !props.linked) emit('page-change', page)
  void renderPage()
  return true
}

function stepPage(delta: -1 | 1) {
  if (props.linked || !document || disposed) return false
  return goPage(currentPage.value + delta)
}

function setZoom(value: number[] | undefined) {
  const percent = value?.[0]
  if (!count.value || percent === undefined || !Number.isFinite(percent)) return
  const scale = Math.max(minZoom, Math.min(maxZoom, percent)) / 100
  if (!fitWidth.value && zoom.value === scale) return
  fitWidth.value = false
  cancelFitResize()
  zoom.value = scale
  if (zoomFrame) return
  zoomFrame = requestAnimationFrame(() => {
    zoomFrame = 0
    void renderPage()
  })
}
function wheel(event: WheelEvent) {
  if (!event.ctrlKey) return
  event.preventDefault()
  if (!event.deltaY) return
  const scale = fitWidth.value ? renderedZoom.value : zoom.value
  setZoom([Math.round(scale * (event.deltaY < 0 ? 1.1 : 1 / 1.1) * 20) * 5])
}
function fit() { fitWidth.value = true; void renderPage() }
function getViewState(): PdfViewState {
  return { page: currentPage.value, zoom: zoom.value, fitWidth: fitWidth.value, scrollTop: viewport.value?.scrollTop ?? 0, scrollLeft: viewport.value?.scrollLeft ?? 0 }
}
async function setViewState(state: Partial<PdfViewState>) {
  pendingState = state
  zoom.value = Math.max(minZoom / 100, Math.min(maxZoom / 100, Number(state.zoom) || 1))
  fitWidth.value = state.fitWidth !== false
  if (state.page !== undefined && !props.linked) currentPage.value = Math.max(1, Math.min(count.value || state.page, Math.trunc(state.page) || 1))
  await nextTick()
  await renderPage()
}
async function destroy() { disposed = true; loadSequence++; observer?.disconnect(); await destroyDocument() }
defineExpose({ getViewState, setViewState, destroy, stepPage, focus: () => viewport.value?.focus() })
onMounted(() => {
  if (typeof ResizeObserver !== 'undefined' && viewport.value) {
    let previousWidth = viewport.value.clientWidth
    observer = new ResizeObserver(() => {
      const width = viewport.value?.clientWidth ?? 0
      if (Math.abs(width - previousWidth) < 1) return
      previousWidth = width
      widthSequence++
      scheduleFitResize(width)
    })
    observer.observe(viewport.value)
  }
  void load()
})
// A slow splitter gesture can pause longer than the normal resize debounce.
// Hold the same-page bitmap until release. Explicit page/zoom changes still render.
watch(() => props.resizing, dragging => {
  if (dragging) {
    widthSequence++
    cancelFitResize()
  } else {
    scheduleFitResize(viewport.value?.clientWidth ?? 0)
  }
}, { flush: 'post' })
watch(() => props.url, () => { currentPage.value = props.page; void load() })
watch(() => props.page, value => { if (value !== currentPage.value) goPage(value, false) })
onBeforeUnmount(() => { void destroy() })
</script>

<template>
  <section class="reader-pdf-kernel">
    <nav
      v-if="!linked"
      class="reader-pdf-tools"
      aria-label="PDF 原件阅读"
    >
      <Button
        type="button"
        variant="ghost"
        size="sm"
        :disabled="currentPage <= 1 || !count"
        @click="stepPage(-1)"
      >上一页</Button>
      <label>
        原件页
        <Input
          :model-value="currentPage"
          type="number"
          class="reader-pdf-page-input"
          min="1"
          :max="count || 1"
          aria-label="PDF 原件页"
          @change="goPage(Number(($event.target as HTMLInputElement).value))"
        />
        / {{ count || '—' }}
      </label>
      <Button
        type="button"
        variant="ghost"
        size="sm"
        :disabled="currentPage >= count || !count"
        @click="stepPage(1)"
      >下一页</Button>
    </nav>
    <div
      ref="viewport"
      class="reader-pdf-viewport"
      data-local-wheel-zoom
      tabindex="0"
      aria-label="只读 PDF 原件"
      @wheel="wheel"
    >
      <p
        v-if="loading"
        class="reader-pdf-message"
        role="status"
      >正在载入 PDF 页面…</p>
      <p
        v-if="error"
        class="reader-pdf-message reader-pdf-error"
        role="alert"
      >
        {{ error }}
        <Button
          type="button"
          variant="outline"
          size="sm"
          @click="load"
        >重试</Button>
      </p>
      <p v-else-if="renderError" class="reader-pdf-message reader-pdf-error" role="alert">
        {{ renderError }}
        <Button type="button" variant="outline" size="sm" @click="renderPage()">重试绘制</Button>
      </p>
      <div
        ref="frameHost"
        class="reader-pdf-page"
        :style="{ width: `${pageWidth}px`, height: `${pageHeight}px`, visibility: frameVisible ? 'visible' : 'hidden' }"
        :aria-hidden="!frameVisible"
      />
    </div>
    <div class="reader-pdf-zoom" role="group" aria-label="PDF 缩放">
      <Button
        type="button"
        variant="ghost"
        size="sm"
        :disabled="!count"
        :aria-pressed="fitWidth"
        @click="fit"
      >适合宽度</Button>
      <Slider
        class="reader-pdf-zoom-slider"
        :model-value="[sliderPercent]"
        :min="minZoom"
        :max="maxZoom"
        :step="5"
        :disabled="!count"
        aria-label="PDF 缩放比例"
        @update:model-value="setZoom"
      />
      <span class="reader-pdf-zoom-percent">{{ zoomPercent }}%</span>
    </div>
  </section>
</template>

<style scoped>
.reader-pdf-kernel { display: flex; flex: 1; flex-direction: column; min-width: 0; min-height: 0; height: 100%; background: var(--card); color: var(--foreground); }
.reader-pdf-tools { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; flex: none; padding: 8px; border-bottom: 1px solid var(--border); font-size: 14px; line-height: 24px; }
.reader-pdf-tools label { display: inline-flex; align-items: center; gap: 8px; }
.reader-pdf-page-input { width: 64px; height: 32px; padding: 0 8px; font-variant-numeric: tabular-nums; }
.reader-pdf-viewport { position: relative; flex: 1; min-width: 0; min-height: 0; padding: 16px; overflow: auto; scrollbar-gutter: stable; background: var(--muted); }
.reader-pdf-viewport:focus-visible { outline: 2px solid var(--ring); outline-offset: -2px; }
.reader-pdf-zoom { display: flex; align-items: center; justify-content: flex-end; gap: 8px; flex: none; padding: 0 8px; border-top: 1px solid var(--border); }
.reader-pdf-zoom-slider { flex: 0 1 120px; min-width: 32px; }
.reader-pdf-zoom-percent { flex: 0 0 48px; text-align: right; font-size: 12px; font-variant-numeric: tabular-nums; }
.reader-pdf-page { position: relative; margin: 0 auto; }
.reader-pdf-message { position: sticky; left: 0; top: 0; z-index: 1; margin: 0 0 16px; padding: 8px; background: var(--card); color: var(--muted-foreground); }
.reader-pdf-error { color: var(--destructive); }
</style>
