<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import { ChevronDown, ChevronUp } from '@lucide/vue'
import type { VectorPassage } from '../../electron/contracts'
import { Button } from '@/components/ui/button'
import {
  preparePreviewPage, previewKey, previewSegments, previewSources, previewStep,
  PreviewSourceChanged, type PreviewPage,
} from '../domain/vectorPreview'
import { acquireReaderPage } from '../readerData'
import { useWorkbenchStore } from '../stores/workbench'

const props = defineProps<{ passage: VectorPassage; open: boolean; stale: boolean; generation: string }>()
const workbench = useWorkbenchStore()
const root = ref<HTMLElement>()
const pages = shallowRef<PreviewPage[]>([])
const failure = ref('')
const retryable = ref(false)
const retry = ref(0)
const key = computed(() => previewKey(props.passage))
const offsets = ref({ before: previewStep, after: previewStep })
// Only remember the two distances when moving between hits, never the loaded pages.
const remembered = new Map<string, typeof offsets.value>()
watch(() => props.generation, () => remembered.clear())

watch([() => props.open, () => props.stale, () => props.generation, key, retry],
  async ([open, stale, generation, identity], _, onCleanup) => {
    pages.value = []
    failure.value = ''
    retryable.value = false
    if (!open) return
    if (stale || !generation) {
      failure.value = '结果已过期，请重新检索后查看原文。'
      return
    }
    offsets.value = remembered.get(identity) ?? { before: previewStep, after: previewStep }
    remembered.set(identity, offsets.value)
    let cancelled = false
    const leases: ReturnType<typeof acquireReaderPage>[] = []
    const release = () => { for (const lease of leases.splice(0)) lease.release() }
    onCleanup(() => { cancelled = true; release() })
    try {
      const sources = previewSources(props.passage)
      const loaded = await Promise.all(sources.map(async source => {
        const lease = acquireReaderPage({
          generation, docId: source.docId, documentUuid: source.documentUuid, page: source.pageNo,
        })
        leases.push(lease)
        const page = await lease.promise
        if (cancelled) throw new PreviewSourceChanged()
        return preparePreviewPage(generation, source, page)
      }))
      if (!cancelled) pages.value = loaded
    } catch (error) {
      if (cancelled) return
      retryable.value = !(error instanceof PreviewSourceChanged)
      failure.value = error instanceof PreviewSourceChanged ? error.message : '原文读取失败，请重试或重新检索。'
    } finally { release() }
  }, { immediate: true })

const sections = computed(() => pages.value.map((page, i) => ({
  label: page.label,
  segments: previewSegments(page, i === 0 ? offsets.value.before : 0,
    i === pages.value.length - 1 ? offsets.value.after : 0),
})))
const canReadBefore = computed(() => (pages.value[0]?.start ?? 0) > offsets.value.before)
const canReadAfter = computed(() => {
  const last = pages.value.at(-1)
  return last && last.end + offsets.value.after < last.length
})

async function readBefore() {
  // Preserve the hit's position even if the browser has already anchored part of the change.
  const top = root.value?.querySelector('mark')?.getBoundingClientRect().top
  offsets.value.before += previewStep
  await nextTick()
  const moved = root.value?.querySelector('mark')?.getBoundingClientRect().top
  if (top === undefined || moved === undefined || moved === top) return
  for (let el = root.value?.parentElement; el; el = el.parentElement) {
    if (el.scrollHeight > el.clientHeight && /auto|scroll/.test(getComputedStyle(el).overflowY)) {
      el.scrollTop += moved - top
      break
    }
  }
}
</script>

<template>
  <div
    v-if="open" ref="root" data-vector-preview class="grid min-w-0 gap-2 text-xs leading-6 text-muted-foreground"
    @keydown.stop
  >
    <template v-if="!pages.length">
      <p class="m-0 wrap-anywhere text-foreground" :style="workbench.resultTextStyle">{{ passage.snippet }}</p>
      <div class="flex flex-wrap items-center gap-2" role="status">
        <span :class="{ 'text-warning': failure }">{{ failure || '正在读取原文…' }}</span>
        <Button v-if="retryable" type="button" variant="outline" size="sm" @click.stop="retry++" @dblclick.stop>
          重试读取原文
        </Button>
      </div>
    </template>
    <template v-else>
      <div class="flex min-w-0 flex-wrap items-center gap-2">
        <Button v-if="canReadBefore" type="button" variant="link" size="xs" @click.stop="readBefore" @dblclick.stop>
          <ChevronUp class="size-4" aria-hidden="true" />向前多读
        </Button>
        <span v-else-if="passage.granularity === 'page'">页级相似，从页首展示</span>
        <span v-else>已到本页开头</span>
      </div>
      <div v-for="(section, i) in sections" :key="i" class="min-w-0">
        <div v-if="sections.length > 1" class="wrap-anywhere font-medium">{{ section.label }}</div>
        <p class="m-0 whitespace-pre-wrap wrap-anywhere font-serif text-foreground" :style="workbench.resultTextStyle">
          <template v-for="(segment, index) in section.segments" :key="index"><mark
            v-if="segment.hit" class="bg-search-hit text-search-hit-foreground"
          >{{ segment.text }}</mark><template v-else>{{ segment.text }}</template></template>
        </p>
      </div>
      <div class="flex min-w-0 flex-wrap items-center gap-2">
        <Button v-if="canReadAfter" type="button" variant="link" size="xs" @click.stop="offsets.after += previewStep" @dblclick.stop>
          <ChevronDown class="size-4" aria-hidden="true" />向后多读
        </Button>
        <span v-else>已到本页末尾</span>
      </div>
    </template>
  </div>
</template>
