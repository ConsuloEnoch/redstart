<script setup lang="ts">
import { Download, MoreHorizontal, Quote, Send, Tags, Trash2 } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { useWorkbenchStore } from '../stores/workbench'
defineEmits<{
  open: [kind: 'export' | 'cite' | 'zotero-import' | 'tags' | 'delete' | 'more']
  action: [kind: 'ocr' | 'embed' | 'sources' | 'read']
}>()
const store = useWorkbenchStore()
</script>

<template>
  <div v-if="store.selectedCount" class="batch-bar flex min-w-0 flex-wrap items-center gap-2 border-b border-border bg-info-soft p-4 text-sm" aria-label="批量操作">
    <strong>已选 {{ store.selectedCount }} 部<span>，本页 {{ store.checkedOnPage }} 部</span></strong>
    <Button size="sm" variant="outline" type="button" @click="store.scopeSelected">在所选中检索</Button>
    <Button
      size="sm" variant="ghost" type="button"
      :disabled="store.selectionLoading || store.batchTargets.length !== store.selectedCount"
      @click="$emit('open', 'zotero-import')"
    >
      <Send class="size-4" aria-hidden="true" />批量导入 Zotero
    </Button>
    <Button size="sm" variant="ghost" type="button" @click="$emit('action', 'ocr')">批量 OCR</Button>
    <Button size="sm" variant="ghost" type="button" @click="$emit('action', 'embed')">批量向量化</Button>
    <Button size="sm" variant="ghost" type="button" @click="$emit('action', 'sources')">查看源文件</Button>
    <Button size="sm" variant="ghost" type="button" @click="$emit('action', 'read')">打开阅览</Button>
    <Button size="sm" variant="ghost" type="button" title="查看导出限制与 CLI 替代用法" @click="$emit('open', 'export')">
      <Download class="size-4" aria-hidden="true" />导出正文（暂未接入）
    </Button>
    <Button size="sm" variant="ghost" type="button" title="Zotero 书目关联与 Word 引文" @click="$emit('open', 'cite')">
      <Quote class="size-4" aria-hidden="true" />引用
    </Button>
    <Button size="sm" variant="ghost" type="button" title="查看标签编辑限制与 CLI 替代用法" @click="$emit('open', 'tags')">
      <Tags class="size-4" aria-hidden="true" />编辑标签（暂未接入）
    </Button>
    <Button size="sm" variant="ghost" class="text-destructive" type="button" @click="$emit('open', 'delete')">
      <Trash2 class="size-4" aria-hidden="true" />删除
    </Button>
    <Button size="sm" variant="ghost" type="button" @click="$emit('open', 'more')">
      <MoreHorizontal class="size-4" aria-hidden="true" />查看目标（只读预览）
    </Button>
    <Button size="sm" variant="ghost" type="button" @click="store.clearSelection">清空选择</Button>
  </div>
</template>

<style scoped>
.batch-bar { flex: none; overflow-wrap: anywhere; }
@container catalogue (max-width: 639px) {
  .batch-bar { padding: 8px; }
  .batch-bar [data-slot="button"] { min-height: 32px; max-width: 100%; height: auto; white-space: normal; }
}
</style>
