<script setup lang="ts">
import { LockKeyhole, X } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { useWorkbenchStore } from '../stores/workbench'

const store = useWorkbenchStore()
</script>

<template>
  <div class="applied-filters flex min-w-0 flex-wrap items-center gap-2 text-xs leading-6" role="group" aria-label="已应用条件">
    <span v-if="store.scopeIds === null" class="scope-chip text-muted-foreground">范围：全部文献</span>
    <Button v-else class="scope-active" type="button" variant="secondary" size="sm" @click="store.cancelScope">
      <LockKeyhole class="size-4" aria-hidden="true" />
      圈定范围：{{ store.scopeIds.size }} 部
      <X class="size-4" aria-hidden="true" />
    </Button>
    <Button
      v-for="chip in store.appliedChips"
      :key="chip.key"
      type="button"
      size="sm"
      variant="secondary"
      class="max-w-full"
      @click="store.removeChip(chip.key)"
    >
      <span class="truncate" :title="chip.label">{{ chip.label }}</span>
      <X class="size-4" aria-hidden="true" />
    </Button>
  </div>
</template>
