<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  FileText,
  LayoutGrid,
  Layers,
  MessageSquare,
  RotateCcw,
  Shapes,
  Table,
  TextCursorInput,
} from '@lucide/vue'
import { toast } from 'vue-sonner'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Separator } from '@/components/ui/separator'
import { SidebarInset, SidebarProvider, SidebarTrigger } from '@/components/ui/sidebar'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { Toaster } from '@/components/ui/sonner'
import ReplacementPreview from './ReplacementPreview.vue'
import ReferenceSidebar from './ReferenceSidebar.vue'
import type { ReferencePageId } from './navigation'

// Composition source: https://shadcn-vue.com/blocks/sidebar#sidebar-07
// Reuses SidebarProvider → Sidebar + SidebarInset, including the official mobile Sheet.
// Adapted: project navigation, 224/64px navigation widths and the 8px spacing grid.
const pages = [
  {
    id: 'replacement',
    label: '替换效果',
    description: '先查看统一控件的替换外观，再决定正式页面的替换范围。',
    icon: Layers,
    component: ReplacementPreview,
  },
  {
    id: 'components',
    label: '组件规范',
    description: '对照按钮、语义配色、字体和 8px 间距的统一规格。',
    icon: LayoutGrid,
    component: defineAsyncComponent(() => import('./ComponentExample.vue')),
  },
  {
    id: 'icons',
    label: '控件图标',
    description: '常用图标目录、16/24px 尺寸、动作语义与 shadcn 控件组合。',
    icon: Shapes,
    component: defineAsyncComponent(() => import('./IconControlsExample.vue')),
  },
  {
    id: 'forms',
    label: '输入与选择',
    description: '文本、候选、复选、开关、单选和数值控件的可交互状态。',
    icon: TextCursorInput,
    component: defineAsyncComponent(() => import('./FormControlsExample.vue')),
  },
  {
    id: 'feedback',
    label: '反馈与浮层',
    description: '状态、进度、提示、菜单、编辑与危险确认的标准控件。',
    icon: MessageSquare,
    component: defineAsyncComponent(() => import('./FeedbackControlsExample.vue')),
  },
  {
    id: 'data',
    label: '表格与容器',
    description: '表格、分页、列选择、普通页签、空态、滚动和分栏的独立练习。',
    icon: Table,
    component: defineAsyncComponent(() => import('./DataControlsExample.vue')),
  },
  {
    id: 'plan',
    label: '替换方案',
    description: '逐项映射、建议顺序和保留边界；所有正式页面替换均未执行。',
    icon: FileText,
    component: defineAsyncComponent(() => import('./ReplacementPlanView.vue')),
  },
] as const

const initialPage =
  pages.find((page) => page.id === window.location.hash.slice(1))?.id ?? 'replacement'
const activePage = ref<ReferencePageId>(initialPage)
const revisions = ref<Record<ReferencePageId, number>>({
  replacement: 0,
  components: 0,
  icons: 0,
  forms: 0,
  feedback: 0,
  data: 0,
  plan: 0,
})
const feedback = ref('')
const currentPage = computed(() => pages.find((page) => page.id === activePage.value) ?? pages[0])
const currentKey = computed(() => `${activePage.value}-${revisions.value[activePage.value]}`)

function syncPageFromHash() {
  const page = pages.find(item => item.id === window.location.hash.slice(1))
  if (!page || page.id === activePage.value) return
  activePage.value = page.id
  feedback.value = ''
  toast.dismiss()
  void nextTick(() => window.scrollTo({ top: 0, behavior: 'auto' }))
}

onMounted(() => window.addEventListener('hashchange', syncPageFromHash))
onBeforeUnmount(() => window.removeEventListener('hashchange', syncPageFromHash))

function navigate(page: ReferencePageId) {
  activePage.value = page
  feedback.value = ''
  toast.dismiss()
  window.history.replaceState(null, '', `#${page}`)
  void nextTick(() => window.scrollTo({ top: 0, behavior: 'auto' }))
}

function resetCurrentPage() {
  toast.dismiss()
  revisions.value[activePage.value] += 1
  feedback.value = `已重置“${currentPage.value.label}”的示例数据。`
  void nextTick(() => window.scrollTo({ top: 0, behavior: 'auto' }))
}
</script>

<template>
  <TooltipProvider>
    <SidebarProvider
      :default-open="true"
      class="min-h-svh"
      :style="{ '--sidebar-width': '14rem', '--sidebar-width-icon': '4rem' }"
    >
      <ReferenceSidebar :items="pages" :active="activePage" @navigate="navigate" />

      <SidebarInset class="min-w-0 bg-background">
        <header
          class="sticky top-0 z-40 flex min-h-16 shrink-0 flex-wrap items-center justify-between gap-4 border-b border-border bg-card px-4 py-2 lg:px-6"
        >
          <div class="flex min-w-0 items-center gap-4">
            <Tooltip>
              <TooltipTrigger as-child>
                <SidebarTrigger class="size-10" aria-label="展开或收起导航" />
              </TooltipTrigger>
              <TooltipContent>展开或收起导航</TooltipContent>
            </Tooltip>
            <Separator orientation="vertical" class="h-6" />
            <p class="text-sm leading-6 text-muted-foreground">shadcn 组件参考</p>
          </div>
          <Badge
            variant="outline"
            class="h-6 gap-2 border-warning bg-warning-soft px-2 py-0 text-xs leading-6 text-warning"
          >
            仅预览 · 正式替换未执行
          </Badge>
        </header>

        <main class="flex min-w-0 flex-1 flex-col gap-6 p-4 lg:p-6">
          <div class="flex flex-wrap items-start justify-between gap-4">
            <div class="min-w-0 space-y-2">
              <h1 class="text-2xl leading-8 font-semibold">{{ currentPage.label }}</h1>
              <p class="text-sm leading-6 text-muted-foreground">{{ currentPage.description }}</p>
            </div>
            <Button
              type="button"
              variant="outline"
              class="h-10 gap-2 px-4"
              @click="resetCurrentPage"
            >
              <RotateCcw class="size-4" aria-hidden="true" />
              重置当前页
            </Button>
          </div>

          <p v-if="feedback" role="status" class="text-sm leading-6 text-muted-foreground">
            {{ feedback }}
          </p>
          <component :is="currentPage.component" :key="currentKey" />
        </main>

        <footer class="border-t border-border px-4 py-4 lg:px-6">
          <p class="text-xs leading-6 text-muted-foreground">
            控件只操作本页合成状态。全目、导入等正式业务页面尚未进行组件替换。
          </p>
        </footer>
      </SidebarInset>
    </SidebarProvider>
    <Toaster theme="light" position="bottom-right" :gap="16" :offset="24" close-button />
  </TooltipProvider>
</template>
