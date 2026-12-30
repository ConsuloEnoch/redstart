<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { LocateFixed } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Field, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { suppressNativeViews } from '../nativeViews'
import { useLibraryStore } from '../stores/library'
import { usePanelStore } from '../stores/panels'
import { useWorkbenchStore } from '../stores/workbench'

const emit = defineEmits<{ openEdition: [doc: { id: number; uuid: string; title: string }, location: Record<string, unknown>] }>()
const library = useLibraryStore()
const panels = usePanelStore()
const workbench = useWorkbenchStore()

const open = ref(false)
const uriInput = ref('')
const error = ref('')
const busy = ref(false)
const reason = 'locate-source-' + crypto.randomUUID()
let unsubLocate: (() => void) | undefined
let disposed = false

watch(open, value => suppressNativeViews(value, reason))

function decodeBase64UrlUtf8(token: string): string {
  const normalized = token.replace(/-/g, '+').replace(/_/g, '/')
  const padded = normalized + '='.repeat((4 - (normalized.length % 4)) % 4)
  const binary = atob(padded)
  const bytes = Uint8Array.from(binary, ch => ch.charCodeAt(0))
  return new TextDecoder('utf-8', { fatal: true }).decode(bytes)
}

function parseUri(raw: string): Record<string, unknown> {
  const text = raw.trim()
  if (!text || text.length > 16384) throw new Error('定位链接为空或超过长度上限。')
  if (text.startsWith('shiliao:loc/')) {
    const token = text.slice('shiliao:loc/'.length).trim()
    if (!token) throw new Error('定位链接内容为空。')
    const data = JSON.parse(decodeBase64UrlUtf8(token))
    if (!data || typeof data !== 'object') throw new Error('定位链接负载无效。')
    if (!data.libraryUuid || !data.documentUuid || !data.pageUuid) {
      throw new Error('定位链接缺少库、文献或页面身份。')
    }
    if (!Number.isSafeInteger(data.docId) || data.docId < 1 || !Number.isSafeInteger(data.pageNo) || data.pageNo < 1)
      throw new Error('定位链接缺少有效的文献 ID 或页码。')
    if (data.ranges !== undefined && (!Array.isArray(data.ranges) || data.ranges.length > 32 ||
      data.ranges.some((range: { start: number; end: number }) => !range || !Number.isSafeInteger(range.start) ||
        !Number.isSafeInteger(range.end) || range.start < 0 || range.end < range.start)))
      throw new Error('定位链接中的原文范围无效。')
    return { ...data, kind: 'loc' }
  }
  if (text.startsWith('shiliao:edition/')) {
    const data = JSON.parse(text.slice('shiliao:edition/'.length).trim())
    if (!data || typeof data !== 'object' || !data.libraryUuid || !data.documentUuid || !data.versionUuid || !data.pageUuid) {
      throw new Error('版本修订链接缺少必需身份字段。')
    }
    return { ...data, kind: 'edition' }
  }
  throw new Error('不支持的链接格式，请粘贴 shiliao:loc/... 或 shiliao:edition/...。')
}

