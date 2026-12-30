<script setup lang="ts">
import type { HTMLAttributes } from "vue"
import { cn } from "@/lib/utils"

const props = defineProps<{
  class?: HTMLAttributes["class"]
}>()
</script>

<template>
  <th
    data-slot="table-head"
    :class="cn('h-12 px-4 py-2 text-left align-middle text-sm leading-6 font-medium whitespace-nowrap text-foreground', props.class)"
  >
    <slot />
  </th>
</template>

