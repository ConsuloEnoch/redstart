<script setup lang="ts">
import { FileText } from '@lucide/vue'

defineProps<{ targets: { id: number; title: string; pages: number; publisher?: string }[] }>()
</script>

<template>
  <div class="target-list min-w-0 divide-y rounded-lg border text-sm leading-6" role="list" aria-label="固定目标">
    <div v-for="doc in targets" :key="doc.id" class="flex min-h-12 items-start gap-2 px-4 py-2" role="listitem">
      <FileText class="size-4 shrink-0 self-center text-muted-foreground" aria-hidden="true" />
      <div class="grid min-w-0 flex-1 wrap-anywhere">
        <strong class="font-medium">{{ doc.title }}</strong>
        <span class="text-xs text-muted-foreground tabular-nums">#{{ doc.id }}<template v-if="doc.publisher"> · {{ doc.publisher }}</template></span>
      </div>
      <span class="shrink-0 text-muted-foreground tabular-nums">{{ doc.pages.toLocaleString('zh-CN') }} 页</span>
    </div>
  </div>
</template>
