<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, ref, watch } from 'vue'
import { useElementSize } from '@vueuse/core'
import { ChevronDown, ChevronUp, Columns3, FileSearch, MoreHorizontal, PanelRightClose, PanelRightOpen, RefreshCw, Search, Sparkles } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { ContextMenuItem } from '@/components/ui/context-menu'
import { Dialog, DialogTrigger } from '@/components/ui/dialog'
import { Progress } from '@/components/ui/progress'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { useCatalogueOverlay } from '../components/useCatalogueOverlay'
import SearchBuilder from '../components/SearchBuilder.vue'
import PublicationTimeline from '../components/PublicationTimeline.vue'
import AppliedFilters from '../components/AppliedFilters.vue'
import BatchToolbar from '../components/BatchToolbar.vue'
import PendingOcrDialog from '../components/PendingOcrDialog.vue'
import CatalogueTable from '../components/CatalogueTable.vue'
import CatalogueTools from '../components/CatalogueTools.vue'
import LocateSourceDialog from '../components/LocateSourceDialog.vue'
import type { EditionHit, PageAddress } from '../catalogueAdmin'
import ColumnsMenu from '../components/ColumnsMenu.vue'
import TargetPreviewDialog from '../components/TargetPreviewDialog.vue'
import CatalogueActionDialog from '../components/CatalogueActionDialog.vue'
import VectorSearchWorkspace from '../components/VectorSearchWorkspace.vue'
import { vectorizationNeeded, type DemoDocument } from '../domain/catalogue'
import { useDocumentManagementStore } from '../stores/documentManagement'
import { useWorkbenchStore } from '../stores/workbench'
import { usePanelStore } from '../stores/panels'
import { useLibraryStore } from '../stores/library'
import { useVectorSearchStore } from '../stores/vectorSearch'

const EditionWorkspace = defineAsyncComponent(() => import('../components/EditionWorkspace.vue'))
const ZoteroCitationDialog = defineAsyncComponent(() => import('../components/ZoteroCitationDialog.vue'))
const ZoteroBatchImportDialog = defineAsyncComponent(() => import('../components/ZoteroBatchImportDialog.vue'))

const store = useWorkbenchStore()
const panels = usePanelStore()
const library = useLibraryStore()
const vector = useVectorSearchStore()
const management = useDocumentManagementStore()

watch(() => [library.value.mode, library.value.generation, JSON.stringify(library.value.counts)], () => {
  const { generation, path } = library.value
  store.enterContext(!library.demo, generation, path ?? '')
  vector.resetForLibrary(generation)
  if (library.ready) {
    const target = management.catalogueTarget
    management.catalogueTarget = null
    if (target?.generation === generation) {
      vector.setMode('normal')
      store.focusDocument(target.id)
    } else {
      void store.refreshReal()
    }
    if (vector.mode === 'vector') void vector.refreshStatus()
  } else {
    for (const tab of panels.allTabs) {
      if (tab.kind === 'document' && tab.resourceKey.startsWith('document:demo:')) {
        tab.title = store.documentById(Number(tab.state.docId))?.title ?? tab.title
      }
    }
  }
}, { immediate: true })

const unsubReaderChanged = window.shiliao?.reader?.onChanged?.(change => {
  if (change.kind === 'commit' || change.kind === 'restore') vector.markLibraryChanged(change.generation)
})
const cataloguing = computed(() => library.ready && Boolean(window.shiliao?.cataloguing))
const catalogueTools = ref<InstanceType<typeof CatalogueTools>>()
const edition = ref<{
  document: { id: number; uuid: string; title: string }
  location?: Partial<PageAddress>
} | null>(null)
const byEdition = computed(() => ['manual', 'ocr'].includes(store.applied.textSource ?? ''))

watch(() => library.value.generation, () => { edition.value = null })