async function jumpToUri(raw: string) {
  if (!library.ready || !window.shiliao) {
    error.value = '请先打开对应的资料库再定位出处。'
    open.value = true
    uriInput.value = raw
    return
  }
  busy.value = true
  error.value = ''
  const generation = library.value.generation
  try {
    const parsed = parseUri(raw)
    if (library.value.libraryUuid && parsed.libraryUuid !== library.value.libraryUuid) {
      throw new Error('此出处链接属于其他资料库，请先切换到对应资料库。')
    }
    const docId = typeof parsed.docId === 'number' ? parsed.docId : undefined
    if (parsed.kind === 'edition') {
      if (!docId) throw new Error('版本修订链接缺少文献 ID，请在版本窗口中打开。')
      const records = await window.shiliao.catalogue.records(generation, [docId])
      if (disposed || generation !== library.value.generation || records.generation !== generation) return
      const doc = records.rows[0]
      if (!doc || doc.uuid !== parsed.documentUuid) {
        throw new Error('未找到与链接匹配的文献记录。')
      }
      open.value = false
      emit('openEdition', { id: doc.id, uuid: doc.uuid!, title: doc.title }, parsed)
      return
    }
    if (!docId) {
      throw new Error('定位链接缺少文献 ID，请重新生成引用链接。')
    }
    const records = await window.shiliao.catalogue.records(generation, [docId])
    if (disposed || generation !== library.value.generation || records.generation !== generation) return
    const doc = records.rows[0]
    if (!doc || doc.uuid !== parsed.documentUuid) {
      throw new Error('未找到与链接匹配的文献（可能已删除或库身份不一致）。')
    }
    const pageNo = typeof parsed.pageNo === 'number' && parsed.pageNo >= 1 ? parsed.pageNo : 1
    const span = {
      libraryUuid: String(parsed.libraryUuid),
      documentUuid: String(parsed.documentUuid),
      docId,
      pageId: typeof parsed.pageId === 'number' && parsed.pageId >= 1 ? parsed.pageId : 0,
      pageNo,
      pageUuid: String(parsed.pageUuid),
      sourceFileId: null,
      textVersion: typeof parsed.textVersion === 'string' ? parsed.textVersion : '',
      bookPageLabel: typeof parsed.bookPageLabel === 'string' ? parsed.bookPageLabel : null,
      ranges: Array.isArray(parsed.ranges) ? parsed.ranges as Array<{ start: number; end: number }> : [],
    }
    workbench.registerRecords([doc])
    if (!panels.openVectorLocation(doc, span, { newTab: true })) {
      throw new Error(panels.openError || '暂时无法打开出处，请核对后重试。')
    }
    open.value = false
    uriInput.value = ''
  } catch (exc) {
    if (disposed || generation !== library.value.generation) return
    error.value = exc instanceof Error ? exc.message : String(exc)
    open.value = true
    uriInput.value = raw
  } finally {
    busy.value = false
  }
}

async function handleIncoming(fallback?: string) {
  const host = window.shiliao?.host
  // The notification and first mount can race. Only the call that atomically
  // consumed the host's pending address should open a new tab.
  const uri = host?.consumePendingLocate ? await host.consumePendingLocate() : fallback
  if (uri && !disposed) await jumpToUri(uri)
}

onMounted(() => {
  unsubLocate = window.shiliao?.host.onLocate?.(uri => { void handleIncoming(uri) })
  void handleIncoming()
})
onBeforeUnmount(() => {
  disposed = true
  unsubLocate?.()
  suppressNativeViews(false, reason)
})
</script>

<template>
  <div v-if="library.ready" class="inline-flex">
    <Button
      type="button"
      size="sm"
      variant="outline"
      aria-label="定位出处"
      @click="error = ''; open = true"
    >
      <LocateFixed class="size-4" aria-hidden="true" />
      定位出处
    </Button>
    <Dialog v-model:open="open">
      <DialogContent class="import-modern flex min-w-0 max-w-lg flex-col">
        <DialogHeader>
          <DialogTitle>定位出处</DialogTitle>
          <DialogDescription>粘贴由 MCP Agent、CLI 或版本窗口生成的 shiliao:loc/... 或 shiliao:edition/... 链接，直接跳到对应文献与页段。</DialogDescription>
        </DialogHeader>
        <form class="grid gap-4" @submit.prevent="jumpToUri(uriInput)">
          <Field>
            <FieldLabel for="locate-uri-input">出处链接</FieldLabel>
            <Input
              id="locate-uri-input"
              v-model="uriInput"
              aria-label="出处链接"
              placeholder="shiliao:loc/..."
              :disabled="busy"
            />
          </Field>
          <p v-if="error" role="alert" class="m-0 text-sm wrap-anywhere text-destructive">{{ error }}</p>
          <DialogFooter class="flex-wrap">
            <Button type="button" variant="outline" :disabled="busy" @click="open = false">取消</Button>
            <Button type="submit" :disabled="busy || !uriInput.trim()">打开并定位</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  </div>
</template>
