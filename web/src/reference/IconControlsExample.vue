<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import {
  CircleCheck,
  CircleHelp,
  CircleX,
  LoaderCircle,
  MoreHorizontal,
  Pause,
  Pencil,
  Pin,
  Play,
  Plus,
  RotateCcw,
  Save,
  Search,
  Settings,
  Trash2,
  X,
} from '@lucide/vue'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Empty, EmptyDescription, EmptyTitle } from '@/components/ui/empty'
import { Field, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { ScrollArea } from '@/components/ui/scroll-area'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Separator } from '@/components/ui/separator'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Toggle } from '@/components/ui/toggle'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { iconCatalogue, iconGroups } from './icon-catalogue'

const prefix = useId()
const query = ref('')
const group = ref('all')
const iconSize = ref('16')
const selectedId = ref(
  iconCatalogue.find((icon) => icon.name === 'Search')?.id ?? iconCatalogue[0].id,
)
const selected = computed(
  () => iconCatalogue.find((icon) => icon.id === selectedId.value) ?? iconCatalogue[0],
)
const filtered = computed(() => {
  const term = query.value.trim().toLocaleLowerCase()
  return iconCatalogue.filter(
    (icon) =>
      (group.value === 'all' || icon.group === group.value) &&
      (!term || `${icon.name} ${icon.label} ${icon.usage}`.toLocaleLowerCase().includes(term)),
  )
})
const iconClass = computed(() => (iconSize.value === '24' ? 'size-6' : 'size-4'))
const message = ref('图标仅用于控件示例，正式界面的替换尚未执行。')
const exampleQuery = ref('商会')
const busy = ref(false)
const paused = ref(false)
const pinned = ref(false)

function clearFilters() {
  query.value = ''
  group.value = 'all'
}
function choose(id: string) {
  selectedId.value = id
  message.value = `已选择 ${selected.value.name}：${selected.value.usage}`
}
function act(label: string) {
  message.value = `已触发“${label}”图标示例；未执行真实业务。`
}
function togglePause() {
  paused.value = !paused.value
  act(paused.value ? '暂停' : '继续')
}
</script>

