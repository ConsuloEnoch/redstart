<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowReactive, shallowRef, watch } from 'vue'
import { useVirtualizer } from '@tanstack/vue-virtual'
import { Button } from '@/components/ui/button'
import type { CatalogueQuery } from '../domain/catalogue'
import {
  readHitAnalysis, type HitSection, type SectionResponse, type OccurrenceResponse,
  type StatisticsTarget, type HitJump,
} from '../hitStatistics'
import { pageCaption } from '../searchResults'

const props = withDefaults(defineProps<{
  target: StatisticsTarget
  query: CatalogueQuery
  visible?: boolean
  busy?: boolean
  dirty?: boolean
  activePage?: number
  initialScrollTop?: number
}>(), { visible: true, initialScrollTop: 0 })
const emit = defineEmits<{
  jump: [target: HitJump]
  scroll: [top: number]
  summary: [summary: SectionResponse]
}>()
const viewport = ref<HTMLElement | null>(null)
const rows = shallowReactive<HitSection[]>([])
const ids = new Set<string>()
const result = shallowRef<SectionResponse>()
const loading = ref(false)
const listError = ref('')
const selected = shallowRef<HitSection>()
const occurrences = shallowRef<OccurrenceResponse>()
const occurrenceIndex = ref(0)
const locating = ref(false)
const failedJump = shallowRef<{ unit: HitSection; index: number; message: string }>()
const stale = computed(() => [listError.value, failedJump.value?.message].some(
  reason => reason && /更新|失效|改变|身份|重新检索/.test(reason),
))
const blocked = computed(() => !props.visible || props.dirty || props.busy || stale.value)
const virtual = computed(() => rows.length > 60)
const virtualizer = useVirtualizer<HTMLElement, HTMLElement>(computed(() => ({
  count: virtual.value ? rows.length : 0,
  getScrollElement: () => viewport.value,
  getItemKey: (index: number) => rows[index]!.id,
  estimateSize: () => 76,
  overscan: 6,
})))
const items = computed(() => virtual.value
  ? virtualizer.value.getVirtualItems().map(item => ({ index: item.index, start: item.start, key: String(item.key) }))
  : rows.map((unit, index) => ({ index, start: 0, key: unit.id })))
const totalHeight = computed(() => virtualizer.value.getTotalSize())
const showPage = computed(() => (props.target.pages?.length ?? result.value?.pages.length ?? 0) > 1)
const contextKey = computed(() => JSON.stringify([props.target, props.query]))
let controller: AbortController | undefined
let occurrenceController: AbortController | undefined
let restored = false
let userPosition = false
let restoreTop = props.initialScrollTop

function measure(element: unknown) {
  if (virtual.value && element instanceof HTMLElement) virtualizer.value.measureElement(element)
}
function remember() {
  if (props.visible && viewport.value) emit('scroll', viewport.value.scrollTop)
}
function metadata(unit: HitSection, full = false) {
  const kind = unit.kind === 'code' ? '代码块' : unit.kind === 'table' ? '表格行'
    : unit.kind === 'html' || unit.kind === 'source' ? '源码块' : ''
  const path = unit.path.join(' › ')
  return [showPage.value ? pageCaption(unit.pageNo, unit.label) : '', `${unit.count} 次`,
    !full && path.length > 36 ? '…' + path.slice(-36) : path, kind].filter(Boolean).join(' · ')
}
function append(value: SectionResponse) {
  const offset = rows.length
  if (value.offset !== offset || value.nextOffset !== offset + value.rows.length ||
      value.total < value.nextOffset || (value.nextOffset === offset && value.total > offset)) {
    throw new Error('段落列表读取未前进，请重试。')
  }
  const previous = result.value
  if (previous && ((previous.epoch !== undefined && previous.epoch !== value.epoch) ||
      previous.queryKey !== value.queryKey || previous.total !== value.total)) {
    throw new Error('资料已更新，段落快照已失效，请重新检索。')
  }
  // Validate the whole batch before publishing any of it. Never rescan earlier batches.
  const incoming = new Set(value.rows.map(unit => unit.id))
  if (incoming.size !== value.rows.length || value.rows.some(unit => ids.has(unit.id))) {
    throw new Error('段落位置重复，请重新检索。')
  }
  for (const id of incoming) ids.add(id)
  rows.push(...value.rows)
  result.value = value
  emit('summary', value)
}
async function load() {
  if (!props.visible || loading.value || stale.value || rows.length === result.value?.total) return
  const local = new AbortController()
  controller = local
  loading.value = true
  listError.value = ''
  try {
    do {
      const value = await readHitAnalysis<SectionResponse>(
        props.target, props.query, 'sections', rows.length, local.signal, undefined, 128,
      )
      if (local.signal.aborted) return
      append(value)
      await nextTick()
      if (local.signal.aborted) return
      if (!restored && viewport.value) {
        viewport.value.scrollTop = restoreTop
        restored = true
      }
    } while (rows.length < result.value!.total)
    if (!userPosition && viewport.value) viewport.value.scrollTop = restoreTop
  } catch (reason) {
    if (!local.signal.aborted) listError.value = reason instanceof Error ? reason.message : String(reason)
  } finally {
    if (controller === local) loading.value = false
  }
}

