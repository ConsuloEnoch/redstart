<script setup lang="ts">
import { ref, type HTMLAttributes } from "vue"
import { cn } from "@/lib/utils"

const scrollHost = ref<HTMLDivElement>()
defineExpose({ scrollHost })

const props = defineProps<{
  class?: HTMLAttributes["class"]
  tableStyle?: HTMLAttributes["style"]
  containerAttrs?: HTMLAttributes & { "data-testid"?: string }
}>()
</script>

<template>
  <div ref="scrollHost" data-slot="table-container" class="relative min-w-0 w-full overflow-auto" v-bind="props.containerAttrs">
    <table data-slot="table" :style="props.tableStyle" :class="cn('w-full caption-bottom text-sm leading-6', props.class)">
      <slot />
    </table>
  </div>
</template>
