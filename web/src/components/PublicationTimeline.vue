<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ChevronDown, ChevronUp, RotateCcw } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { publicationDistribution } from '../domain/timeline'
import { useWorkbenchStore } from '../stores/workbench'

const props = defineProps<{ compact?: boolean }>()
const store = useWorkbenchStore()
const compactOpen = ref(false)
const expanded = computed(() => props.compact ? compactOpen.value : store.preferences.timelineOpen !== false)
function toggleTimeline() {
  if (props.compact) compactOpen.value = !compactOpen.value
  else store.preferences.timelineOpen = !expanded.value
}
const distribution = computed(() => publicationDistribution(store.publicationDocuments))
const from = ref(0); const to = ref(0)
const chartHost = ref<HTMLElement | null>(null); const chartWidth = ref(950)
let observer: ResizeObserver | undefined
watch(chartHost, (element) => {
  observer?.disconnect()
  if (!element || typeof ResizeObserver === 'undefined') return
  observer = new ResizeObserver(([entry]) => { chartWidth.value = Math.max(128, entry.contentRect.width) })
  observer.observe(element)
})
onBeforeUnmount(() => observer?.disconnect())
const startX = computed(() => Math.max(40, 16 + String(distribution.value.peak).length * 8))
const plotWidth = computed(() => chartWidth.value - startX.value - 24)
const plotHeight = 86; const baseline = 100
const known = computed(() => distribution.value.buckets.length > 0)
const step = computed(() => plotWidth.value / Math.max(1, distribution.value.buckets.length))
const x = (year: number) => startX.value + (year - distribution.value.min) * step.value
const height = (count: number) => count / distribution.value.peak * plotHeight
const gridFractions=computed(()=>distribution.value.peak===1?[0,1]:[0,.5,1])
const barWidth=computed(()=>Math.max(1,Math.min(48,step.value-4)))
const ticks = computed(() => {
  const all = distribution.value.buckets; const spacing = Math.max(1, Math.ceil(all.length / Math.max(2, Math.floor(plotWidth.value / 60))))
  return all.filter((_, index) => index === 0 || index === all.length - 1 || index % spacing === 0 && all.length - 1 - index >= spacing)
})
const overview = computed(() => distribution.value.buckets.map((bucket) => `${x(bucket.year) + step.value / 2},${157 - height(bucket.count) * .23}`).join(' '))
const selectedX = computed(() => x(from.value))
const selectedWidth = computed(() => Math.max(step.value, (to.value - from.value + 1) * step.value))
watch([distribution, () => store.applied.pubFrom, () => store.applied.pubTo], () => {
  from.value = Math.max(distribution.value.min, Math.min(distribution.value.max, Number(store.applied.pubFrom) || distribution.value.min))
  to.value = Math.max(from.value, Math.min(distribution.value.max, Number(store.applied.pubTo) || distribution.value.max))
}, { immediate: true })
function changeRange(edge: 'from' | 'to', value: number) {
  if (edge === 'from') { from.value = Math.min(value, to.value) }
  else to.value = Math.max(value, from.value)
}
function applyRange() { store.setPublicationRange(String(from.value), String(to.value)) }
function keyRange(event: KeyboardEvent, edge: 'from' | 'to') {
  if (!known.value || store.applied.unknownYearOnly) return
  const current = edge === 'from' ? from.value : to.value
  const next = event.key === 'Home' ? distribution.value.min : event.key === 'End' ? distribution.value.max : ['ArrowLeft', 'ArrowDown'].includes(event.key) ? current - 1 : ['ArrowRight', 'ArrowUp'].includes(event.key) ? current + 1 : null
  if (next === null) return
  event.preventDefault(); changeRange(edge, Math.max(distribution.value.min, Math.min(distribution.value.max, next))); applyRange()
}
function brush(event: PointerEvent, mode: 'new' | 'from' | 'to' | 'window' = 'new') {
  if (event.button !== 0 || !known.value || store.applied.unknownYearOnly) return
  const target = event.currentTarget as SVGElement
  const svg = target instanceof SVGSVGElement ? target : target.ownerSVGElement!
  const matrix = svg.getScreenCTM()?.inverse(); if (!matrix) return
  const year = (clientX: number) => Math.max(distribution.value.min, Math.min(distribution.value.max, distribution.value.min + Math.floor((new DOMPoint(clientX, event.clientY).matrixTransform(matrix).x - startX.value) / step.value)))
  const origin = year(event.clientX)
  const initial = { from: from.value, to: to.value }
  if (mode === 'new') { from.value = origin; to.value = origin }
  svg.setPointerCapture(event.pointerId)
  const move = (next: PointerEvent) => {
    const end = year(next.clientX)
    if (mode === 'from' || mode === 'to') changeRange(mode, end)
    else if (mode === 'window') { const shift = Math.max(distribution.value.min - initial.from, Math.min(distribution.value.max - initial.to, end - origin)); from.value = initial.from + shift; to.value = initial.to + shift }
    else { from.value = Math.min(origin, end); to.value = Math.max(origin, end) }
  }
  const finish = () => { cleanup(); applyRange() }
  const cleanup = () => { svg.removeEventListener('pointermove', move); svg.removeEventListener('pointerup', finish); svg.removeEventListener('pointercancel', cancel) }
  const cancel = () => { cleanup(); from.value = Number(store.applied.pubFrom) || distribution.value.min; to.value = Number(store.applied.pubTo) || distribution.value.max }
  svg.addEventListener('pointermove', move); svg.addEventListener('pointerup', finish, { once: true }); svg.addEventListener('pointercancel', cancel, { once: true })
}
</script>

