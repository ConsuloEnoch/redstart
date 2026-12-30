<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { AlertTriangle, Check, ChevronDown, Folder, RefreshCw, Send } from '@lucide/vue'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { Command, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList } from '@/components/ui/command'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Field, FieldLabel } from '@/components/ui/field'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { Progress } from '@/components/ui/progress'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import type {
  ZoteroCollection, ZoteroCommitResult, ZoteroCreatePreview, ZoteroCreatePreviewItem, ZoteroLibraryDescriptor,
} from '../../electron/contracts'
import type { DemoDocument } from '../domain/catalogue'
import { useLibraryStore } from '../stores/library'

const props = defineProps<{ targets: DemoDocument[] }>()
const emit = defineEmits<{ close: [] }>()
const library = useLibraryStore()
const generation = library.value.generation
const api = window.shiliao?.zotero
const opener = document.activeElement
const originalTargets = props.targets.map(({ id, uuid }) => ({ id, uuid }))
const targets = shallowRef(originalTargets)
const content = ref<HTMLElement>()
const libraries = ref<ZoteroLibraryDescriptor[]>([])
const destination = ref('user')
const destinationKey = (lib: ZoteroLibraryDescriptor) => lib.type === 'group' ? 'group:' + lib.groupID : 'user'
const targetLibrary = computed(() => libraries.value.find(lib => destinationKey(lib) === destination.value))
const folders = shallowRef<ZoteroCollection[]>([])
const folder = shallowRef<ZoteroCollection>()
const folderOpen = ref(false)
const folderSupport = ref(false)
let folderInstance = ''
const folderPath = computed(() => folder.value?.path.join(' › ') || '不指定分类')
function sameFolder(a?: ZoteroCollection | null, b?: ZoteroCollection | null) {
  return a?.key === b?.key && JSON.stringify(a?.path) === JSON.stringify(b?.path)
}
const stage = ref<'loading' | 'preview' | 'writing' | 'done' | 'error'>('loading')
const error = ref('')
const stopping = ref(false)
const writing = computed(() => stage.value === 'writing')
let revision = 0
let activeRequest = ''
let disposed = false
const current = () => !disposed && generation === library.value.generation && library.ready
const message = (reason: unknown) => reason instanceof Error ? reason.message : String(reason)

// Keep preview tokens, IPC responses and DOM pages bounded, independent of the catalogue page size.
const batchSize = 10
const pageSize = 20
const previews = shallowRef<ZoteroCreatePreview[]>([])
const prepared = ref(0)
const selected = ref(new Set<number>())
const excluded = new Set<number>()
const outcomes = ref(new Map<number, ZoteroCommitResult['results'][number]>())
const page = ref(0)
const issuesOnly = ref(false)
const rows = computed(() => previews.value.flatMap(preview => preview.items))
const eligible = (row: ZoteroCreatePreviewItem) =>
  !row.blockedReason && (row.alreadyLinked ? row.membership === 'available' : !!row.fields.title?.trim())
