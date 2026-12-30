<script setup lang="ts">
import type { ScrollAreaScrollbarProps } from "reka-ui"
import type { HTMLAttributes } from "vue"
import { reactiveOmit } from "@vueuse/core"
import { cn } from "@/lib/utils"
import { ScrollAreaScrollbar, ScrollAreaThumb } from "reka-ui"

const props = withDefaults(defineProps<ScrollAreaScrollbarProps & { class?: HTMLAttributes["class"] }>(), {
  orientation: "vertical",
})

const delegatedProps = reactiveOmit(props, "class")
</script>

<template>
  <ScrollAreaScrollbar
    data-slot="scroll-area-scrollbar"
    v-bind="delegatedProps"
    :class="
      cn('bg-muted flex touch-none p-0 transition-colors duration-150 select-none motion-reduce:transition-none',
         orientation === 'vertical'
           && 'h-full w-2',
         orientation === 'horizontal'
           && 'h-2 flex-col',
         props.class)"
  >
    <ScrollAreaThumb
      data-slot="scroll-area-thumb"
      class="bg-muted-foreground relative flex-1 rounded-full"
    />
  </ScrollAreaScrollbar>
</template>
