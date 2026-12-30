<script setup lang="ts">
import type { PrimitiveProps } from "reka-ui"
import type { HTMLAttributes } from "vue"
import { reactiveOmit } from "@vueuse/core"
import { cn } from "@/lib/utils"
import { Primitive } from "reka-ui"
import { computed } from "vue"
import { useCommand } from "."

const props = defineProps<PrimitiveProps & { class?: HTMLAttributes["class"] }>()

const delegatedProps = reactiveOmit(props, "class")

const { filterState, allItems } = useCommand()
const isRender = computed(() => filterState.search
  ? filterState.filtered.count === 0
  : allItems.value.size === 0)
</script>

<template>
  <Primitive
    v-if="isRender"
    data-slot="command-empty"
    v-bind="delegatedProps"
    role="status"
    :class="cn('px-4 py-6 text-center text-sm leading-6 text-muted-foreground', props.class)"
  >
    <slot />
  </Primitive>
</template>
