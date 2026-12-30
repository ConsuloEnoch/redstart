<script setup lang="ts">
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { BookOpenText, Search } from '@lucide/vue'
import { demoDocuments, emptyQuery, type CatalogueDocument } from '../../domain/catalogue'
import type { PanelTab } from '../../domain/panels'
import { usePanelStore } from '../../stores/panels'
import { useLibraryStore } from '../../stores/library'
import { useWorkbenchStore } from '../../stores/workbench'

defineProps<{ tab: PanelTab }>()
const panels = usePanelStore()
const library = useLibraryStore()
const keyword = ref('')
const workbench = useWorkbenchStore()
const rows = ref<CatalogueDocument[]>([])
const total = ref(0)
const offset = ref(0)
const error = ref('')
const phase = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const loading = computed(() => phase.value === 'loading')
const loaded = computed(() => library.demo || phase.value === 'ready')
let request = 0
let timer = 0

function load(delay = 0) {
  window.clearTimeout(timer)
  const ticket = ++request
  const generation = library.value.generation
  const host = window.shiliao
  rows.value = []
  total.value = 0
  error.value = ''
  if (!library.ready || !host) {
    phase.value = 'idle'
    return
  }
  phase.value = 'loading'
  const term = keyword.value.trim()
  const pageOffset = offset.value
  const current = () => ticket === request && library.ready && generation === library.value.generation
  const fetchPage = async () => {
    if (!current()) return
    try {
      const query = {
        ...emptyQuery(),
        keyword: term,
        keywordField: 'title' as const,
        conditions: term
          ? [{ id: 'author', field: 'author' as const, op: 'contains' as const, value: term, junction: 'OR' as const }]
          : [],
      }
      const result = await host.catalogue.query(generation, query, null, pageOffset, 50, 'title', false)
      if (!current()) return
      if (result.generation !== generation) throw new Error('资料库已改变，请重试。')
      if (pageOffset && pageOffset >= result.total) {
        offset.value = Math.floor(Math.max(0, result.total - 1) / 50) * 50
        load()
        return
      }
      rows.value = result.rows
      total.value = result.total
      workbench.registerRecords(result.rows)
      phase.value = 'ready'
    } catch (exc) {
      if (!current()) return
      error.value = exc instanceof Error ? exc.message : String(exc)
      phase.value = 'error'
    }
  }
  if (delay) timer = window.setTimeout(() => void fetchPage(), delay)
  else void fetchPage()
}

watch([keyword, () => library.value.generation, () => library.value.mode], () => {
  offset.value = 0
  load(150)
}, { immediate: true, flush: 'sync' })
onBeforeUnmount(() => { request++; window.clearTimeout(timer) })
const documents = computed(() => {
  const query = keyword.value.trim().toLocaleLowerCase('zh-CN')
  return library.demo
    ? demoDocuments.filter((doc) => `${doc.title} ${doc.author}`.toLocaleLowerCase('zh-CN').includes(query))
    : rows.value
})
</script>

<template>
  <section class="panel-content newtab-panel import-modern" aria-label="新建阅览标签">
    <template v-if="library.demo || library.ready">
      <header>
        <strong>打开文献</strong>
        <span class="newtab-count" role="status">
          {{ loading ? '正在读取…' : loaded ? `${library.demo ? documents.length : total} 部文献` : '' }}
        </span>
      </header>
      <label class="newtab-search">
        题名或责任者
        <span class="relative">
          <Search class="newtab-search-icon size-4" aria-hidden="true" />
          <Input v-model="keyword" class="pl-10" aria-label="查找要打开的文献" placeholder="输入检索词" />
        </span>
      </label>
      <div class="newtab-book-list" :aria-busy="loading">
        <div v-if="phase === 'error'" role="alert">
          <p class="error-text">{{ error }}</p>
          <Button type="button" variant="outline" size="sm" @click="load()">重试</Button>
        </div>
        <Button v-for="doc in documents" :key="doc.id" type="button" variant="ghost" class="newtab-book"
          :aria-label="`打开 ${doc.title}`" @click="panels.openFromNewTab(tab.id, doc.id)">
          <BookOpenText class="size-4" aria-hidden="true" />
          <span><strong>{{ doc.title }}</strong><small>{{ doc.author || '责任者不详' }} · {{ doc.year ?? '出版年不详' }}</small></span>
        </Button>
        <p v-if="loaded && !documents.length" class="newtab-count">没有匹配文献。</p>
      </div>
      <footer v-if="library.ready && loaded && total > 50" class="pagination">
        <Button variant="outline" size="sm" :disabled="!offset" @click="offset -= 50; load()">上一页</Button>
        <span>{{ offset + 1 }}–{{ Math.min(offset + 50, total) }} / {{ total }}</span>
        <Button variant="outline" size="sm" :disabled="offset + 50 >= total" @click="offset += 50; load()">下一页</Button>
      </footer>
    </template>
    <template v-else>
      <header><strong>新建标签页</strong></header>
      <div class="newtab-book-list">
        <p class="newtab-count">请先打开资料库，再选择文献。</p>
        <div class="flex flex-wrap gap-2 mt-4">
          <Button variant="outline" @click="panels.openTaskLog()">打开任务日志</Button>
          <Button variant="outline" @click="panels.openHelp">打开内部帮助</Button>
        </div>
      </div>
    </template>
  </section>
</template>