function openEdition(doc: DemoDocument, hit?: EditionHit) {
  if (!doc.uuid || !cataloguing.value) return
  const range = hit?.firstLocation?.range
  edition.value = {
    document: { id: doc.id, uuid: doc.uuid, title: doc.title },
    location: hit ? {
      documentUuid: doc.uuid, versionUuid: hit.version, pageUuid: hit.firstPage,
      revisionId: hit.revision, highlight: range ? { from: range.start, to: range.end } : hit.firstLocation,
    } : undefined,
  }
}

function expandDocument(id: number) {
  const doc = store.pageRows.find(row => row.id === id) ?? store.documentById(id)
  if (cataloguing.value && doc?.uuid && (doc.versionHits?.length || doc.entryOrigin === 'manual')) {
    openEdition(doc, doc.versionHits?.[0])
  } else {
    panels.openSearchResult(id)
  }
}

function changeTextSource(source: unknown) {
  if (source !== 'adopted' && source !== 'manual' && source !== 'ocr') return
  store.draft.textSource = source
  store.applyDraft()
}

const columnsOpen = ref(false)
const searchOpen = ref(true)
const catalogue = ref<HTMLElement>()
function toggleSearch() {
  searchOpen.value = !searchOpen.value
  const main = catalogue.value?.closest<HTMLElement>('.main-area')
  if (main) main.scrollTop = 0
}
const { width: contentWidth } = useElementSize(catalogue)
const compact = computed(() => contentWidth.value > 0 && contentWidth.value < 480)
const toolsOpen = ref(false)
watch(() => [library.value.generation, vector.mode], () => { toolsOpen.value = false })
type CatalogueDialog = 'export' | 'cite' | 'zotero-import' | 'tags' | 'delete' | 'more'
const dialog = ref<{ kind: CatalogueDialog; targets: DemoDocument[]; opener?: HTMLElement } | null>(null)
const statusMessage = ref('')
const actionDialog = ref<{ kind: 'ocr' | 'embed' | 'sources' | 'metadata'; ids: number[] } | null>(null)
const overlay = useCatalogueOverlay()
const modes = [
  { key: 'normal', label: '普通检索', icon: Search },
  { key: 'vector', label: '向量检索', icon: Sparkles },
] as const

function action(kind: 'ocr' | 'embed' | 'sources' | 'metadata' | 'read', ids: number[]) {
  if (kind === 'read') {
    const doc = ids.length === 1 ? store.documentById(ids[0]) : undefined
    if (cataloguing.value && doc?.uuid && !doc.pages && doc.entryOrigin === 'manual') openEdition(doc)
    else panels.openDocuments(ids)
  } else if (!library.ready) {
    statusMessage.value = '此功能需要打开真实资料库。'
  } else {
    actionDialog.value = { kind, ids: [...ids] }
  }
}

function changeMode(next: string | number) {
  if (next !== 'normal' && next !== 'vector') return
  columnsOpen.value = false
  vector.setMode(next)
}

let statusTimer = 0
// Keep keyboard focus in the query. Scroll only the catalogue, and only enough
// to show the first result of an accepted search in a short or narrow pane.
watch(() => store.queryRevision, (_revision, _previous, onCleanup) => {
  if (!store.textSearchActive) return
  const main = catalogue.value?.closest<HTMLElement>('.main-area')
  if (!main) return
  const initialTop = main.scrollTop
  let frame = 0
  // A brief statistics progress line can disappear before the final rows paint.
  // Never move the user's viewport if they have already scrolled in the meantime.
  const reveal = () => {
    if (store.loading || store.draftDirty || vector.mode !== 'normal' || main.scrollTop !== initialTop) return
    const row = catalogue.value?.querySelector('tr[data-row-id]')
    if (!row) return
    const bounds = main.getBoundingClientRect()
    const result = row.getBoundingClientRect()
    const excess = result.bottom - bounds.bottom
    if (excess > 1) main.scrollTop += Math.min(excess + 16, Math.max(0, result.top - bounds.top - 64))
  }
  const timer = window.setTimeout(() => { frame = requestAnimationFrame(reveal) },
    store.statisticsState === 'running' ? 200 : 0)
  onCleanup(() => {
    window.clearTimeout(timer)
    cancelAnimationFrame(frame)
  })
}, { flush: 'post' })
const startRow = computed(() => store.total ? store.pageIndex * store.pageSize + 1 : 0)
const endRow = computed(() => Math.min(store.total, (store.pageIndex + 1) * store.pageSize))

