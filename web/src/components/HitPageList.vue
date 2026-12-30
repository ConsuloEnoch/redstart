<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Button } from '@/components/ui/button'
import type { CatalogueQuery, HitPreview } from '../domain/catalogue'
import { pageCaption, previewSegments, readHitPreviews } from '../searchResults'

const props = withDefaults(defineProps<{
  generation: string; docId: number; documentUuid?: string; libraryUuid?: string
  query: CatalogueQuery; pages: number[]; initial?: HitPreview[]; activePage?: number
  revision?: number; initialRevision?: number; visible?: boolean
}>(), { visible: true })
const emit = defineEmits<{ jump: [page: number] }>()
const offset = ref(0), rows = ref<HitPreview[]>([]), loading = ref(false), error = ref('')
const pageSize = 10
const targets = computed(() => props.pages.slice(offset.value, offset.value + pageSize))
let ticket = 0, disposed = false
watch([() => props.generation, () => props.docId, () => props.documentUuid, () => props.libraryUuid, () => JSON.stringify(props.query), () => JSON.stringify(props.pages)], () => {
  const index = props.pages.indexOf(props.activePage ?? 0)
  offset.value = index < 0 ? 0 : Math.floor(index / pageSize) * pageSize
})
watch(() => props.activePage, page => {
  const index = props.pages.indexOf(page ?? 0)
  if (index >= 0 && (index < offset.value || index >= offset.value + pageSize)) offset.value = Math.floor(index / pageSize) * pageSize
}, { immediate: true })
async function load() {
  const current = ++ticket
  if (!props.visible) { loading.value = false; return }
  const reusable = props.revision !== undefined && props.initialRevision !== undefined && props.revision !== props.initialRevision ? [] : props.initial ?? []
  const values = new Map(reusable.filter(value => targets.value.includes(value.pageNo)).map(value => [value.pageNo, value]))
  const render = () => { rows.value = targets.value.map(page => values.get(page) ?? { pageNo: page, snippet: '', segments: [] }) }
  error.value = ''; render()
  const missing = targets.value.filter(page => !values.has(page))
  loading.value = Boolean(missing.length)
  try {
    for (let index = 0; index < missing.length; index += 5) {
      const response = await readHitPreviews({ generation: props.generation, docId: props.docId, documentUuid: props.documentUuid, libraryUuid: props.libraryUuid }, props.query, missing.slice(index, index + 5))
      if (current !== ticket || disposed) return
      response.forEach(value => values.set(value.pageNo, value)); render()
    }
  } catch (reason) {
    if (current === ticket && !disposed) error.value = reason instanceof Error ? reason.message : String(reason)
  } finally { if (current === ticket && !disposed) loading.value = false }
}
watch([() => props.generation, () => props.docId, () => props.documentUuid, () => props.libraryUuid, () => JSON.stringify(props.query), () => JSON.stringify(props.pages), () => JSON.stringify(props.initial), () => props.revision, () => props.initialRevision, () => props.visible, () => offset.value], () => void load(), { immediate: true })
onBeforeUnmount(() => { disposed = true; ticket++ })
</script>

<template>
  <section class="hit-preview-list min-w-0 space-y-2" aria-label="命中页与片段" :aria-busy="loading">
    <p v-if="loading" class="text-xs leading-6 text-muted-foreground" role="status">正在读取命中片段…</p>
    <p v-if="error" class="break-words text-xs leading-6 text-destructive" role="alert">{{ error }} <Button variant="ghost" size="sm" @click="load">重试片段</Button></p>
    <ul class="m-0 grid list-none gap-2 p-0">
      <li v-for="row in rows" :key="row.pageNo" class="min-w-0">
        <Button
          variant="ghost"
          class="hit-preview-button h-auto w-full flex-col items-start gap-2 whitespace-normal rounded-md p-2 text-left"
          :class="{ 'bg-accent': row.pageNo === activePage }"
          :disabled="row.missing"
          :aria-label="`打开${pageCaption(row.pageNo, row.label)}`"
          :aria-current="row.pageNo === activePage ? 'page' : undefined"
          @click.stop="emit('jump', row.pageNo)"
          @dblclick.stop
        >
          <span class="text-xs leading-6 text-info">{{ pageCaption(row.pageNo, row.label) }}</span>
          <span class="w-full break-words text-sm leading-6 text-foreground">
            <template v-if="row.snippet" v-for="(segment, index) in previewSegments(row, query)" :key="index"><mark v-if="segment.hit" class="bg-search-hit text-search-hit-foreground">{{ segment.text }}</mark><template v-else>{{ segment.text }}</template></template>
            <span v-else class="text-muted-foreground">{{ loading ? '正在读取…' : '打开页面查看正文与命中位置' }}</span>
          </span>
        </Button>
      </li>
    </ul>
    <footer v-if="pages.length > pageSize" class="flex flex-wrap items-center gap-2 text-xs leading-6 text-muted-foreground">
      <Button variant="outline" size="sm" :disabled="offset === 0" @click="offset = Math.max(0, offset - pageSize)">上一组命中页</Button>
      <span>{{ offset + 1 }}–{{ Math.min(pages.length, offset + pageSize) }} / {{ pages.length }} 页</span>
      <Button variant="outline" size="sm" :disabled="offset + pageSize >= pages.length" @click="offset += pageSize">下一组命中页</Button>
    </footer>
  </section>
</template>
