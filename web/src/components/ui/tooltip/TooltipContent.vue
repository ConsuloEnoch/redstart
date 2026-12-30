<script setup lang="ts">
import type { TooltipContentEmits, TooltipContentProps } from "reka-ui"
import { computed, onMounted, shallowRef, type HTMLAttributes } from "vue"
import { reactiveOmit } from "@vueuse/core"
import { cn } from "@/lib/utils"
import { TooltipArrow, TooltipContent, TooltipPortal, useForwardPropsEmits } from "reka-ui"

defineOptions({
  inheritAttrs: false,
})

const props = withDefaults(defineProps<TooltipContentProps & { class?: HTMLAttributes["class"] }>(), {
  sideOffset: 8,
})

const emits = defineEmits<TooltipContentEmits>()

// The desktop shell starts below the native caption buttons. Reka measures the
// element at placement time, in the same CSS pixels as the trigger and portal.
const shell = shallowRef<Element | null>(null)
onMounted(() => {
  shell.value = document.querySelector("#app > .desktop-menubar + .app-shell")
})
const collisionBoundary = computed(() => {
  const boundary = props.collisionBoundary
  if (!shell.value) return boundary
  if (!boundary) return shell.value
  return [shell.value, ...(Array.isArray(boundary) ? boundary : [boundary])]
})
const delegatedProps = reactiveOmit(props, "class", "collisionBoundary")
const forwarded = useForwardPropsEmits(delegatedProps, emits)
</script>

<template>
  <TooltipPortal>
    <TooltipContent
      data-slot="tooltip-content"
      v-bind="{ ...forwarded, ...$attrs }"
      :collision-boundary="collisionBoundary"
      :class="cn('bg-popover text-popover-foreground animate-in fade-in-0 zoom-in-95 data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=closed]:zoom-out-95 data-[side=bottom]:slide-in-from-top-2 data-[side=left]:slide-in-from-right-2 data-[side=right]:slide-in-from-left-2 data-[side=top]:slide-in-from-bottom-2 z-50 w-fit max-w-80 rounded-lg border border-border px-4 py-2 text-xs leading-6 text-balance shadow-overlay duration-150 motion-reduce:animate-none', props.class)"
    >
      <slot />

      <TooltipArrow class="z-50 size-2 translate-y-[calc(-50%_-_2px)] rotate-45 rounded-sm bg-popover fill-popover" />
    </TooltipContent>
  </TooltipPortal>
</template>

