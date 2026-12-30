<script setup lang="ts">
import type { SliderRootEmits, SliderRootProps } from "reka-ui"
import type { HTMLAttributes } from "vue"
import { useAttrs } from "vue"
import { reactiveOmit } from "@vueuse/core"
import { cn } from "@/lib/utils"
import { SliderRange, SliderRoot, SliderThumb, SliderTrack, useForwardPropsEmits } from "reka-ui"

defineOptions({ inheritAttrs: false })

const props = defineProps<SliderRootProps & {
  class?: HTMLAttributes["class"]
  thumbLabels?: string[]
}>()
const emits = defineEmits<SliderRootEmits>()
const attrs = useAttrs()

const delegatedProps = reactiveOmit(props, "class", "thumbLabels")

const forwarded = useForwardPropsEmits(delegatedProps, emits)

function thumbAria(index: number) {
  const individualLabel = props.thumbLabels?.[index]
  const sharedLabel = typeof attrs["aria-label"] === "string" ? attrs["aria-label"] : undefined
  const labelledby = typeof attrs["aria-labelledby"] === "string" ? attrs["aria-labelledby"] : undefined
  const describedby = typeof attrs["aria-describedby"] === "string" ? attrs["aria-describedby"] : undefined
  return {
    "aria-label": individualLabel ?? sharedLabel,
    "aria-labelledby": individualLabel ? undefined : labelledby,
    "aria-describedby": describedby,
  }
}
</script>

<template>
  <SliderRoot
    v-slot="{ modelValue }"
    data-slot="slider"
    :class="cn(
      'relative flex min-h-10 w-full touch-none items-center select-none data-[disabled]:opacity-50 data-[orientation=vertical]:h-full data-[orientation=vertical]:min-h-44 data-[orientation=vertical]:w-auto data-[orientation=vertical]:flex-col',
      props.class,
    )"
    v-bind="{ ...$attrs, ...forwarded }"
  >
    <SliderTrack
      data-slot="slider-track"
      class="bg-muted relative grow overflow-hidden rounded-full data-[orientation=horizontal]:h-2 data-[orientation=horizontal]:w-full data-[orientation=vertical]:h-full data-[orientation=vertical]:w-2"
    >
      <SliderRange
        data-slot="slider-range"
        class="bg-primary absolute data-[orientation=horizontal]:h-full data-[orientation=vertical]:w-full"
      />
    </SliderTrack>

    <SliderThumb
      v-for="(_, key) in modelValue"
      :key="key"
      data-slot="slider-thumb"
      v-bind="thumbAria(key)"
      class="bg-card border-primary ring-ring block size-4 shrink-0 rounded-full border shadow-none transition-[color,box-shadow] duration-150 outline-none hover:bg-accent focus-visible:ring-2 disabled:pointer-events-none disabled:opacity-50 motion-reduce:transition-none"
    />
  </SliderRoot>
</template>
