<script setup lang="ts">
import type { ListboxFilterProps } from "reka-ui"
import type { HTMLAttributes } from "vue"
import { Search } from "@lucide/vue"
import { reactiveOmit } from "@vueuse/core"
import { cn } from "@/lib/utils"
import { ListboxFilter, useForwardProps } from "reka-ui"
import { useCommand } from "."

defineOptions({
  inheritAttrs: false,
})

const props = defineProps<ListboxFilterProps & {
  class?: HTMLAttributes["class"]
}>()

const delegatedProps = reactiveOmit(props, "class")

const forwardedProps = useForwardProps(delegatedProps)

const { filterState } = useCommand()
</script>

<template>
  <div
    data-slot="command-input-wrapper"
    class="flex h-10 items-center gap-2 rounded-md border-b px-4 transition-shadow duration-150 focus-within:ring-2 focus-within:ring-ring focus-within:ring-inset motion-reduce:transition-none"
  >
    <Search class="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
    <ListboxFilter
      v-bind="{ ...forwardedProps, ...$attrs }"
      v-model="filterState.search"
      data-slot="command-input"
      auto-focus
      :class="cn('placeholder:text-muted-foreground flex h-10 w-full min-w-0 bg-transparent py-2 text-sm leading-6 outline-none disabled:cursor-not-allowed disabled:opacity-50', props.class)"
    />
  </div>
</template>
