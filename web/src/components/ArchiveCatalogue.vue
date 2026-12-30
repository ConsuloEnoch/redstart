<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ChevronDown, ChevronRight } from '@lucide/vue'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader } from '@/components/ui/card'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { catalogueRequest } from '../catalogueAdmin'
import { useLibraryStore } from '../stores/library'
import { usePanelStore } from '../stores/panels'
import { useWorkbenchStore } from '../stores/workbench'
import { useSettingsOverlay } from './useSettingsOverlay'

type Group = { label: string; count: number }
type Item = {
  id: number; uuid: string; title: string; identifier: string; originals: number
  fonds: string; series: string; volume: string; signature: string
}
type Source = {
  fileId: number; hash: string; name: string; missing: boolean; role: string; basis: string
  page: number | null; version: string | null; pageUuid: string | null; physical: number | null
}
type Catalogue = { level: number; offset: number; more: boolean; rows: (Group | Item)[] }
type Detail = { item: Item; offset: number; more: boolean; sources: Source[] }
const names = ['全宗', '目录', '案卷', '档号']
const api = window.shiliao?.cataloguing
const overlay = useSettingsOverlay()
const panels = usePanelStore()
const library = useLibraryStore()
const workbench = useWorkbenchStore()
const open = ref(false)
const keyword = ref('')
const applied = ref('')
const trail = ref<string[]>([])
const page = ref<Catalogue>()
const detail = ref<Detail>()
const levels = ref<string[]>([])
const selected = ref<Source>()
const basis = ref('摘录')
const physical = ref('1')
const bodyPage = ref('1')
const message = ref('')
const busy = ref(false)
const error = ref('')
const offset = computed(() => detail.value?.offset ?? page.value?.offset ?? 0)
const more = computed(() => detail.value?.more ?? page.value?.more)
const blocked = computed(() => busy.value || library.switchBlocked)
const values = (item: Item) => [item.fonds, item.series, item.volume, item.identifier]
const dirty = computed(() => !!detail.value && levels.value.some((text, i) => text !== values(detail.value!.item)[i]))
const identity = (item: Item) => ({ id: item.id, uuid: item.uuid, signature: item.signature })
let revision = 0

async function request<T>(operation: string, args: Record<string, unknown>, receive: (result: T) => void) {
  if (blocked.value) return
  busy.value = true
  message.value = error.value = ''
  const ticket = ++revision
  try {
    const result = await catalogueRequest<T>(library.value.generation, operation, args)
    if (ticket !== revision) return
    receive(result)
    return true
  } catch (exc) {
    if (ticket === revision) error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (ticket === revision) busy.value = false
  }
}
function browse(next: string[] = trail.value, start = 0, term = '') {
  if (dirty.value) return
  return request<Catalogue>('archive-browse', { trail: next, keyword: term, offset: start }, result => {
    detail.value = selected.value = undefined
    page.value = result
    trail.value = next
    applied.value = keyword.value = term
  })
}
function selectItem(item: Item, start = 0) {
  return request<Detail>('archive-detail', { ...identity(item), offset: start }, result => {
    detail.value = result
    levels.value = values(result.item)
    selected.value = undefined
  })
}
function turn(start: number) {
  if (detail.value) return selectItem(detail.value.item, start)
  return browse(trail.value, start, applied.value)
}
function saveLevels() {
  if (!detail.value || !dirty.value) return
  void request<Item>('archive-levels', { ...identity(detail.value.item), levels: levels.value }, item => {
    detail.value!.item = item
    levels.value = values(item)
    message.value = '档案层级已保存。'
    void workbench.refreshReal()
  })
}
function chooseSource(row: Source) {
  selected.value = row
  physical.value = String(row.physical || 1)
  bodyPage.value = String(row.page || 1)
  basis.value = '摘录'
}
async function saveLink() {
  if (!detail.value || !selected.value) return
  const item = detail.value.item
  const saved = await request('archive-link', {
    ...identity(item), basis: basis.value, fileId: selected.value.fileId, hash: selected.value.hash,
    physical: Number(physical.value), page: Number(bodyPage.value),
  }, () => { selected.value = undefined })
  if (saved && await selectItem(item, offset.value)) message.value = '来源对应已保存。'
}
function showSource(source: Source) {
  const item = detail.value?.item
  if (!item || source.missing) return
  const id = panels.openSource(item.id, source.page || 1)
  const tab = panels.allTabs.find(row => row.id === id)
  if (!tab) { error.value = panels.openError || '暂时无法打开原件。'; return }
  tab.title = item.title + ' · ' + source.name
  tab.resourceKey = 'source:' + library.value.generation + ':' + source.fileId
  tab.state = {
    docId: item.id, documentUuid: item.uuid, fileId: source.fileId, sourceFileId: source.fileId,
    sourcePageNo: source.physical || 1, page: source.page || 1,
    libraryGeneration: library.value.generation, libraryPath: library.value.path ?? '',
  }
}
async function attach() {
  if (blocked.value || !api?.attachOriginal || !detail.value) return
  const item = detail.value.item
  const ticket = ++revision
  error.value = ''
  busy.value = true
  try {
    const result = await api.attachOriginal(library.value.generation, item.id, item.uuid)
    if (ticket !== revision || !result) return
    busy.value = false
    await selectItem(item)
    if (library.value.generation && !error.value) void library.refresh()
  } catch (exc) {
    if (ticket === revision) error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (ticket === revision) busy.value = false
  }
}