function openDialog(kind: CatalogueDialog) {
  dialog.value = { kind, targets: store.batchTargets.map(doc => ({ ...doc })) }
}

function openHit(id: number, page: number) {
  panels.openSearchHit(id, page, store.applied)
}

function togglePanels() {
  if (panels.allTabs.length) panels.toggleDock()
  else if (store.activeId !== null) {
    if (store.activeDocument?.entryOrigin === 'manual' && !store.activeDocument.pages) expandDocument(store.activeId)
    else panels.openDocument(store.activeId, 1, true)
  }
}

watch(() => store.messageSequence, () => {
  statusMessage.value = store.lastSelectionMessage
  window.clearTimeout(statusTimer)
  statusTimer = window.setTimeout(() => { statusMessage.value = '' }, 2400)
})
watch(columnsOpen, open => overlay('columns', open))
watch(dialog, value => overlay('dialog', Boolean(value)))
watch(actionDialog, value => overlay('action', Boolean(value)))
onBeforeUnmount(() => {
  vector.stopStatus()
  unsubReaderChanged?.()
  window.clearTimeout(statusTimer)
})
</script>

<template>
  <TooltipProvider :delay-duration="300">
    <div ref="catalogue" class="catalogue search-modern">
      <Tabs class="catalogue-tabs min-h-0 min-w-0 flex-1 gap-4" :model-value="vector.mode" @update:model-value="changeMode">
        <header class="catalogue-header flex min-w-0 flex-wrap items-center gap-4">
          <h1 class="text-2xl leading-8 font-semibold">全目</h1>
          <TabsList class="min-h-8 max-w-full flex-wrap justify-start bg-transparent" aria-label="检索模式">
            <TabsTrigger
              v-for="mode in modes"
              :key="mode.key"
              :value="mode.key"
              :aria-label="mode.label"
              class="h-8 px-4 py-0 data-[state=active]:bg-accent data-[state=active]:text-accent-foreground"
            >
              <component :is="mode.icon" class="size-4" aria-hidden="true" />
              {{ compact && contentWidth < 224 ? mode.label.slice(0, 2) : mode.label }}
            </TabsTrigger>
          </TabsList>
          <Tooltip v-if="vector.mode === 'normal'">
            <TooltipTrigger as-child>
              <Button
                type="button"
                variant="ghost"
                :size="compact && contentWidth < 264 ? 'icon-sm' : 'sm'"
                aria-controls="normal-search"
                :aria-label="searchOpen ? '收起检索栏' : '展开检索栏'"
                :aria-expanded="searchOpen"
                @click="toggleSearch"
              >
                <component :is="searchOpen ? ChevronUp : ChevronDown" class="size-4" aria-hidden="true" />
                <span v-if="!compact || contentWidth >= 264">{{ searchOpen ? '收起检索栏' : '展开检索栏' }}</span>
              </Button>
            </TooltipTrigger>
            <TooltipContent side="bottom">{{ searchOpen ? '收起检索栏' : '展开检索栏' }}</TooltipContent>
          </Tooltip>
          <div class="header-actions ml-auto flex min-w-0 flex-wrap items-center gap-2">
            <Tooltip v-if="compact && library.ready && vector.mode === 'normal'">
              <TooltipTrigger as-child>
                <Button
                  type="button" size="icon-sm" variant="ghost" aria-label="文献工具"
                  aria-controls="catalogue-tools" :aria-expanded="toolsOpen" @click="toolsOpen = !toolsOpen"
                ><MoreHorizontal class="size-4" aria-hidden="true" /></Button>
              </TooltipTrigger>
              <TooltipContent side="bottom">文献工具</TooltipContent>
            </Tooltip>
            <div
              v-show="!compact || toolsOpen || vector.mode !== 'normal'"
              id="catalogue-tools" class="catalogue-tools flex min-w-0 flex-wrap items-center gap-2"
            >
              <LocateSourceDialog @open-edition="(doc, loc) => edition = { document: doc, location: loc as any }" />
              <CatalogueTools v-if="cataloguing && vector.mode === 'normal'" ref="catalogueTools" />
            </div>
            <Tooltip v-if="library.ready && vector.mode === 'normal'">
              <TooltipTrigger as-child>
                <Button
                  type="button"
                  size="icon-sm"
                  variant="ghost"
                  aria-label="刷新全目"
                  :disabled="store.loading"
                  @click="store.refreshReal()"
                ><RefreshCw class="size-4" aria-hidden="true" /></Button>
              </TooltipTrigger>
              <TooltipContent side="bottom">刷新全目</TooltipContent>
            </Tooltip>
            <Dialog v-if="vector.mode === 'normal'" v-model:open="columnsOpen">
              <Tooltip>
                <TooltipTrigger as-child>
                  <DialogTrigger as-child>
                    <Button type="button" size="icon-sm" variant="ghost" aria-label="列与宽度设置">
                      <Columns3 class="size-4" aria-hidden="true" />
                    </Button>
                  </DialogTrigger>
                </TooltipTrigger>
                <TooltipContent side="bottom">列与宽度设置</TooltipContent>
              </Tooltip>
              <ColumnsMenu @close="columnsOpen = false" />
            </Dialog>
            <Tooltip>
              <TooltipTrigger as-child>
                <Button
                  type="button"
                  class="preview-toggle"
                  size="icon-sm"
                  variant="outline"
                  :aria-label="panels.dockOpen ? '收起工作区' : '显示工作区'"
                  :disabled="!panels.allTabs.length && store.activeId === null"
                  @click="togglePanels"
                >
                  <component :is="panels.dockOpen ? PanelRightClose : PanelRightOpen" class="size-4" aria-hidden="true" />
                </Button>
              </TooltipTrigger>
              <TooltipContent side="bottom">{{ panels.dockOpen ? '收起工作区' : '显示工作区' }}</TooltipContent>
            </Tooltip>
          </div>
        </header>
        <TabsContent value="normal" class="normal-results flex min-h-0 min-w-0 flex-col gap-4">
          <section v-show="searchOpen" id="normal-search" class="search-panel search-zone grid min-w-0 shrink-0 gap-2" aria-label="检索">
            <SearchBuilder :compact="compact">
              <template v-if="cataloguing" #version>
                <div class="flex min-w-0 flex-wrap items-center gap-2 text-sm text-muted-foreground">
                  <label for="catalogue-text-source">全文版本</label>
                  <Select
                    :model-value="store.draft.textSource ?? 'adopted'"
                    :disabled="store.loading"
                    @update:model-value="changeTextSource"
                    @update:open="overlay('text-source', $event)"
                  >
                    <SelectTrigger id="catalogue-text-source" size="sm" aria-label="全文版本"><SelectValue /></SelectTrigger>
                    <SelectContent class="search-modern">
                      <SelectItem value="adopted">已采用正文</SelectItem>
                      <SelectItem value="manual">手录版</SelectItem>
                      <SelectItem value="ocr">OCR 版</SelectItem>
                    </SelectContent>
                  </Select>
                  <PendingOcrDialog @process="ids => action('ocr', ids)" />
                </div>
              </template>
            </SearchBuilder>
            <span v-if="cataloguing && byEdition" class="text-xs leading-6 text-muted-foreground">每部文献的命中页数和词次分别取单版最高值</span>
            <AppliedFilters v-if="store.scopeIds !== null || store.appliedChips.length" />
          </section>

          <section class="workspace web1-workspace flex min-w-0 flex-1 flex-col rounded-lg border border-border bg-card">
            <p v-if="!searchOpen && store.validationError" role="alert" class="wrap-anywhere p-4 text-sm text-destructive">
              {{ store.validationError }}
            </p>
            <PublicationTimeline v-if="store.total || (!store.loading && !store.catalogueError)" class="px-4 py-2" :compact="compact" />
            <div class="results-panel flex min-w-0 flex-1 flex-col border-t border-border">
              <BatchToolbar @open="openDialog" @action="kind => action(kind, store.batchTargets.map(doc => doc.id))" />
              <div
                v-if="store.textSearchActive"
                class="search-results-summary flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2 text-xs leading-6 text-muted-foreground"
              >
                <span v-if="!compact || !searchOpen">“{{ store.applied.keyword || '全文条件' }}” · {{ store.total }} 部文献</span>
                <div class="flex flex-wrap items-center gap-2 text-info tabular-nums" role="group" aria-label="词次统计状态">
                  <strong>{{ store.totalHits }} 个命中页</strong>
                  <strong v-if="store.totalOccurrences !== null">{{ store.totalOccurrences }} 次关键词出现</strong>
                  <span v-else-if="store.statisticsState === 'running'" role="status">
                    {{ store.loading ? '正在确认同段结果或词次排序' : '正在统计词次' }} · {{ store.statisticsCompleted }} / {{ store.statisticsTotal }} 部
                  </span>
                  <span v-else-if="store.statisticsState === 'paused'">词次统计已暂停</span>
                  <span v-else-if="store.statisticsState === 'unsupported'">词次暂不可用</span>
                  <span v-if="store.statisticsError" role="alert" class="text-destructive">{{ store.statisticsError }}</span>
                  <Button v-if="store.statisticsState === 'running'" size="sm" variant="ghost" @click="store.stopStatistics">停止统计</Button>
                  <Button v-if="store.statisticsState === 'paused' && !store.loading" size="sm" variant="ghost" @click="store.resumeStatistics">继续统计</Button>
                  <Button v-if="store.statisticsState === 'error' && !store.loading" size="sm" variant="ghost" @click="store.refreshReal">刷新并重试统计</Button>
                </div>
              </div>
              <div
                v-if="store.sortProgress"
                :class="store.total ? 'flex shrink-0 flex-wrap items-center gap-4 border-b border-border px-4 py-2' : 'empty-state'"
              >
                <div class="flex min-w-0 flex-col gap-2 text-sm text-muted-foreground tabular-nums" role="status">
                  <span>
                    <template v-if="store.sortProgress.stage === 'rows'">正在读取本页处理状态</template>
                    <template v-else>正在按{{ store.sortProgress.key === 'ocr' ? ' OCR 完成情况' : '向量化状态' }}排序</template>
                    · 已核对 {{ store.sortProgress.completed.toLocaleString('zh-CN') }} / {{ store.sortProgress.total.toLocaleString('zh-CN') }} 部
                  </span>
                  <Progress aria-label="全目排序进度" :model-value="100 * store.sortProgress.completed / store.sortProgress.total" />
                </div>
                <Button v-if="store.sortProgress.stage === 'rows'" size="sm" variant="outline" @click="store.stopSort()">停止读取</Button>
                <Button v-else-if="store.total" size="sm" variant="outline" @click="store.stopSort()">停止排序</Button>
                <Button v-else variant="outline" @click="store.setSort('id', false)">按文献 ID 打开</Button>
              </div>
              <div v-else-if="store.catalogueError" class="empty-state">
                <h2 class="text-base font-semibold text-foreground">未能读取全目</h2>
                <p role="alert" class="max-w-full text-destructive wrap-anywhere">{{ store.catalogueError }}</p>
                <div class="flex flex-wrap justify-center gap-2">
                  <Button @click="store.refreshReal()">重新读取</Button>
                  <Button v-if="store.preferences.sortKey !== 'id'" variant="outline" @click="store.setSort('id', false)">按文献 ID 打开</Button>
                </div>
              </div>
              <div v-else-if="store.loading && !store.total" class="empty-state" role="status">正在读取全目…</div>
              <div v-else-if="!store.total" class="empty-state">
                <FileSearch class="size-6" aria-hidden="true" />
                <h2 class="text-base font-semibold text-foreground">{{ library.ready && !library.value.counts.documents ? '资料库尚无文献' : '没有匹配文献' }}</h2>
                <p>{{ library.ready && !library.value.counts.documents ? '先到文献管理添加资料。' : '当前关键词、范围和高级条件没有交集。' }}</p>
                <div class="flex flex-wrap justify-center gap-2">
                  <Button v-if="library.ready && !library.value.counts.documents" @click="store.activeNav = 'documents'">添加资料</Button>
                  <Button variant="outline" @click="store.clearAdvanced">清空高级条件</Button>
                  <Button v-if="store.scopeIds !== null" variant="outline" @click="store.cancelScope">取消圈定</Button>
                </div>
              </div>
              <CatalogueTable v-if="store.total" @expand="expandDocument" @edition="openEdition" @open-hit="openHit">
                <template #actions="{ doc, row }">
                  <ContextMenuItem @select="action('ocr', [doc.id])">OCR 处理</ContextMenuItem>
                  <ContextMenuItem v-if="vectorizationNeeded(doc)" @select="action('embed', [doc.id])">向量化（缺失页）</ContextMenuItem>
                  <ContextMenuItem v-if="cataloguing && doc.uuid" @select="openEdition(doc)">正文版本与原件</ContextMenuItem>
                  <ContextMenuItem v-if="cataloguing" @select="catalogueTools?.openEntry(doc.id)">编辑题录</ContextMenuItem>
                  <ContextMenuItem @select="action('metadata', [doc.id])">修改元数据</ContextMenuItem>
                  <ContextMenuItem @select="dialog = { kind: 'cite', targets: [{ ...doc }], opener: row }">引用 / Zotero</ContextMenuItem>
                  <ContextMenuItem variant="destructive" :disabled="library.active" @select="dialog = { kind: 'delete', targets: [{ ...doc }] }">删除</ContextMenuItem>
                  <ContextMenuItem @select="action('sources', [doc.id])">查看源文件</ContextMenuItem>
                  <ContextMenuItem @select="action('read', [doc.id])">打开阅览</ContextMenuItem>
                </template>
              </CatalogueTable>
              <div v-if="store.pageSizeError" role="alert" class="flex min-w-0 shrink-0 flex-wrap items-center gap-2 border-t border-border px-4 py-2 text-sm text-destructive">
                <span class="wrap-anywhere">{{ store.pageSizeError }}</span>
                <Button size="sm" variant="outline" @click="store.retryPageSize">重试更改每页条数</Button>
              </div>
              <footer v-if="store.total || (!store.loading && !store.catalogueError)" class="pagination flex shrink-0 flex-wrap items-center justify-between gap-4 border-t border-border px-4 py-2 text-xs text-muted-foreground tabular-nums">
                <span>{{ startRow }}–{{ endRow }} / {{ store.total }} 部<span v-if="store.loading"> · 正在查询…</span></span>
                <div class="flex flex-wrap items-center gap-2">
                  <Button size="sm" variant="outline" :disabled="store.loading || store.pageIndex === 0" @click="store.setPage(store.pageIndex - 1)">上一页</Button>
                  <span>第 {{ store.pageIndex + 1 }} / {{ store.pageCount }} 页</span>
                  <Button size="sm" variant="outline" :disabled="store.loading || store.pageIndex + 1 >= store.pageCount" @click="store.setPage(store.pageIndex + 1)">下一页</Button>
                </div>
                <div class="page-tools flex flex-wrap items-center gap-2">
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    class="h-auto min-h-8 max-w-full whitespace-normal"
                    :disabled="store.loading || store.selectionLoading || !store.total"
                    @click="store.selectAllResults"
                  >{{ store.selectionLoading ? '正在准备全部目标…' : '选择全部结果（' + store.total + ' 部）' }}</Button>
                  <label class="flex items-center gap-2">
                    每页
                    <Select
                      :model-value="store.pageSize"
                      :disabled="store.loading"
                      @update:open="overlay('page-size', $event)"
                      @update:model-value="store.setPageSize(Number($event) as 20 | 50 | 100)"
                    >
                      <SelectTrigger size="sm" aria-label="每页" class="w-20"><SelectValue /></SelectTrigger>
                      <SelectContent class="search-modern">
                        <SelectItem v-for="size in [20, 50, 100]" :key="size" :value="size">{{ size }}</SelectItem>
                      </SelectContent>
                    </Select>
                  </label>
                </div>
              </footer>
            </div>
          </section>
        </TabsContent>
        <TabsContent value="vector" class="flex min-h-0 min-w-0 flex-col">
          <VectorSearchWorkspace
            @embed="ids => action('embed', ids)"
            @open-settings="store.activeNav = 'settings'"
            @switch-normal="vector.setMode('normal')"
          />
        </TabsContent>
      </Tabs>
      <Transition name="status">
        <div v-if="statusMessage" class="status-message" role="status">{{ statusMessage }}</div>
      </Transition>
      <EditionWorkspace
        v-if="edition"
        :key="edition.document.uuid"
        :document="edition.document"
        :location="edition.location"
        @close="edition = null"
      />
      <ZoteroBatchImportDialog v-if="dialog?.kind === 'zotero-import'" :targets="dialog.targets" @close="dialog = null" />
      <ZoteroCitationDialog v-else-if="dialog?.kind === 'cite'" :targets="dialog.targets" :opener="dialog.opener" @close="dialog = null" />
      <TargetPreviewDialog v-else-if="dialog" :kind="dialog.kind" :targets="dialog.targets" @close="dialog = null" />
      <CatalogueActionDialog v-if="actionDialog" :kind="actionDialog.kind" :ids="actionDialog.ids" @close="actionDialog = null" />
    </div>
  </TooltipProvider>
