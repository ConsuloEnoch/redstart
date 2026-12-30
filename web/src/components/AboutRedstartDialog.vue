<script setup lang="ts">
import { watch } from 'vue'
import { Button } from '@/components/ui/button'
import {
  Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from '@/components/ui/dialog'
import { useCatalogueOverlay } from './useCatalogueOverlay'

const open = defineModel<boolean>('open', { required: true })
const emit = defineEmits<{ closed: [] }>()
const overlay = useCatalogueOverlay()
const appIcon = document.querySelector<HTMLLinkElement>('link[rel="icon"]')?.href ?? './shiliao.ico'
const version = __APP_VERSION__

watch(open, visible => {
  if (visible) overlay('about', true)
}, { immediate: true, flush: 'sync' })

// The native help view must stay hidden until the closing animation finishes.
function afterClose() {
  if (open.value) return
  overlay('about', false)
  emit('closed')
}
</script>

<template>
  <Dialog v-model:open="open">
    <DialogContent
      class="search-modern flex min-w-0 max-w-sm flex-col"
      :show-close-button="false"
      @close-auto-focus.prevent="afterClose"
    >
      <DialogHeader class="shrink-0 pr-0">
        <DialogTitle>关于水渠</DialogTitle>
      </DialogHeader>
      <div class="flex min-h-0 items-center gap-4 overflow-y-auto">
        <img :src="appIcon" alt="" width="64" height="64" class="size-16 shrink-0" draggable="false" />
        <DialogDescription class="grid min-w-0 gap-2">
          <strong class="text-base leading-6 font-semibold text-foreground">水渠（Redstart）</strong>
          <span class="tabular-nums">版本 {{ version }}</span>
        </DialogDescription>
      </div>
      <DialogFooter class="shrink-0">
        <DialogClose as-child>
          <Button type="button">关闭</Button>
        </DialogClose>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