watch(open, show => { if (show && !page.value) void browse() })
watch(() => library.value.generation, () => {
  ++revision
  page.value = detail.value = selected.value = undefined
  trail.value = []
  keyword.value = applied.value = message.value = error.value = ''
  busy.value = open.value = false
})
onBeforeUnmount(() => { ++revision })
</script>

<template>
  <Collapsible v-model:open="open" class="min-w-0">
    <Card class="min-w-0 gap-4">
      <CardHeader class="flex min-w-0 flex-wrap items-center justify-between gap-2">
        <div class="grid min-w-0 gap-2">
          <h2 class="text-base font-semibold leading-6">档案目录与来源</h2>
          <p class="text-muted-foreground">逐级查看全宗、目录、案卷与文件，核对同一件档案的不同原件和页码。</p>
        </div>
        <CollapsibleTrigger as-child>
          <Button variant="outline" :disabled="blocked && !open">
            <component :is="open ? ChevronDown : ChevronRight" class="size-4" aria-hidden="true" />
            {{ open ? '收起档案目录' : '浏览档案目录' }}
          </Button>
        </CollapsibleTrigger>
      </CardHeader>
      <CollapsibleContent>
        <CardContent class="grid min-w-0 gap-4">
          <div class="flex min-w-0 flex-wrap items-center gap-2" aria-label="当前档案层级">
            <Button size="sm" variant="secondary" :disabled="blocked || dirty" @click="browse([])">全部全宗</Button>
            <Button
              v-for="(value, i) in trail" :key="i" size="sm" variant="outline"
              class="h-auto min-h-8 max-w-full whitespace-normal wrap-anywhere" :disabled="blocked || dirty"
              @click="browse(trail.slice(0, i + 1))"
            >{{ names[i] }} · {{ value || '未填' }}</Button>
          </div>
          <Alert v-if="error" variant="destructive"><AlertDescription>{{ error }}</AlertDescription></Alert>
          <p v-if="message || busy" role="status" class="text-muted-foreground">{{ busy ? '处理中…' : message }}</p>
          <template v-if="!detail">
            <form class="flex flex-wrap items-end gap-2" @submit.prevent="browse(trail, 0, keyword.trim())">
              <label class="grid min-w-0 grow gap-2">按档号或题名查找<Input v-model="keyword" maxlength="500" /></label>
              <Button type="submit" variant="outline" :disabled="blocked">查找档案</Button>
            </form>
            <p v-if="page && !page.rows.length && !busy" class="text-muted-foreground">当前层级暂无记录。可按题名查找未分组的文献。</p>
            <ul class="m-0 grid min-w-0 list-none gap-2 p-0">
              <li v-for="row in page?.rows" :key="'id' in row ? row.id : row.label" class="min-w-0">
                <Button
                  v-if="'id' in row" variant="outline" :disabled="blocked"
                  class="h-auto min-h-12 w-full flex-wrap justify-between whitespace-normal wrap-anywhere" @click="selectItem(row)"
                >
                  <span>{{ row.identifier || '未编档号' }} · {{ row.title }}</span>
                  <span class="text-xs text-muted-foreground">{{ row.fonds }} {{ row.series }} {{ row.volume }} · {{ row.originals ? row.originals + ' 件原件' : '仅题录' }}</span>
                </Button>
                <Button
                  v-else variant="outline" :disabled="blocked"
                  class="h-auto min-h-12 w-full flex-wrap justify-between whitespace-normal wrap-anywhere"
                  @click="browse([...trail, row.label])"
                >
                  <span>{{ names[trail.length] }} · {{ row.label || '未填' }}</span>
                  <span class="tabular-nums">{{ row.count }} 件</span>
                </Button>
              </li>
            </ul>
          </template>
          <template v-else>
            <div class="flex min-w-0 flex-wrap items-center justify-between gap-2">
              <h3 class="font-semibold wrap-anywhere">{{ detail.item.title }}</h3>
              <Button variant="outline" size="sm" :disabled="blocked || dirty" @click="browse(trail, page?.offset, applied)">返回目录</Button>
            </div>
            <form class="@container grid min-w-0 gap-4" @submit.prevent="saveLevels">
              <div class="grid min-w-0 gap-4 @2xl:grid-cols-2">
                <label v-for="(name, i) in names" :key="name" class="grid min-w-0 gap-2">
                  {{ name }}
                  <Input v-model="levels[i]" maxlength="500" :disabled="blocked" />
                </label>
              </div>
              <div class="flex flex-wrap gap-2">
                <Button type="submit" :disabled="blocked || !dirty">保存层级</Button>
                <Button v-if="dirty" variant="outline" :disabled="blocked" @click="levels = values(detail.item)">放弃修改</Button>
                <Button v-if="api?.attachOriginal" variant="outline" :disabled="blocked || dirty" @click="attach">补入原件</Button>
              </div>
            </form>
            <p v-if="!detail.sources.length" class="text-muted-foreground">仅有题录，尚未登记原件。</p>
            <section v-for="(source, index) in detail.sources" :key="index" class="grid min-w-0 gap-2 border-t border-border pt-4">
              <p class="font-medium wrap-anywhere">{{ source.name }}</p>
              <p v-if="source.missing" class="text-warning">原件缺失，请核对备份。</p>
              <p v-if="source.page" class="text-muted-foreground">
                {{ source.version }} 第 {{ source.page }} 页 · 原件第 {{ source.physical }} 页 ·
                {{ source.basis.startsWith('archive:') ? source.basis.slice(8) : source.role === 'body' ? '正文来源' : '对照来源' }}
              </p>
              <p v-else class="text-muted-foreground">尚未对应到正文页。</p>
              <div class="flex flex-wrap gap-2">
                <Button size="sm" variant="outline" :disabled="blocked || source.missing" @click="showSource(source)">打开原件</Button>
                <Button size="sm" variant="outline" :disabled="blocked || source.missing || dirty" @click="chooseSource(source)">对应正文页</Button>
              </div>
              <form v-if="selected === source" class="grid min-w-0 gap-4" @submit.prevent="saveLink">
                <div class="flex min-w-0 flex-wrap gap-4">
                  <label class="grid min-w-0 gap-2">采用版正文页<Input v-model="bodyPage" inputmode="numeric" /></label>
                  <label class="grid min-w-0 gap-2">原件页<Input v-model="physical" inputmode="numeric" /></label>
                  <label class="grid min-w-0 gap-2">
                    来源类型
                    <Select v-model="basis" @update:open="overlay('origin-type', $event)">
                      <SelectTrigger><SelectValue /></SelectTrigger>
                      <SelectContent class="import-modern">
                        <SelectItem v-for="role in ['原抄','摘录','补录']" :key="role" :value="role">{{ role }}</SelectItem>
                      </SelectContent>
                    </Select>
                  </label>
                </div>
                <div class="flex flex-wrap gap-2">
                  <Button type="submit" :disabled="blocked || dirty">保存来源对应</Button>
                  <Button variant="outline" type="button" :disabled="blocked" @click="selected = undefined">取消</Button>
                </div>
              </form>
            </section>
          </template>
          <div v-if="offset || more" class="flex flex-wrap items-center gap-2">
            <Button variant="outline" size="sm" :disabled="blocked || dirty || !offset" @click="turn(offset - 30)">上一页</Button>
            <Button variant="outline" size="sm" :disabled="blocked || dirty || !more" @click="turn(offset + 30)">下一页</Button>
          </div>
        </CardContent>
      </CollapsibleContent>
    </Card>
  </Collapsible>
</template>