<template>
  <section class="@container/icons min-w-0 space-y-6" aria-label="控件图标规范与示例">
    <div class="flex flex-wrap items-center gap-2">
      <Badge variant="outline">Lucide · {{ iconCatalogue.length }} 个常用图标</Badge>
      <Badge variant="outline">16px / 24px</Badge>
      <Badge variant="outline">描边 2 · currentColor</Badge>
    </div>

    <Tabs default-value="catalogue" class="gap-4">
      <TabsList class="h-auto flex-wrap justify-start">
        <TabsTrigger value="catalogue">图标目录</TabsTrigger>
        <TabsTrigger value="composition">控件组合效果</TabsTrigger>
      </TabsList>

      <TabsContent value="catalogue" class="space-y-4">
        <Card>
          <CardHeader>
            <CardTitle>项目常用控件图标</CardTitle>
            <CardDescription>按中文名称、图标名或用途查找；点击图标查看建议语义。</CardDescription>
          </CardHeader>
          <CardContent class="space-y-4">
            <div class="flex flex-wrap items-end gap-4">
              <Field class="min-w-48 flex-1">
                <FieldLabel :for="`${prefix}-search`">查找图标</FieldLabel>
                <Input
                  :id="`${prefix}-search`"
                  v-model="query"
                  placeholder="例如：保存、暂停、Search"
                />
              </Field>
              <Field class="w-36">
                <FieldLabel :for="`${prefix}-group`">分组</FieldLabel>
                <Select v-model="group">
                  <SelectTrigger :id="`${prefix}-group`" class="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">全部分组</SelectItem>
                    <SelectItem v-for="item in iconGroups" :key="item" :value="item">
                      {{ item }}
                    </SelectItem>
                  </SelectContent>
                </Select>
              </Field>
              <Field class="w-32">
                <FieldLabel :for="`${prefix}-size`">实际尺寸</FieldLabel>
                <Select v-model="iconSize">
                  <SelectTrigger :id="`${prefix}-size`" class="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="16">16px</SelectItem>
                    <SelectItem value="24">24px</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
              <Button type="button" variant="outline" @click="clearFilters">清空筛选</Button>
            </div>

            <p class="text-xs text-muted-foreground">
              显示 {{ filtered.length }} / {{ iconCatalogue.length }} 个 · 已选 {{ selected.name }}
            </p>
            <ScrollArea
              v-if="filtered.length"
              class="h-96 rounded-lg border p-4"
              aria-label="可滚动的图标目录"
            >
              <div
                class="grid grid-cols-2 gap-4 @min-[640px]/icons:grid-cols-3 @min-[960px]/icons:grid-cols-4"
              >
                <Button
                  v-for="item in filtered"
                  :key="item.id"
                  type="button"
                  variant="outline"
                  class="h-32 min-w-0 flex-col gap-2 px-2 py-4"
                  :class="
                    selectedId === item.id
                      ? 'border-primary bg-accent text-accent-foreground'
                      : 'bg-card'
                  "
                  :aria-label="`选择${item.label}图标 ${item.name}`"
                  :aria-pressed="selectedId === item.id"
                  @click="choose(item.id)"
                >
                  <component
                    :is="item.component"
                    :class="iconClass"
                    :stroke-width="2"
                    aria-hidden="true"
                  />
                  <span class="text-sm leading-6">{{ item.label }}</span>
                  <span class="w-full truncate font-mono text-xs leading-6">{{ item.name }}</span>
                </Button>
              </div>
            </ScrollArea>
            <Empty v-else class="border">
              <EmptyTitle>没有匹配图标</EmptyTitle>
              <EmptyDescription>尝试中文用途或 Lucide 名称，也可以清空筛选。</EmptyDescription>
              <Button variant="outline" @click="clearFilters">查看全部图标</Button>
            </Empty>
            <div class="flex items-start gap-4 rounded-lg bg-muted p-4">
              <component
                :is="selected.component"
                class="mt-0 size-6 shrink-0"
                :stroke-width="2"
                aria-hidden="true"
              />
              <div class="min-w-0 space-y-2">
                <p class="font-medium">
                  {{ selected.label }} ·
                  <span class="font-mono text-xs">{{ selected.name }}</span>
                </p>
                <p class="text-sm text-muted-foreground">{{ selected.usage }}</p>
              </div>
            </div>
          </CardContent>
        </Card>
      </TabsContent>

      <TabsContent value="composition" class="space-y-4">
        <Card>
          <CardHeader>
            <CardTitle>图标与文案 / 纯图标按钮</CardTitle>
            <CardDescription>
              动作图标用 16px；普通图标按钮 40px，紧凑按钮 32px。只显示图标时同时提供名称和
              Tooltip。
            </CardDescription>
          </CardHeader>
          <CardContent class="space-y-6">
            <div class="flex flex-wrap gap-2">
              <Button @click="act('新增')">
                <Plus class="size-4" aria-hidden="true" />
                新增
              </Button>
              <Button variant="outline" @click="act('保存')">
                <Save class="size-4" aria-hidden="true" />
                保存
              </Button>
              <Button variant="outline" @click="act('检索')">
                <Search class="size-4" aria-hidden="true" />
                检索
              </Button>
              <Button variant="destructive" @click="act('删除样式')">
                <Trash2 class="size-4" aria-hidden="true" />
                删除样式
              </Button>
            </div>
            <Separator />
            <div class="flex flex-wrap items-center gap-4">
              <Tooltip>
                <TooltipTrigger as-child>
                  <Button
                    variant="outline"
                    size="icon"
                    aria-label="设置示例，40px"
                    @click="act('设置')"
                  >
                    <Settings class="size-4" aria-hidden="true" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>设置 · 40px</TooltipContent>
              </Tooltip>
              <Tooltip>
                <TooltipTrigger as-child>
                  <Button
                    variant="outline"
                    size="icon-sm"
                    aria-label="关闭示例，32px"
                    @click="act('关闭')"
                  >
                    <X class="size-4" aria-hidden="true" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>关闭 · 32px</TooltipContent>
              </Tooltip>
              <Button variant="outline" size="icon" aria-label="禁用的检索示例" disabled>
                <Search class="size-4" aria-hidden="true" />
              </Button>
              <Toggle v-model="pinned" variant="outline" aria-label="固定示例">
                <Pin class="size-4" aria-hidden="true" />
                固定
              </Toggle>
              <DropdownMenu>
                <DropdownMenuTrigger as-child>
                  <Button variant="outline">
                    <MoreHorizontal class="size-4" aria-hidden="true" />
                    更多操作
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent>
                  <DropdownMenuItem @select="act('编辑')">
                    <Pencil class="size-4" aria-hidden="true" />
                    编辑
                  </DropdownMenuItem>
                  <DropdownMenuItem @select="act('重置')">
                    <RotateCcw class="size-4" aria-hidden="true" />
                    重置
                  </DropdownMenuItem>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem variant="destructive" @select="act('删除样式')">
                    <Trash2 class="size-4" aria-hidden="true" />
                    删除样式
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>输入与图标按钮组合</CardTitle>
            <CardDescription>
              直接组合现有 Input 和 Button，保持同高、8px 间距和可见标签。
            </CardDescription>
          </CardHeader>
          <CardContent>
            <form class="flex flex-wrap items-end gap-2" @submit.prevent="act('检索组合')">
              <Field class="min-w-48 flex-1">
                <FieldLabel :for="`${prefix}-example-query`">检索内容</FieldLabel>
                <Input :id="`${prefix}-example-query`" v-model="exampleQuery" />
              </Field>
              <Button type="submit">
                <Search class="size-4" aria-hidden="true" />
                检索
              </Button>
            </form>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>状态与任务动作的图标</CardTitle>
            <CardDescription>
              状态同时显示图标与文字。关闭、取消和明确失败分别表达，不只靠一个 X 或颜色。
            </CardDescription>
          </CardHeader>
          <CardContent class="space-y-6">
            <div class="flex flex-wrap gap-2">
              <Badge variant="outline" class="border-success bg-success-soft text-success">
                <CircleCheck class="size-4" aria-hidden="true" />
                测试通过
              </Badge>
              <Badge variant="outline" class="border-warning bg-warning-soft text-warning">
                <CircleHelp class="size-4" aria-hidden="true" />
                尚未确认
              </Badge>
              <Badge
                variant="outline"
                class="border-destructive bg-destructive-soft text-destructive"
              >
                <CircleX class="size-4" aria-hidden="true" />
                明确失败
              </Badge>
            </div>
            <div class="flex flex-wrap items-center gap-2">
              <Button variant="outline" @click="togglePause">
                <Play v-if="paused" class="size-4" aria-hidden="true" />
                <Pause v-else class="size-4" aria-hidden="true" />
                {{ paused ? '继续' : '暂停' }}
              </Button>
              <Button variant="outline" @click="act('取消后续处理')">
                <X class="size-4" aria-hidden="true" />
                取消后续处理
              </Button>
              <Button :disabled="busy" :aria-busy="busy" @click="act('保存示例')">
                <LoaderCircle
                  v-if="busy"
                  class="size-4 animate-spin motion-reduce:animate-none"
                  aria-hidden="true"
                />
                <Save v-else class="size-4" aria-hidden="true" />
                {{ busy ? '正在保存…' : '保存示例' }}
              </Button>
              <Button variant="ghost" :aria-pressed="busy" @click="busy = !busy">
                {{ busy ? '结束忙碌演示' : '查看忙碌图标' }}
              </Button>
            </div>
          </CardContent>
        </Card>
      </TabsContent>
    </Tabs>
    <p role="status" aria-live="polite" class="text-xs text-muted-foreground">{{ message }}</p>
  </section>
</template>
