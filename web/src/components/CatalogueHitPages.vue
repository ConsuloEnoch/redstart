<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { useElementSize } from '@vueuse/core'
import { Button } from '@/components/ui/button'
import type { SearchHit } from '../domain/catalogue'
import { pageCaption } from '../searchResults'

const props = defineProps<{ hits: readonly SearchHit[] }>()
const emit = defineEmits<{ open: [page: number] }>()
const strip = ref<HTMLDivElement>()
const { width } = useElementSize(strip)
const left = ref(0)
const focused = ref<number | null>(null)
const virtual = computed(() => props.hits.length > 64)
const buttonWidth = 80
const step = buttonWidth + 8
const first = computed(() => virtual.value ? Math.floor(left.value / step) : 0)
const tabStop = computed(() => Math.min(focused.value ?? first.value, props.hits.length - 1))
const visible = computed(() => {
  const start = Math.max(0, first.value - 2)
  const end = virtual.value
    ? Math.min(props.hits.length, first.value + Math.ceil(width.value / step) + 3)
    : props.hits.length
  const indices = Array.from({ length: end - start }, (_, i) => start + i)
  // Keep a keyboard target mounted even during a horizontal wheel gesture.
  if (tabStop.value >= 0 && !indices.includes(tabStop.value)) indices.push(tabStop.value)
  return indices.map(index => ({ index, hit: props.hits[index]! }))
})

function move(event: KeyboardEvent, index: number) {
  if (event.altKey || event.ctrlKey || event.metaKey) return
  let next: number
  switch (event.key) {
    case 'Home': next = 0; break
    case 'End': next = props.hits.length - 1; break
    case 'ArrowLeft': next = Math.max(0, index - 1); break
    case 'ArrowRight': next = Math.min(props.hits.length - 1, index + 1); break
    default: return
  }
  event.preventDefault()
  event.stopPropagation()
  focused.value = next
  if (strip.value && virtual.value) {
    const x = next * step
    strip.value.scrollLeft = Math.max(x + buttonWidth - strip.value.clientWidth, Math.min(x, strip.value.scrollLeft))
    left.value = strip.value.scrollLeft
  }
  void nextTick(() => strip.value?.querySelector<HTMLElement>(`[data-hit-index="${next}"]`)?.focus())
}
</script>

<template>
  <div
    ref="strip"
    class="hit-pages overflow-x-scroll"
    role="group"
    aria-label="命中页列表"
    @scroll="left = strip?.scrollLeft ?? 0"
    @focusout="focused = null"
  >
    <div
      class="relative flex gap-2"
      :class="{ 'h-8': virtual }"
      :style="virtual ? { width: (hits.length * step - 8) + 'px' } : undefined"
    >
      <Button
        v-for="{ hit, index } in visible"
        :key="hit.pageNo"
        type="button"
        variant="secondary"
        size="sm"
        class="focus-visible:ring-inset"
        :class="{ absolute: virtual }"
        :style="virtual ? { left: (index * step) + 'px', width: buttonWidth + 'px' } : undefined"
        :data-hit-index="index"
        :tabindex="index === tabStop ? 0 : -1"
        :aria-label="'打开' + pageCaption(hit.pageNo, hit.label)"
        :title="pageCaption(hit.pageNo, hit.label)"
        @focus="focused = index"
        @keydown="move($event, index)"
        @click.stop="emit('open', hit.pageNo)"
        @dblclick.stop
      ><span class="truncate">{{ hit.label || 'p.' + hit.pageNo + '*' }}</span></Button>
    </div>
  </div>
</template>

<style scoped>
.hit-pages { scrollbar-width: thin; }
</style>