const ready = computed(() => rows.value.filter(eligible))
const linked = computed(() => rows.value.filter(row => row.alreadyLinked && !row.blockedReason && !eligible(row)).length)
const toFile = computed(() => ready.value.filter(row => row.alreadyLinked && selected.value.has(row.docId)).length)
const blocked = computed(() => rows.value.length - ready.value.length - linked.value)
const created = computed(() => Array.from(outcomes.value.values()).filter(row => row.status === 'created').length)
const filed = computed(() => Array.from(outcomes.value.values()).filter(row => row.status === 'filed').length)
const retryIds = computed(() => rows.value.filter(row => {
  const result = outcomes.value.get(row.docId)
  return selected.value.has(row.docId) && (!result || ['failed', 'cancelled'].includes(result.status))
}).map(row => row.docId))
const problems = computed(() => rows.value.filter(row => {
  if (!eligible(row)) return !row.alreadyLinked || !!row.blockedReason
  const status = outcomes.value.get(row.docId)?.status
  return selected.value.has(row.docId) && !['created', 'filed', 'skipped'].includes(status ?? '')
}))
const visible = computed(() => issuesOnly.value ? problems.value : rows.value)
const pages = computed(() => Math.ceil(visible.value.length / pageSize))
const pageRows = computed(() => visible.value.slice(page.value * pageSize, (page.value + 1) * pageSize))
const types = computed(() => previews.value[0]?.itemTypeLabels ?? {})
const fieldNames: Record<string, string> = {
  publisher: '出版者', place: '出版地', edition: '版次', ISBN: 'ISBN',
  archive: '馆藏', archiveLocation: '全宗', callNumber: '档号／索书号', extra: '附加信息',
}
const labels: Record<string, string> = {
  created: '已导入', skipped: '已跳过', failed: '导入失败', cancelled: '未执行', uncertain: '待核实',
  conflict: '关联冲突', unknown: '回执待核实', filed: '已加入分类',
}
function rowStatus(row: ZoteroCreatePreviewItem) {
  if (row.blockedReason) return '待核对'
  if (row.membership === 'included') return '已在分类中'
  if (row.membership === 'other_library') return '已关联其他库'
  if (row.alreadyLinked && !eligible(row)) return '已关联'
  if (!eligible(row)) return '待核对'
  if (!selected.value.has(row.docId)) return '未选中'
  const result = outcomes.value.get(row.docId)
  if (result) return labels[result.status] ?? '待核实'
  if (stage.value === 'done') return '未执行'
  return row.alreadyLinked ? '仅加入分类' : '待导入'
}
function rowDetails(row: ZoteroCreatePreviewItem) {
  return Object.entries(row.fields).filter(([field, value]) => field !== 'title' && field !== 'date' && value)
}
function author(row: ZoteroCreatePreviewItem) {
  return row.creators.map(c => c.name || [c.lastName, c.firstName].filter(Boolean).join('')).join('、')
}
function setPage(index: number) {
  page.value = index
  if (content.value) content.value.scrollTop = 0
}
function changeSelection(id: number, include: boolean) {
  if (include) {
    selected.value.add(id)
    excluded.delete(id)
  } else {
    selected.value.delete(id)
    excluded.add(id)
  }
}
function selectAll(include: boolean) {
  for (const row of ready.value) changeSelection(row.docId, include)
}

function chooseFolder(value?: ZoteroCollection) {
  folderOpen.value = false
  if (writing.value || stage.value === 'done') return
  folder.value = value
  void preview(undefined, false)
}

