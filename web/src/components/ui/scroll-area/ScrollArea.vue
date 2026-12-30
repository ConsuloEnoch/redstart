<script setup lang="ts">
import type { ScrollAreaRootProps } from "reka-ui"
import type { HTMLAttributes } from "vue"
import { useAttrs } from "vue"
import { reactiveOmit } from "@vueuse/core"
import { cn } from "@/lib/utils"
import {
  ScrollAreaCorner,
  ScrollAreaRoot,
  ScrollAreaViewport,
} from "reka-ui"
import ScrollBar from "./ScrollBar.vue"

const props = defineProps<ScrollAreaRootProps & { class?: HTMLAttributes["class"] }>()
const attrs = useAttrs()

function accessibleAttribute(name: string) {
  return typeof attrs[name] === "string" ? attrs[name] as string : undefined
}

const delegatedProps = reactiveOmit(props, "class")
</script>

<template>
  <ScrollAreaRoot
    data-slot="scroll-area"
    v-bind="delegatedProps"
    :class="cn('relative', props.class)"
  >
    <ScrollAreaViewport
      data-slot="scroll-area-viewport"
      :role="accessibleAttribute('aria-label') || accessibleAttribute('aria-labelledby') ? 'region' : undefined"
      :aria-label="accessibleAttribute('aria-label')"
      :aria-labelledby="accessibleAttribute('aria-labelledby')"
      :aria-describedby="accessibleAttribute('aria-describedby')"
      class="focus-visible:ring-ring size-full rounded-[inherit] transition-[color,box-shadow] duration-150 outline-none focus-visible:ring-2 motion-reduce:transition-none"
    >
      <slot />
    </ScrollAreaViewport>
    <ScrollBar />
    <ScrollAreaCorner />
  </ScrollAreaRoot>
</template>