</template>

<style scoped>
.catalogue {
  container: catalogue / inline-size;
  display: flex;
  flex-direction: column;
  gap: 16px;
  flex: 1 0 0;
  min-height: 0;
  min-width: 0;
  overflow-wrap: anywhere;
}
.catalogue-header { flex: none; row-gap: 8px; }
.catalogue-tools:empty { display: none; }
@container catalogue (min-width: 480px) and (max-width: 847px) {
  .header-actions:has(.catalogue-tools > *) { width: 100%; }
  .catalogue-tools { margin-inline-end: auto; }
}
@container catalogue (max-width: 479px) {
  .catalogue-tabs, .normal-results, .catalogue-header, .pagination { gap: 8px; }
  .catalogue-header [data-slot="tabs-list"] { flex: 1 0 calc(100% - 56px); }
  .catalogue-header [data-slot="tabs-trigger"] { padding-inline: 8px; }
  .search-results-summary { padding: 8px; }
  .page-tools { justify-content: space-between; }
}
@container catalogue (width < 280px) {
  .catalogue-header [data-slot="tabs-trigger"] svg { display: none; }
}
@container catalogue (width < 224px) {
  .catalogue-header, .header-actions, .pagination > div { column-gap: 0; }
  .catalogue-header [data-slot="tabs-list"] { gap: 0; }
  .pagination > div { justify-content: space-between; width: 100%; }
  .pagination [data-slot="button"] { white-space: normal; }
  .pagination > div:not(.page-tools) { font-size: 12px; }
  .pagination > div:not(.page-tools) [data-slot="button"] { padding-inline: 0; min-width: 48px; }
}
.workspace, .results-panel { flex: 1 0 auto; min-height: 0; }
.empty-state {
  display: grid;
  justify-items: center;
  align-content: center;
  gap: 8px;
  flex: 1;
  min-height: 224px;
  padding: 16px;
  text-align: center;
  color: var(--muted-foreground);
}
.status-message {
  position: fixed;
  bottom: 16px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 40;
  max-width: calc(100vw - 32px);
  padding: 8px 16px;
  border-radius: var(--radius-control);
  background: var(--foreground);
  color: var(--card);
  box-shadow: var(--elevation-overlay);
  pointer-events: none;
}
.status-enter-active, .status-leave-active { transition: opacity 150ms; }
.status-enter-from, .status-leave-to { opacity: 0; }
</style>