async function preview(ids?: number[], reloadFolders = true) {
  if (!current() || writing.value) return
  if (ids) {
    const remaining = new Set(ids)
    targets.value = originalTargets.filter(doc => remaining.has(doc.id))
  }
  const ticket = ++revision
  const requestedFolder = folder.value
  const valid = () => ticket === revision && current()
  error.value = ''
  stage.value = 'loading'
  prepared.value = 0
  previews.value = []
  selected.value.clear()
  outcomes.value.clear()
  issuesOnly.value = false
  setPage(0)
  try {
    if (!api) throw new Error('当前桌面端未提供 Zotero 接口。')
    const status = await api.status()
    if (!valid()) return
    if (!status.ok) throw new Error(status.error.message)
    const bridge = status.result
    libraries.value = bridge.libraries
    folderSupport.value = !!bridge.collectionsEnabled
    if (!bridge.connected) throw new Error(bridge.error || '请启动 Zotero 并启用「水渠桥接」加载项。')
    if (!bridge.verified) throw new Error('当前 Zotero 版本尚未通过写入验证。')
    if (!bridge.writeEnabled) throw new Error('请先在 Zotero 的「水渠桥接」加载项中启用写入。')
    if (!targetLibrary.value?.editable) throw new Error('请选择可写的 Zotero 目标库。')
    const target = { ...targetLibrary.value }
    if (bridge.collectionsEnabled && bridge.instanceId && reloadFolders) {
      const response = await api.collections(generation, target, bridge.instanceId)
      if (!valid()) return
      if (!response.ok) throw new Error(response.error.message)
      const list = response.result
      if (list.generation !== generation || list.instanceId !== bridge.instanceId ||
          destinationKey(list.library) !== destination.value) {
        throw new Error('Zotero 文库已变化，请刷新预览。')
      }
      const changedInstance = folderInstance !== list.instanceId
      folders.value = list.collections
      folderInstance = list.instanceId
      if (requestedFolder && changedInstance) {
        folder.value = undefined
        throw new Error('Zotero 实例已变化，请重新选择分类。')
      }
    }
    if (requestedFolder && (!bridge.collectionsEnabled || folderInstance !== bridge.instanceId ||
        !folders.value.some(item => sameFolder(item, requestedFolder)))) {
      throw new Error('原分类已不可用，请重新选择目标分类。')
    }
    const groups: ZoteroCreatePreview[] = []
    for (let start = 0; start < targets.value.length; start += batchSize) {
      const group = targets.value.slice(start, start + batchSize)
      const response = await api.previewCreate(generation, group.map(doc => doc.id), target, undefined, requestedFolder)
      if (!valid()) return
      if (!response.ok) throw new Error(response.error.message)
      const result = response.result
      if (result.generation !== generation || result.instanceId !== bridge.instanceId ||
          destinationKey(result.library) !== destination.value || !sameFolder(result.collection, requestedFolder) ||
          result.items.length !== group.length ||
          result.items.some((row, i) => row.docId !== group[i]!.id ||
            (group[i]!.uuid && row.documentUuid !== group[i]!.uuid))) {
        throw new Error('文献或目标库已变化，请刷新后核对。')
      }
      groups.push(result)
      prepared.value += group.length
    }
    previews.value = groups
    selected.value = new Set(ready.value.map(row => row.docId).filter(id => !excluded.has(id)))
    stage.value = 'preview'
  } catch (reason) {
    if (!valid()) return
    stage.value = 'error'
    error.value = message(reason)
  }
}

async function stop() {
  if (stopping.value || !writing.value) return
  stopping.value = true
  if (!activeRequest) return
  try {
    await api?.cancel(activeRequest)
  } catch (reason) {
    if (current() && writing.value) error.value = message(reason)
  }
}

async function submit() {
  if (!current() || !api || stage.value !== 'preview' || !selected.value.size) return
  stage.value = 'writing'
  stopping.value = false
  error.value = ''
  setPage(0)
  let inFlight: ZoteroCreatePreviewItem[] = []
  try {
    for (const group of previews.value) {
      if (stopping.value || !current()) break
      const entries = group.items.filter(row => selected.value.has(row.docId))
      if (!entries.length) continue
      inFlight = entries
      activeRequest = 'zbatch-' + crypto.randomUUID()
      const response = await api.commitCreate(
        generation, group.previewToken, undefined, activeRequest, entries.map(row => row.docId),
      )
      activeRequest = ''
      if (!current()) return
      if (!response.ok) {
        if (['library_read_only', 'version_unverified', 'preview_expired', 'instance_mismatch', 'write_disabled',
          'collection_changed', 'collection_unsupported', 'bad_collection'].includes(response.error.code))
          inFlight = []
        throw new Error(response.error.message)
      }
      const results = response.result.results
      if (results.length !== entries.length ||
          results.some((row, i) => row.docId !== entries[i]!.docId || row.documentUuid !== entries[i]!.documentUuid)) {
        throw new Error('导入回执与预览不一致，请核对关联状态。')
      }
      for (const row of results) outcomes.value.set(row.docId, row)
      inFlight = []
      if (response.result.cancelled || response.result.interrupted) break
    }
  } catch (reason) {
    if (!current()) return
    error.value = message(reason)
    for (const { docId, documentUuid, title } of inFlight) {
      outcomes.value.set(docId, { docId, documentUuid, title, status: 'unknown',
        message: '未收到完整回执，请在「引用」中核实关联后再导入。' })
    }
  } finally {
    activeRequest = ''
    if (current()) {
      stage.value = 'done'
      issuesOnly.value = problems.value.length > 0
      await nextTick()
      setPage(0)
    }
  }
}

