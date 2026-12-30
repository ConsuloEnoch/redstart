<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'
import { AlertCircle, X } from '@lucide/vue'
import { Alert, AlertDescription } from '@/components/ui/alert'
import {
  AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Field, FieldError, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { useLibraryStore } from '../stores/library'
import { suppressNativeViews } from '../nativeViews'

const library = useLibraryStore()
const id = useId()
const reason = 'library-dialog-' + id
const nameField = ref<InstanceType<typeof Input>>()
let opener: HTMLElement | null = null

watch(() => library.choosing, busy => {
  if (busy && !library.createParent && !library.pendingSwitch) {
    opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
  }
}, { flush: 'sync' })
watch(() => Boolean(library.createParent || library.pendingSwitch),
  open => suppressNativeViews(open, reason), { immediate: true, flush: 'sync' })
onBeforeUnmount(() => suppressNativeViews(false, reason))

function focusName(event: Event) {
  event.preventDefault()
  const input = nameField.value?.$el as HTMLInputElement | undefined
  input?.focus()
  input?.select()
}
function restoreFocus(event: Event) {
  event.preventDefault()
  void nextTick(() => {
    if (library.createParent || library.pendingSwitch) return
    const target = opener?.isConnected && opener !== document.body ? opener : document.querySelector<HTMLElement>('.library-picker')
    target?.focus()
    opener = null
  })
}
</script>

<template>
  <Dialog :open="!!library.createParent" @update:open="!$event && library.dismissDialog()">
    <DialogContent v-if="library.createParent" class="import-modern library-create-dialog flex min-w-0 flex-col"
      :show-close-button="false" @open-auto-focus="focusName" @close-auto-focus="restoreFocus">
      <DialogHeader class="shrink-0">
        <DialogTitle>新建资料库</DialogTitle>
        <DialogDescription>在所选位置创建一个新目录。已有资料库和文件不会被覆盖。</DialogDescription>
      </DialogHeader>
      <TooltipProvider>
        <Tooltip>
          <TooltipTrigger as-child>
            <Button type="button" variant="ghost" size="icon" class="absolute top-4 right-4 text-muted-foreground"
              aria-label="关闭建库窗口" :disabled="library.choosing" @click="library.dismissDialog">
              <X class="size-4" aria-hidden="true" />
            </Button>
          </TooltipTrigger>
          <TooltipContent>关闭建库窗口</TooltipContent>
        </Tooltip>
      </TooltipProvider>
      <form :id="id + '-form'" class="grid min-h-0 min-w-0 gap-4 overflow-y-auto wrap-anywhere p-2 -mx-2"
        :aria-busy="library.choosing" @submit.prevent="library.create">
        <p v-if="library.active" role="status" class="text-sm text-warning">任务进行中，结束后可以创建资料库。</p>
        <Field :data-invalid="!!library.error">
          <FieldLabel :for="id + '-name'">资料库名称</FieldLabel>
          <Input :id="id + '-name'" ref="nameField" v-model="library.name" aria-label="资料库名称"
            :aria-invalid="!!library.error" :aria-describedby="library.error ? id + '-error' : undefined"
            :readonly="library.choosing" @input="library.error = ''" />
          <FieldError v-if="library.error" :id="id + '-error'">{{ library.error }}</FieldError>
        </Field>
        <div class="grid min-w-0 gap-2 text-sm leading-6">
          <span class="font-medium">保存位置</span>
          <p class="rounded-md bg-muted p-4 text-muted-foreground">{{ library.createParent.displayPath }}</p>
        </div>
      </form>
      <DialogFooter class="shrink-0">
        <Button type="button" variant="outline" :disabled="library.choosing" @click="library.dismissDialog">取消</Button>
        <Button :form="id + '-form'" type="submit" :disabled="library.switchBlocked">
          {{ library.choosing ? '正在创建…' : '创建并打开' }}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>

  <AlertDialog :open="!!library.pendingSwitch" @update:open="!$event && library.dismissDialog()">
    <AlertDialogContent v-if="library.pendingSwitch" class="import-modern flex min-w-0 flex-col overflow-hidden"
      @close-auto-focus="restoreFocus">
      <AlertDialogHeader class="shrink-0">
        <AlertDialogTitle>切换资料库？</AlertDialogTitle>
        <AlertDialogDescription>当前库的任务历史与已完成成果保留。切换后会清空导入预检草稿和查询，关闭不属于新库的阅览标签。</AlertDialogDescription>
      </AlertDialogHeader>
      <div class="grid min-h-0 min-w-0 gap-4 overflow-y-auto wrap-anywhere text-sm leading-6">
        <div class="grid min-w-0 gap-2">
          <span class="font-medium">当前资料库</span>
          <p>{{ library.value.name }}</p>
          <p class="text-muted-foreground">{{ library.value.path }}</p>
        </div>
        <div class="grid min-w-0 gap-2 rounded-md bg-muted p-4">
          <span class="font-medium">{{ library.pendingSwitch.mode === 'create' ? '新资料库的保存位置' : '将要打开的资料库' }}</span>
          <p>{{ library.pendingSwitch.grant.displayPath }}</p>
        </div>
        <Alert v-if="library.error || library.active" variant="destructive">
          <AlertCircle aria-hidden="true" />
          <AlertDescription class="text-sm">{{ library.error || '任务进行中，结束后可以切换资料库。' }}</AlertDescription>
        </Alert>
      </div>
      <AlertDialogFooter class="shrink-0">
        <AlertDialogCancel class="font-sans" :disabled="library.choosing">取消</AlertDialogCancel>
        <Button :disabled="library.switchBlocked" @click="library.confirmSwitch">
          {{ library.choosing ? '正在处理…' : library.pendingSwitch.mode === 'create' ? '继续新建' : '确认切换' }}
        </Button>
      </AlertDialogFooter>
    </AlertDialogContent>
  </AlertDialog>
</template>
