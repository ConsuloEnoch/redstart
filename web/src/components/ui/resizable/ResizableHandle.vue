<script setup lang="ts">
import type { SplitterResizeHandleEmits, SplitterResizeHandleProps } from "reka-ui"
import type { HTMLAttributes } from "vue"
import { GripVertical } from "@lucide/vue"
import { reactiveOmit } from "@vueuse/core"
import { cn } from "@/lib/utils"
import { SplitterResizeHandle, useForwardPropsEmits } from "reka-ui"

const props = defineProps<SplitterResizeHandleProps & { class?: HTMLAttributes["class"], withHandle?: boolean }>()
const emits = defineEmits<SplitterResizeHandleEmits>()

const delegatedProps = reactiveOmit(props, "class", "withHandle")
const forwarded = useForwardPropsEmits(delegatedProps, emits)
</script>

<template>
  <SplitterResizeHandle
    data-slot="resizable-handle"
    v-bind="forwarded"
    :class="cn('bg-border focus-visible:ring-ring relative flex w-2 cursor-col-resize items-center justify-center outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-offset-2 data-[orientation=vertical]:h-2 data-[orientation=vertical]:w-full data-[orientation=vertical]:cursor-row-resize [&[data-orientation=vertical]>div]:rotate-90', props.class)"
  >
    <template v-if="props.withHandle">
      <div class="bg-muted z-10 flex h-6 w-4 items-center justify-center rounded-md border">
        <slot>
          <GripVertical class="size-4" />
        </slot>
      </div>
    </template>
  </SplitterResizeHandle>
</template>