function matches(unit: HitSection, value: OccurrenceResponse) {
  return value.unitId === unit.id && value.pageNo === unit.pageNo && value.pageId === unit.pageId &&
    value.textVersion === unit.textVersion && (!unit.pageUuid || !value.pageUuid || unit.pageUuid === value.pageUuid) &&
    (result.value?.epoch === undefined || result.value.epoch === value.epoch) &&
    (result.value?.queryKey === undefined || result.value.queryKey === value.queryKey)
}
async function choose(unit: HitSection, index = 0, allowCache = false) {
  if (blocked.value || index < 0 || index >= unit.count) return
  occurrenceController?.abort()
  const local = new AbortController()
  occurrenceController = local
  failedJump.value = undefined
  locating.value = true
  try {
    const cached = occurrences.value
    const value = allowCache && cached && matches(unit, cached) && cached.rows.some(row => row.index === index)
      ? cached
      : await readHitAnalysis<OccurrenceResponse>(
        props.target, props.query, 'occurrences', Math.floor(index / 20) * 20, local.signal, unit.id,
      )
    if (local.signal.aborted || blocked.value) return
    const item = value.rows.find(row => row.index === index)
    if (!item || !matches(unit, value)) throw new Error('命中位置已改变，请重新检索。')
    // The highlight, occurrence counter and location always refer to the same response.
    selected.value = unit
    occurrenceIndex.value = index
    occurrences.value = value
    emit('jump', { page: value.pageNo, range: item.range, textVersion: value.textVersion, unitId: value.unitId, index })
  } catch (reason) {
    if (!local.signal.aborted) {
      failedJump.value = { unit, index, message: reason instanceof Error ? reason.message : String(reason) }
    }
  } finally {
    if (occurrenceController === local) locating.value = false
  }
}
function move(direction: number) {
  if (!selected.value || locating.value || failedJump.value) return
  void choose(selected.value, occurrenceIndex.value + direction, true)
}
function cancelReads() {
  controller?.abort()
  occurrenceController?.abort()
  loading.value = locating.value = false
}
watch(contextKey, () => {
  cancelReads()
  rows.length = 0
  ids.clear()
  result.value = selected.value = occurrences.value = failedJump.value = undefined
  listError.value = ''
  restored = userPosition = false
  restoreTop = props.initialScrollTop
  if (viewport.value) viewport.value.scrollTop = 0
  void load()
}, { immediate: true })
watch(() => props.visible, visible => {
  if (!visible) return cancelReads()
  const top = props.initialScrollTop
  void load()
  void nextTick(() => { if (viewport.value) viewport.value.scrollTop = top })
})
onBeforeUnmount(cancelReads)
</script>

<template>
  <section
    ref="viewport"
    class="hit-section-list"
    aria-label="章节与段落命中"
    :aria-busy="loading || locating"
    :data-loaded="rows.length"
    :data-total="result?.total"
    @scroll="remember"
    @wheel.passive="userPosition = true"
    @pointerdown="userPosition = true"
  >
    <p v-if="loading" role="status" class="hit-section-status">
      正在读取命中段落<span v-if="result"> · {{ rows.length }} / {{ result.total }}</span>…
    </p>
    <p v-if="result?.matches === false" role="status" class="hit-section-status">当前正文不再满足原查询，请重新检索。</p>
    <p v-if="listError" role="alert" class="hit-section-status sticky top-0 z-10 bg-card text-destructive">
      {{ listError }}
      <Button v-if="!stale" size="xs" variant="ghost" @click="load">重试读取段落</Button>
    </p>
    <p v-if="failedJump" role="alert" class="hit-section-status sticky top-0 z-10 bg-card text-destructive">
      {{ pageCaption(failedJump.unit.pageNo, failedJump.unit.label) }} · {{ failedJump.message }}
      <Button v-if="!stale" size="xs" variant="ghost" :disabled="blocked" @click="choose(failedJump.unit, failedJump.index)">重试词次</Button>
    </p>
    <p v-if="locating" role="status" class="sr-only">正在定位词次…</p>
    <p v-if="dirty" role="status" class="hit-section-status">正文未保存，保存后可精确定位。</p>
    <ul class="hit-section-rows" :style="virtual ? { height: totalHeight + 'px' } : undefined">
      <li
        v-for="item in items"
        :key="item.key"
        :ref="measure"
        :data-index="item.index"
        class="hit-section-row"
        :class="{ 'is-selected': selected?.id === rows[item.index]!.id, 'is-virtual': virtual }"
        :style="virtual ? { transform: 'translateY(' + item.start + 'px)' } : undefined"
      >
        <Button
          class="hit-section-button"
          variant="ghost"
          :disabled="blocked"
          :aria-current="selected?.id === rows[item.index]!.id ? 'location' : undefined"
          :aria-label="`定位${pageCaption(rows[item.index]!.pageNo, rows[item.index]!.label)}${rows[item.index]!.path.join('，') || '未分章'}命中段落`"
          @click="choose(rows[item.index]!)"
        >
          <span class="hit-section-meta" :title="metadata(rows[item.index]!, true)">{{ metadata(rows[item.index]!) }}</span>
          <span class="hit-section-snippet"><template v-for="(segment, index) in rows[item.index]!.segments" :key="index"><mark v-if="segment.hit" class="bg-search-hit text-search-hit-foreground">{{ segment.text }}</mark><template v-else>{{ segment.text }}</template></template></span>
        </Button>
        <div v-if="selected?.id === rows[item.index]!.id" class="hit-occurrence-controls" role="group" aria-label="段内逐处定位">
          <span>本段 {{ occurrenceIndex + 1 }} / {{ selected.count }} 次</span>
          <Button size="xs" variant="ghost" :disabled="blocked || locating || !!failedJump || occurrenceIndex === 0" @click="move(-1)">上一处词次</Button>
          <Button size="xs" variant="ghost" :disabled="blocked || locating || !!failedJump || occurrenceIndex + 1 >= selected.count" @click="move(1)">下一处词次</Button>
        </div>
      </li>
    </ul>
    <p v-if="result && !loading && !result.total && !listError" class="hit-section-status">没有正向命中段落，文献或排除条件匹配仍保留。</p>
  </section>
</template>
