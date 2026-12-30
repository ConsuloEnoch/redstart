<script setup lang="ts">
import type { HTMLAttributes } from "vue"
import { cn } from "@/lib/utils"

const props = defineProps<{
  class?: HTMLAttributes["class"]
}>()
</script>

<template>
  <tr
    data-slot="table-row"
    :class="cn('h-12 border-b border-border transition-colors duration-150 motion-reduce:transition-none hover:bg-muted data-[state=selected]:bg-accent', props.class)"
  >
    <slot />
  </tr>
</template>