watch(destination, () => {
  folders.value = []
  folder.value = undefined
  folderOpen.value = false
  folderInstance = ''
  void preview()
}, { flush: 'sync' })
watch(() => library.value.generation, () => emit('close'))
onMounted(() => { void preview() })
onBeforeUnmount(() => {
  disposed = true
  if (activeRequest) void stop()
})
function restoreFocus(event: Event) {
  if (current() && opener instanceof HTMLElement && opener.isConnected) {
    event.preventDefault()
    opener.focus({ preventScroll: true })
  }
}
</script>

<template>
  <Dialog :open="true" @update:open="!$event && !writing && emit('close')">
    <DialogContent
      class="import-modern flex min-w-0 max-w-2xl flex-col"
      :show-close-button="!writing"
      @close-auto-focus="restoreFocus"
    >
      <DialogHeader class="shrink-0">
        <DialogTitle>批量导入 Zotero</DialogTitle>
        <DialogDescription>已选 {{ targets.length }} 部文献。导入书目信息并建立关联，原件和正文保留在当前资料库。</DialogDescription>
        <p v-if="folder" class="max-h-16 overflow-y-auto text-sm leading-6 wrap-anywhere">
          {{ targetLibrary?.name }} › {{ folderPath }}
        </p>
      </DialogHeader>

      <div ref="content" class="citation-body -mx-2 grid min-h-0 min-w-0 content-start gap-4 overflow-y-auto overscroll-contain p-2 text-sm leading-6 wrap-anywhere">
        <p v-if="!library.ready" class="text-muted-foreground">请先打开资料库，再勾选要导入的文献。</p>
        <template v-else>
          <div v-if="stage !== 'done' && !writing" class="flex min-w-0 flex-wrap items-end gap-2">
            <Field v-if="libraries.length" class="min-w-0 flex-1 basis-40">
              <FieldLabel for="batch-zotero-library">Zotero 目标库</FieldLabel>
              <Select v-model="destination">
                <SelectTrigger id="batch-zotero-library" class="w-full min-w-0" aria-label="Zotero 目标库">
                  <SelectValue class="min-w-0 truncate" placeholder="选择目标库" />
                </SelectTrigger>
                <SelectContent class="import-modern">
                  <SelectItem v-for="lib in libraries" :key="destinationKey(lib)" :value="destinationKey(lib)">
                    {{ lib.name || '我的文库' }}{{ lib.editable ? '' : '（只读）' }}
                  </SelectItem>
                </SelectContent>
              </Select>
            </Field>
            <Field v-if="targetLibrary?.editable && folderSupport" class="min-w-0 flex-1 basis-56">
              <FieldLabel for="batch-zotero-folder">目标分类</FieldLabel>
              <Popover v-model:open="folderOpen">
                <PopoverTrigger as-child>
                  <Button
                    id="batch-zotero-folder" variant="outline" role="combobox" aria-label="Zotero 目标分类"
                    :aria-expanded="folderOpen" class="w-full min-w-0 justify-start"
                    :disabled="stage === 'loading' && !folders.length"
                  >
                    <Folder class="size-4 shrink-0" aria-hidden="true" />
                    <span class="min-w-0 flex-1 truncate text-left">{{ folderPath }}</span>
                    <ChevronDown class="size-4 shrink-0" aria-hidden="true" />
                  </Button>
                </PopoverTrigger>
                <PopoverContent align="end" class="import-modern w-96 p-0">
                  <Command class="max-h-(--reka-popover-content-available-height)">
                    <CommandInput aria-label="搜索分类" placeholder="搜索分类或上级文件夹" />
                    <CommandList class="min-h-0 p-2">
                      <CommandEmpty>没有匹配的分类</CommandEmpty>
                      <CommandGroup class="p-0">
                        <CommandItem value="root" @select="chooseFolder()">
                          <Folder aria-hidden="true" />不指定分类
                          <Check v-if="!folder" class="ml-auto" aria-hidden="true" />
                        </CommandItem>
                        <CommandItem
                          v-for="item in folders" :key="item.key" :value="item.key" class="py-2"
                          @select="chooseFolder(item)"
                        >
                          <Folder aria-hidden="true" />
                          <span class="min-w-0 flex-1 wrap-anywhere">{{ item.path.join(' › ') }}</span>
                          <Check v-if="sameFolder(item, folder)" aria-hidden="true" />
                        </CommandItem>
                      </CommandGroup>
                    </CommandList>
                  </Command>
                </PopoverContent>
              </Popover>
            </Field>
            <Button variant="outline" :disabled="stage === 'loading'" @click="preview()">
              <RefreshCw class="size-4" aria-hidden="true" />刷新预览
            </Button>
          </div>
          <p v-else-if="!folder" class="text-muted-foreground">目标库 · {{ targetLibrary?.name }}</p>
          <p v-if="stage === 'preview' && !folderSupport" class="text-muted-foreground">
            指定分类需要「水渠桥接」加载项 0.1.2 或更高版本。更新后请刷新预览。
          </p>
          <p v-else-if="stage === 'preview' && !folders.length" class="text-muted-foreground">
            此文库暂无分类。可先在 Zotero 中新建分类，再刷新预览。
          </p>
          <Alert v-if="error" variant="destructive">
            <AlertTriangle aria-hidden="true" /><AlertDescription class="text-sm">{{ error }}</AlertDescription>
          </Alert>
          <div v-if="stage === 'loading'" role="status" class="grid gap-2 tabular-nums">
            正在核对书目 {{ prepared }} / {{ targets.length }}
            <Progress :model-value="prepared * 100 / targets.length" aria-label="核对书目进度" />
          </div>
          <div v-if="stage === 'preview'" class="grid gap-2">
            <p class="text-muted-foreground">{{ previews[0]?.syncNotice }} 已有同名书目时可先取消勾选，再到「引用」查找绑定。</p>
            <div class="flex flex-wrap items-center gap-4 tabular-nums">
              <label class="flex items-center gap-2">
                <Checkbox
                  :model-value="selected.size === 0 ? false : selected.size === ready.length ? true : 'indeterminate'"
                  :disabled="!ready.length"
                  @update:model-value="selectAll($event === true)"
                />
                全选可导入项（{{ ready.length }}）
              </label>
              <span v-if="toFile" class="text-muted-foreground">仅加入分类 {{ toFile }} 部</span>
              <span v-if="linked" class="text-muted-foreground">已关联 {{ linked }} 部，自动跳过</span>
              <span v-if="blocked" class="text-warning">待核对 {{ blocked }} 部</span>
            </div>
          </div>
          <div v-if="writing" role="status" class="grid gap-2 tabular-nums">
            {{ stopping ? '正在停止' : '正在导入' }} · 已处理 {{ outcomes.size }} / {{ selected.size }} 部
            <Progress :model-value="outcomes.size * 100 / selected.size" aria-label="导入 Zotero 进度" />
          </div>
          <div v-if="stage === 'done'" class="flex flex-wrap items-center justify-between gap-2">
            <p role="status" class="font-semibold tabular-nums">
              已导入 {{ created }} 部<span v-if="filed"> · 仅归类 {{ filed }} 部</span> · 跳过 {{ rows.length - created - filed - problems.length }} 部 · 待处理 {{ problems.length }} 部
            </p>
            <Button v-if="problems.length" size="sm" variant="outline" @click="issuesOnly = !issuesOnly; setPage(0)">
              {{ issuesOnly ? '查看全部结果' : '只看待处理' }}
            </Button>
          </div>
          <ul v-if="pageRows.length" class="m-0 grid min-w-0 list-none divide-y border-y p-0" aria-label="Zotero 导入清单">
            <li v-for="row in pageRows" :key="row.documentUuid" class="flex min-w-0 items-start gap-2 py-2">
              <Checkbox
                v-if="stage === 'preview'" class="mt-2 shrink-0"
                :disabled="!eligible(row)"
                :model-value="selected.has(row.docId)"
                :aria-label="'导入 ' + row.title"
                @update:model-value="changeSelection(row.docId, $event === true)"
              />
              <Collapsible v-slot="{ open }" class="grid min-w-0 flex-1 gap-2">
                <div class="flex min-w-0 items-start gap-2">
                  <div class="min-w-0 flex-1">
                    <strong class="font-semibold">{{ row.title || '题名未填' }}</strong>
                    <p class="text-muted-foreground">
                      {{ [types[row.itemType] ?? row.itemType, author(row), row.fields.date].filter(Boolean).join(' · ') }}
                    </p>
                  </div>
                  <CollapsibleTrigger v-if="!row.alreadyLinked && eligible(row) && rowDetails(row).length && stage === 'preview'" as-child>
                    <Button size="sm" variant="ghost" :aria-label="(open ? '收起书目 ' : '查看书目 ') + row.title">
                      {{ open ? '收起' : '明细' }}<ChevronDown class="size-4" :class="{ 'rotate-180': open }" aria-hidden="true" />
                    </Button>
                  </CollapsibleTrigger>
                  <Badge
                    :class="{
                      'bg-success-soft text-success': ['created', 'filed'].includes(outcomes.get(row.docId)?.status ?? ''),
                      'bg-warning-soft text-warning': row.blockedReason || ['failed', 'uncertain', 'unknown', 'conflict'].includes(outcomes.get(row.docId)?.status ?? ''),
                    }"
                    variant="secondary"
                  >
                    {{ rowStatus(row) }}
                  </Badge>
                </div>
                <p v-if="row.blockedReason" class="text-warning">{{ row.blockedReason }}</p>
                <p v-else-if="outcomes.has(row.docId)" class="text-muted-foreground">{{ outcomes.get(row.docId)?.message }}</p>
                <template v-else-if="!row.alreadyLinked">
                  <p v-for="warning in row.warnings" :key="warning" class="text-warning">{{ warning }}</p>
                  <CollapsibleContent v-if="stage === 'preview'">
                    <dl class="m-0 grid min-w-0 gap-2 rounded-lg bg-muted p-2">
                      <div v-for="[key, value] in rowDetails(row)" :key="key" class="flex min-w-0 gap-4">
                        <dt class="shrink-0 text-muted-foreground">{{ fieldNames[key] || key }}</dt>
                        <dd class="m-0 min-w-0 whitespace-pre-wrap">{{ value }}</dd>
                      </div>
                    </dl>
                  </CollapsibleContent>
                </template>
              </Collapsible>
            </li>
          </ul>
        </template>
      </div>

      <DialogFooter class="shrink-0 flex-wrap items-center border-t pt-4">
        <div v-if="pages > 1" class="mr-auto flex flex-wrap items-center gap-2 text-sm tabular-nums">
          <Button size="sm" variant="outline" :disabled="!page" @click="setPage(page - 1)">上一页</Button>
          {{ page + 1 }} / {{ pages }}
          <Button size="sm" variant="outline" :disabled="page + 1 === pages" @click="setPage(page + 1)">下一页</Button>
        </div>
        <Button v-if="writing" variant="destructive" :disabled="stopping" @click="stop">停止余下操作</Button>
        <template v-else>
          <Button variant="outline" @click="emit('close')">关闭</Button>
          <Button v-if="stage === 'preview'" :disabled="!selected.size" @click="submit">
            <Send class="size-4" aria-hidden="true" />确认导入 {{ selected.size }} 部
          </Button>
          <Button v-else-if="stage === 'done' && retryIds.length" @click="preview(retryIds)">重新预览未完成项</Button>
        </template>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
