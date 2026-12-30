<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import Panzoom, { type PanzoomObject } from '@panzoom/panzoom'
import { Button } from '@/components/ui/button'
import { Slider } from '@/components/ui/slider'

const props = withDefaults(defineProps<{ url: string; alt?: string }>(), { alt: '文献扫描原件' })
const emit = defineEmits<{ error: [message: string] }>()
const viewport = ref<HTMLElement | null>(null)
const image = ref<HTMLImageElement | null>(null)
const loading = ref(true), error = ref('')
const minZoom = 25, maxZoom = 1200
const zoomPercent = ref(100)
let panzoom: PanzoomObject | undefined
let pending: ImageViewState | undefined
let disposed = false
interface ImageViewState { scale: number; x: number; y: number }

function destroy() {
  viewport.value?.removeEventListener('wheel', wheel)
  image.value?.removeEventListener('panzoomchange', syncZoom)
  panzoom?.destroy()
  panzoom = undefined
}
function syncZoom() {
  if (panzoom) zoomPercent.value = Math.round(panzoom.getScale() * 100)
}
function wheel(event: WheelEvent) {
  if (!panzoom || !event.ctrlKey) return
  event.preventDefault()
  if (!event.deltaY) return
  panzoom.zoomWithWheel(event)
  syncZoom()
}
function setZoom(value: number[] | undefined) {
  const percent = value?.[0]
  if (!panzoom || percent === undefined || !Number.isFinite(percent)) return
  panzoom.zoom(Math.max(minZoom, Math.min(maxZoom, percent)) / 100, { animate: false })
  syncZoom()
}
async function loaded(event: Event) {
  if (disposed || event.target !== image.value) return
  destroy()
  loading.value = false
  if (!image.value) return
  // Panzoom (MIT), https://github.com/timmywil/panzoom. Each pane owns its
  // transform and listeners; the original image is never changed.
  panzoom = Panzoom(image.value, { minScale: minZoom / 100, maxScale: maxZoom / 100, animate: false })
  viewport.value?.addEventListener('wheel', wheel, { passive: false })
  image.value.addEventListener('panzoomchange', syncZoom)
  syncZoom()
  if (pending) await setViewState(pending)
}
function failed(event: Event) {
  if (event.target !== image.value) return
  loading.value = false
  error.value = '图像未能载入，请检查原件是否仍可访问。'
  emit('error', error.value)
}
function getViewState(): ImageViewState {
  const pan = panzoom?.getPan()
  return pan ? { ...pan, scale: panzoom!.getScale() } : pending ?? { scale: 1, x: 0, y: 0 }
}
async function setViewState(state: ImageViewState) {
  const next = { scale: Math.max(minZoom / 100, Math.min(maxZoom / 100, Number(state.scale) || 1)), x: Number(state.x) || 0, y: Number(state.y) || 0 }
  pending = next
  const instance = panzoom
  if (!instance) return
  instance.zoom(next.scale, { animate: false, force: true })
  syncZoom()
  await nextTick()
  if (instance === panzoom && pending === next) instance.pan(next.x, next.y, { animate: false, force: true })
}
function reset() {
  pending = undefined
  panzoom?.reset({ animate: false })
  syncZoom()
}
defineExpose({ getViewState, setViewState, destroy, reset, focus: () => viewport.value?.focus() })
watch(() => props.url, () => {
  destroy()
  pending = undefined
  loading.value = true
  error.value = ''
  zoomPercent.value = 100
})
onBeforeUnmount(() => { disposed = true; destroy() })
</script>

<template>
  <section class="reader-image-kernel">
    <div
      ref="viewport"
      class="reader-image-viewport"
        data-local-wheel-zoom
      tabindex="0"
      aria-label="只读图像原件"
    >
      <p
        v-if="loading"
        class="reader-image-message"
        role="status"
      >正在载入图像…</p>
      <p
        v-if="error"
        class="reader-image-message"
        role="alert"
      >{{ error }}</p>
      <img
        :key="url"
        ref="image"
        :style="{ visibility: loading || error ? 'hidden' : 'visible' }"
        :src="url"
        :alt="alt"
        draggable="false"
        :class="{ 'reader-image-hidden': loading || Boolean(error) }"
        @load="loaded"
        @error="failed"
      />
    </div>
    <div class="reader-image-zoom" role="group" aria-label="图像缩放">
      <Button
        type="button"
        variant="ghost"
        size="sm"
        :disabled="loading || Boolean(error)"
        @click="reset"
      >适合窗口</Button>
      <Slider
        class="reader-image-zoom-slider"
        :model-value="[zoomPercent]"
        :min="minZoom"
        :max="maxZoom"
        :step="5"
        :disabled="loading || Boolean(error)"
        aria-label="图像缩放比例"
        @update:model-value="setZoom"
      />
      <span class="reader-image-zoom-percent">{{ zoomPercent }}%</span>
    </div>
  </section>
</template>

<style scoped>
.reader-image-kernel { display: flex; flex: 1; flex-direction: column; min-width: 0; min-height: 0; height: 100%; background: var(--card); color: var(--foreground); }
.reader-image-zoom { display: flex; align-items: center; justify-content: flex-end; gap: 8px; flex: none; padding: 0 8px; border-top: 1px solid var(--border); }
.reader-image-zoom-slider { flex: 0 1 120px; min-width: 32px; }
.reader-image-zoom-percent { flex: 0 0 48px; text-align: right; font-size: 12px; font-variant-numeric: tabular-nums; }
.reader-image-viewport { position: relative; display: grid; flex: 1; min-width: 0; min-height: 0; place-items: center; overflow: hidden; background: var(--muted); }
.reader-image-viewport:focus-visible { outline: 2px solid var(--ring); outline-offset: -2px; }
.reader-image-viewport img { display: block; max-width: 100%; max-height: 100%; object-fit: contain; }
.reader-image-message { position: absolute; inset: 0; display: grid; margin: 0; padding: 24px; place-items: center; color: var(--muted-foreground); }
.reader-image-message[role="alert"] { color: var(--destructive); }
.reader-image-hidden { visibility: hidden; }
</style>
