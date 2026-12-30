<script setup lang="ts">
import type { ToasterProps } from "vue-sonner"
import { CircleCheckIcon, InfoIcon, Loader2Icon, OctagonXIcon, TriangleAlertIcon, XIcon } from "@lucide/vue"
import { cn } from "@/lib/utils"
import { Toaster as Sonner } from "vue-sonner"

const props = defineProps<ToasterProps>()
</script>

<template>
  <Sonner
    v-bind="props"
    data-project-sonner
    :class="cn('toaster group', props.class)"
    :style="{
      '--normal-bg': 'var(--popover)',
      '--normal-text': 'var(--popover-foreground)',
      '--normal-border': 'var(--border)',
      '--success-bg': 'var(--success-soft)',
      '--success-text': 'var(--success)',
      '--success-border': 'var(--success)',
      '--info-bg': 'var(--info-soft)',
      '--info-text': 'var(--info)',
      '--info-border': 'var(--info)',
      '--warning-bg': 'var(--warning-soft)',
      '--warning-text': 'var(--warning)',
      '--warning-border': 'var(--warning)',
      '--error-bg': 'var(--destructive-soft)',
      '--error-text': 'var(--destructive)',
      '--error-border': 'var(--destructive)',
      '--gray2': 'var(--muted)',
      '--gray4': 'var(--border)',
      '--gray5': 'var(--input)',
      '--gray12': 'var(--foreground)',
      '--border-radius': 'var(--radius)',
      '--toast-icon-margin-start': '0px',
      '--toast-icon-margin-end': '0px',
      '--toast-svg-margin-start': '0px',
      '--toast-svg-margin-end': '0px',
      ...props.style,
    }"
    :gap="props.gap ?? 16"
    :offset="props.offset ?? 24"
    :mobile-offset="props.mobileOffset ?? 16"
    :container-aria-label="props.containerAriaLabel ?? '界面提示'"
    :toast-options="{ closeButtonAriaLabel: '关闭提示', ...props.toastOptions }"
  >
    <template #success-icon>
      <CircleCheckIcon class="size-4" aria-hidden="true" />
    </template>
    <template #info-icon>
      <InfoIcon class="size-4" aria-hidden="true" />
    </template>
    <template #warning-icon>
      <TriangleAlertIcon class="size-4" aria-hidden="true" />
    </template>
    <template #error-icon>
      <OctagonXIcon class="size-4" aria-hidden="true" />
    </template>
    <template #loading-icon>
      <div>
        <Loader2Icon class="size-4 animate-spin motion-reduce:animate-none" aria-hidden="true" />
      </div>
    </template>
    <template #close-icon>
      <XIcon class="size-4" aria-hidden="true" />
    </template>
  </Sonner>
</template>

<style>
/* Adapt vue-sonner's generated markup here, keeping its keyboard and toast lifecycle.
 * The explicit attribute limits these rules to this shadcn adapter. */
[data-project-sonner][data-sonner-toaster] {
  font-family: inherit;
  transition-duration: 150ms;
}

[data-project-sonner] [data-sonner-toast],
[data-project-sonner] [data-sonner-toast] > *,
[data-project-sonner] [data-sonner-toast] [data-button],
[data-project-sonner] [data-sonner-toast] [data-close-button] {
  transition-duration: 150ms;
}

[data-project-sonner] [data-sonner-toast][data-styled='true'] {
  gap: 0.5rem;
  padding: 1rem;
  font-size: 0.875rem;
  line-height: 1.5rem;
  box-shadow: var(--elevation-overlay);
}

[data-project-sonner] [data-sonner-toast][data-styled='true']:has([data-close-button]) {
  padding-right: 3rem;
}

[data-project-sonner] [data-sonner-toast][data-styled='true'] [data-content] {
  min-width: 0;
  gap: 0.5rem;
}

[data-project-sonner] [data-sonner-toast][data-styled='true'] [data-title] {
  line-height: 1.5rem;
}

[data-project-sonner] [data-sonner-toast][data-styled='true'] [data-description] {
  color: var(--muted-foreground);
  font-size: 0.75rem;
  line-height: 1.5rem;
}

[data-project-sonner] [data-sonner-toast][data-styled='true'] [data-button] {
  height: 2rem;
  border-radius: var(--radius-control);
  padding-inline: 0.5rem;
  font-size: 0.75rem;
  line-height: 1.5rem;
}

[data-project-sonner] [data-sonner-toast][data-styled='true'] [data-cancel] {
  color: var(--foreground);
  background: var(--muted);
}

[data-project-sonner] [data-sonner-toast][data-styled='true'] [data-close-button] {
  inset: 0.5rem 0.5rem auto auto;
  width: 2rem;
  height: 2rem;
  border-color: var(--border);
  border-radius: var(--radius-control);
  color: var(--foreground);
  background: var(--popover);
  transform: none;
}

[data-project-sonner] [data-sonner-toast]:focus-visible,
[data-project-sonner] [data-sonner-toast][data-styled='true'] [data-button]:focus-visible,
[data-project-sonner] [data-sonner-toast][data-styled='true'] [data-close-button]:focus-visible {
  outline: 2px solid var(--ring);
  outline-offset: 2px;
  box-shadow: var(--elevation-overlay);
}

@media (prefers-reduced-motion: reduce) {
  [data-project-sonner][data-sonner-toaster],
  [data-project-sonner] [data-sonner-toast],
  [data-project-sonner] [data-sonner-toast] > *,
  [data-project-sonner] [data-sonner-toast] [data-button],
  [data-project-sonner] [data-sonner-toast] [data-close-button] {
    animation: none;
    transition: none;
  }
}
</style>