<template>
  <section class="publication-timeline min-w-0 shrink-0" aria-label="出版时间分布">
    <header class="timeline-header flex flex-wrap items-center justify-between gap-2">
      <Button
        type="button"
        class="timeline-toggle max-w-full"
        size="sm"
        variant="ghost"
        :aria-expanded="expanded"
        @click="toggleTimeline"
      >
        <strong class="font-semibold">{{ compact ? '结果' : '搜索结果' }}</strong>
        <span class="tabular-nums text-muted-foreground">{{ store.total }} 部文献</span>
        <component :is="expanded ? ChevronUp : ChevronDown" class="size-4" aria-hidden="true" />
      </Button>
      <div v-if="expanded || store.applied.unknownYearOnly || (!compact && known)" class="flex min-w-0 flex-wrap items-center gap-2">
        <label class="unknown-year-toggle flex items-center gap-2 text-xs leading-6 text-muted-foreground">
          <Checkbox
            :model-value="Boolean(store.applied.unknownYearOnly)"
            @update:model-value="store.setUnknownYearOnly($event === true)"
          />
          仅看出版时间不详（{{ distribution.unknown }} 部）
        </label>
        <div v-if="expanded && (known || store.applied.pubFrom || store.applied.pubTo)" class="timeline-range flex min-w-0 flex-wrap items-center gap-2 text-xs tabular-nums text-muted-foreground">
          <span>出版年份 {{ known ? from : store.applied.pubFrom || '不限' }} — {{ known ? to : store.applied.pubTo || '不限' }}</span>
          <TooltipProvider>
            <Tooltip>
              <TooltipTrigger as-child>
                <Button type="button" size="icon-sm" variant="ghost" aria-label="重置出版年份" @click="store.setPublicationRange('', '')">
                  <RotateCcw class="size-4" aria-hidden="true" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>重置出版年份</TooltipContent>
            </Tooltip>
          </TooltipProvider>
        </div>
      </div>
    </header>
    <div v-if="expanded && known" ref="chartHost" class="timeline-body mt-2 min-w-0">
      <svg class="timeline-chart" :viewBox="`0 0 ${chartWidth} 165`" preserveAspectRatio="none" role="group" aria-label="当前查询文献的出版年份分布；拖动选择年份区间" @pointerdown="brush">
        <g v-for="fraction in gridFractions" :key="fraction"><line :x1="startX" :x2="startX + plotWidth" :y1="baseline - fraction * plotHeight" :y2="baseline - fraction * plotHeight" class="chart-grid" /><text :x="startX - 8" :y="baseline - fraction * plotHeight + 4" text-anchor="end">{{ Math.ceil(distribution.peak * fraction) }}</text></g>
        <rect :x="selectedX" y="12" :width="selectedWidth" :height="plotHeight + 2" class="year-selection" />
        <rect v-for="bucket in distribution.buckets" :key="bucket.year" :data-year="bucket.year" :x="x(bucket.year)+(step-barWidth)/2" :y="baseline - height(bucket.count)" :width="barWidth" :height="height(bucket.count)" class="year-bar" :class="{ muted: store.applied.unknownYearOnly || bucket.year < from || bucket.year > to }"><title>{{ bucket.year }} 年：{{ bucket.count }} 部文献</title></rect>
        <text v-for="bucket in ticks" :key="bucket.year" :x="x(bucket.year) + step / 2" y="118" text-anchor="middle">{{ bucket.year }}</text>
        <rect :x="startX" y="132" :width="plotWidth" height="29" class="overview-track" />
        <polygon :points="`${startX},160 ${overview} ${startX + plotWidth},160`" class="overview-area" />
        <rect :x="selectedX" y="132" :width="selectedWidth" height="29" class="overview-selection" @pointerdown.stop="brush($event, 'window')" />
        <rect :x="selectedX - 3" y="136" width="7" height="20" class="overview-handle" role="slider" aria-label="出版年份起点" :tabindex="store.applied.unknownYearOnly ? -1 : 0" :aria-valuemin="distribution.min" :aria-valuemax="to" :aria-valuenow="from" :aria-disabled="Boolean(store.applied.unknownYearOnly)" @keydown="keyRange($event, 'from')" @pointerdown.stop="brush($event, 'from')" />
        <rect :x="selectedX + selectedWidth - 4" y="136" width="7" height="20" class="overview-handle" role="slider" aria-label="出版年份终点" :tabindex="store.applied.unknownYearOnly ? -1 : 0" :aria-valuemin="from" :aria-valuemax="distribution.max" :aria-valuenow="to" :aria-disabled="Boolean(store.applied.unknownYearOnly)" @keydown="keyRange($event, 'to')" @pointerdown.stop="brush($event, 'to')" />
      </svg>
    </div>
  </section>
</template>

<style scoped>
.timeline-chart {
  display: block;
  width: 100%;
  height: 120px;
  touch-action: none;
  user-select: none;
  cursor: crosshair;
}
.timeline-chart text { fill: var(--muted-foreground); font-size: 14px; }
.chart-grid { stroke: var(--border); }
.year-bar { fill: color-mix(in srgb, var(--chart-1) 84%, var(--card)); }
.year-bar.muted { fill: var(--chart-muted); }
.year-selection { fill: var(--info-soft); }
.overview-track { fill: var(--muted); }
.overview-area { fill: var(--chart-muted); stroke: var(--chart-2); }
.overview-selection { fill: var(--chart-range); stroke: var(--chart-1); cursor: grab; }
.overview-handle { fill: var(--chart-1); cursor: ew-resize; }
.overview-handle:focus-visible { outline: 2px solid var(--ring); outline-offset: 2px; }
@container catalogue (max-width: 639px) {
  .timeline-toggle { flex-wrap: wrap; height: auto; min-height: 32px; }
}
</style>
