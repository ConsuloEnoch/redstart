<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChevronDown, ChevronLeft, ChevronRight, Columns3, Files, FolderOpen, SearchX } from '@lucide/vue'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from '@/components/ui/empty'
import { Label } from '@/components/ui/label'
import {
  Pagination,
  PaginationContent,
  PaginationItem,
  PaginationNext,
  PaginationPrevious,
} from '@/components/ui/pagination'
import { ResizableHandle, ResizablePanel, ResizablePanelGroup } from '@/components/ui/resizable'
import { ScrollArea } from '@/components/ui/scroll-area'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Separator } from '@/components/ui/separator'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'

// Official compositions: /docs/components/data-table, /pagination, /resizable and /empty.
// This is a control specimen. Selection, pagination and tab state stay in local memory.
const records = [
  { id: 'sample-01', title: '江南地方文献辑录', author: '示例编者甲', year: '1912', pages: 128 },
  { id: 'sample-02', title: '近代交通与城市生活资料选编', author: '示例编者乙', year: '1924', pages: 96 },
  { id: 'sample-03', title: '地方报刊目录与题名索引', author: '示例编者丙', year: '1931', pages: 256 },
  { id: 'sample-04', title: '乡村调查记录', author: '示例编者丁', year: '1936', pages: 80 },
  { id: 'sample-05', title: '商贸档案摘录', author: '示例编者戊', year: '1942', pages: 144 },
  { id: 'sample-06', title: '学校沿革与教育统计资料', author: '示例编者己', year: '1947', pages: 112 },
] as const

const page = ref(1)
const pageSize = ref('3')
const currentId = ref<string>(records[0].id)
const selectedIds = ref<string[]>([])
const columns = ref({ author: true, year: true, pages: true })
const visibleRecords = computed(() => {
  const start = (page.value - 1) * Number(pageSize.value)
  return records.slice(start, start + Number(pageSize.value))
})
const totalPages = computed(() => Math.ceil(records.length / Number(pageSize.value)))
const currentRecord = computed(() => records.find(record => record.id === currentId.value))
const pageSelection = computed<boolean | 'indeterminate'>(() => {
  const selected = visibleRecords.value.filter(record => selectedIds.value.includes(record.id)).length
  if (selected === visibleRecords.value.length) return true
  return selected > 0 ? 'indeterminate' : false
})

function setSelected(id: string, selected: boolean | 'indeterminate') {
  selectedIds.value = selected === true
    ? [...new Set([...selectedIds.value, id])]
    : selectedIds.value.filter(value => value !== id)
}

function selectCurrentPage(selected: boolean | 'indeterminate') {
  const pageIds = new Set<string>(visibleRecords.value.map(record => record.id))
  selectedIds.value = selected === true
    ? [...new Set([...selectedIds.value, ...pageIds])]
    : selectedIds.value.filter(id => !pageIds.has(id))
}

function handleRowKey(event: KeyboardEvent, id: string) {
  if (event.target !== event.currentTarget) return
  if (event.key === 'Enter') {
    event.preventDefault()
    currentId.value = id
  }
  if (event.key === ' ') {
    event.preventDefault()
    setSelected(id, !selectedIds.value.includes(id))
  }
}

watch(pageSize, () => { page.value = 1 })

const emptyState = ref('empty')
const emptyHasRecords = ref(false)
const emptyFeedback = ref('')
const emptyCopy = computed(() => {
  if (emptyState.value === 'filtered') {
    return {
      title: '没有符合条件的记录',
      description: '当前条件未找到结果，清除条件后可重新查看示例记录。',
      action: '清除示例筛选',
      icon: SearchX,
    }
  }
  return {
    title: '还没有记录',
    description: '此区域没有内容，加入一条合成记录后即可查看正常状态。',
    action: '加入一条示例记录',
    icon: FolderOpen,
  }
})

function resetEmptyState() {
  emptyHasRecords.value = false
  emptyFeedback.value = ''
}

function completeEmptyAction() {
  emptyHasRecords.value = true
  emptyFeedback.value = emptyState.value === 'filtered'
    ? '已清除示例筛选，恢复显示 1 条合成记录。'
    : '已在当前示例中加入 1 条合成记录。'
}

watch(emptyState, resetEmptyState)

const controlNotes = [
  '内容在此区域独立滚动。',
  '拖动中间的分隔柄可调整两个区域的宽度。',
  '分隔柄获得焦点后，可用方向键调整。',
  '滚动不会改变表格当前行或勾选集合。',
  '页签只切换这一组普通内容。',
  '组件说明使用界面字体和统一行高。',
  '分区通过 Separator 分隔，不再添加一层卡片。',
  '空态动作应恢复可见内容或提供实际下一步。',
]
</script>

<template>
  <div class="min-w-0 space-y-6">
    <Card class="min-w-0 gap-0 py-0 shadow-none">
      <CardHeader class="gap-2 p-6">
        <CardTitle class="text-base leading-6">表格、勾选与分页</CardTitle>
        <CardDescription class="text-sm leading-6">
          Table、Checkbox、Pagination、Select 与 DropdownMenu 组合。单击行定位，复选框控制批量目标；翻页保留勾选。
        </CardDescription>
      </CardHeader>
      <CardContent class="min-w-0 space-y-4 px-6 pb-6">
        <div class="flex flex-wrap items-center justify-between gap-4">
          <p role="status" class="text-sm leading-6 tabular-nums">
            6 条合成记录 · 已勾选 {{ selectedIds.length }} 条
          </p>
          <div class="flex flex-wrap items-center gap-2">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              :disabled="selectedIds.length === 0"
              @click="selectedIds = []"
            >
              清除勾选
            </Button>
            <DropdownMenu>
              <DropdownMenuTrigger as-child>
                <Button type="button" variant="outline" size="sm" class="gap-2">
                  <Columns3 class="size-4" aria-hidden="true" />
                  显示列
                  <ChevronDown class="size-4" aria-hidden="true" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" class="w-48">
                <DropdownMenuLabel>选择可见字段</DropdownMenuLabel>
                <DropdownMenuSeparator />
                <DropdownMenuCheckboxItem :model-value="true" disabled>题名（保留）</DropdownMenuCheckboxItem>
                <DropdownMenuCheckboxItem v-model="columns.author">编者</DropdownMenuCheckboxItem>
                <DropdownMenuCheckboxItem v-model="columns.year">出版年</DropdownMenuCheckboxItem>
                <DropdownMenuCheckboxItem v-model="columns.pages">页数</DropdownMenuCheckboxItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </div>

        <div class="min-w-0 rounded-lg border border-border">
          <Table class="min-w-[640px]">
            <TableHeader>
              <TableRow>
                <TableHead class="w-16">
                  <Checkbox
                    :model-value="pageSelection"
                    aria-label="勾选当前页的全部记录"
                    @update:model-value="selectCurrentPage"
                  />
                </TableHead>
                <TableHead>题名</TableHead>
                <TableHead v-if="columns.author" class="w-40">编者</TableHead>
                <TableHead v-if="columns.year" class="w-24 text-right">出版年</TableHead>
                <TableHead v-if="columns.pages" class="w-24 text-right">页数</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              <TableRow
                v-for="record in visibleRecords"
                :key="record.id"
                tabindex="0"
                :data-current="currentId === record.id"
                :aria-label="`${record.title}${currentId === record.id ? '，当前行' : ''}`"
                class="cursor-pointer focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
                :class="currentId === record.id ? 'bg-accent hover:bg-accent' : ''"
                @click="currentId = record.id"
                @keydown="handleRowKey($event, record.id)"
              >
                <TableCell @click.stop>
                  <Checkbox
                    :model-value="selectedIds.includes(record.id)"
                    :aria-label="`勾选${record.title}`"
                    @update:model-value="setSelected(record.id, $event)"
                  />
                </TableCell>
                <TableCell>
                  <div class="flex min-w-0 flex-wrap items-center gap-2">
                    <span class="min-w-0 break-words font-medium">{{ record.title }}</span>
                    <Badge v-if="currentId === record.id" variant="outline" class="border-primary text-primary">
                      当前行
                    </Badge>
                  </div>
                </TableCell>
                <TableCell v-if="columns.author">{{ record.author }}</TableCell>
                <TableCell v-if="columns.year" class="text-right tabular-nums">{{ record.year }}</TableCell>
                <TableCell v-if="columns.pages" class="text-right tabular-nums">{{ record.pages }}</TableCell>
              </TableRow>
            </TableBody>
          </Table>
        </div>

        <div class="flex flex-wrap items-center justify-between gap-4">
          <div class="flex items-center gap-2">
            <Label for="control-page-size" class="text-xs leading-6 font-normal text-muted-foreground">每页</Label>
            <Select v-model="pageSize">
              <SelectTrigger id="control-page-size" size="sm" class="w-24" aria-label="每页示例记录数">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="3">3 条</SelectItem>
                <SelectItem value="6">6 条</SelectItem>
              </SelectContent>
            </Select>
            <span class="text-xs leading-6 text-muted-foreground tabular-nums">第 {{ page }} / {{ totalPages }} 页</span>
          </div>
          <Pagination
            v-model:page="page"
            :items-per-page="Number(pageSize)"
            :total="records.length"
            class="mx-0 w-auto"
            aria-label="表格示例分页"
          >
            <PaginationContent class="gap-2">
              <PaginationPrevious size="sm" aria-label="上一页">
                <ChevronLeft class="size-4" aria-hidden="true" />
                上一页
              </PaginationPrevious>
              <PaginationItem
                v-for="pageNumber in totalPages"
                :key="pageNumber"
                :value="pageNumber"
                :is-active="page === pageNumber"
                class="size-8"
                :aria-label="`第 ${pageNumber} 页`"
              >
                {{ pageNumber }}
              </PaginationItem>
              <PaginationNext size="sm" aria-label="下一页">
                下一页
                <ChevronRight class="size-4" aria-hidden="true" />
              </PaginationNext>
            </PaginationContent>
          </Pagination>
        </div>

        <Separator />
        <div class="space-y-2">
          <p class="text-sm leading-6">当前行：{{ currentRecord?.title }}</p>
          <p class="text-xs leading-6 text-muted-foreground">
            点击复选框不会改变当前行；表头只勾选当前页。行获得焦点后，Enter 定位，Space 切换勾选。本例用 3 / 6 条演示分页，正式业务仍采用既有分页设置。
          </p>
        </div>
      </CardContent>
    </Card>

    <Card class="min-w-0 gap-0 py-0 shadow-none">
      <CardHeader class="gap-2 p-6">
        <CardTitle class="text-base leading-6">页签、滚动与分栏</CardTitle>
        <CardDescription class="text-sm leading-6">
          Tabs 用于普通内容切换，ScrollArea 管理局部滚动，Resizable 提供鼠标与键盘分栏调整。
        </CardDescription>
      </CardHeader>
      <CardContent class="min-w-0 space-y-4 px-6 pb-6">
        <Tabs default-value="overview" class="gap-4">
          <TabsList aria-label="普通内容页签">
            <TabsTrigger value="overview">组件用途</TabsTrigger>
            <TabsTrigger value="history">格式要点</TabsTrigger>
          </TabsList>
          <TabsContent value="overview" class="space-y-2">
            <p class="text-sm leading-6">在同一区域切换互斥的普通内容，当前页签与表格选择互相独立。</p>
            <p class="text-xs leading-6 text-muted-foreground">此例演示页签控件；真实阅览工作区的固定、副本、拖放与递归分栏由现有业务状态管理。</p>
          </TabsContent>
          <TabsContent value="history" class="space-y-2">
            <p class="text-sm leading-6">控件与文字间隔 8px，内容分区间隔 16px，卡片内边距 24px。</p>
            <p class="text-xs leading-6 text-muted-foreground">使用左右方向键切换页签。页签切换不会重置下方的分栏宽度。</p>
          </TabsContent>
        </Tabs>

        <Separator />

        <ResizablePanelGroup direction="horizontal" class="h-64 min-w-0 rounded-lg border border-border">
          <ResizablePanel :default-size="56" :min-size="30">
            <ScrollArea class="h-64" role="region" aria-label="可滚动的控件说明">
              <div class="space-y-4 p-4">
                <p class="text-sm leading-6 font-medium">局部滚动区域</p>
                <div v-for="(note, index) in controlNotes" :key="note" class="space-y-2">
                  <p class="text-xs leading-6 text-muted-foreground tabular-nums">说明 {{ index + 1 }}</p>
                  <p class="text-sm leading-6">{{ note }}</p>
                  <Separator v-if="index < controlNotes.length - 1" />
                </div>
              </div>
            </ScrollArea>
          </ResizablePanel>
          <ResizableHandle with-handle aria-label="调整左右区域宽度" />
          <ResizablePanel :default-size="44" :min-size="25">
            <ScrollArea class="h-64" role="region" aria-label="分栏操作说明">
              <div class="space-y-4 p-4">
                <div class="flex items-center gap-2">
                  <Files class="size-4 text-muted-foreground" aria-hidden="true" />
                  <p class="text-sm leading-6 font-medium">独立内容区域</p>
                </div>
                <p class="text-sm leading-6">拖动中间的分隔柄，观察左右宽度变化；本区与左区各自滚动。</p>
                <Separator />
                <p class="text-xs leading-6 text-muted-foreground">分隔柄支持 Tab 聚焦与左右方向键。区域宽度变化不清除表格勾选，也不触发数据操作。</p>
              </div>
            </ScrollArea>
          </ResizablePanel>
        </ResizablePanelGroup>
      </CardContent>
    </Card>

    <Card class="min-w-0 gap-0 py-0 shadow-none">
      <CardHeader class="gap-2 p-6">
        <CardTitle class="text-base leading-6">空数据与无结果</CardTitle>
        <CardDescription class="text-sm leading-6">Empty 陈述当前原因，并提供一个可执行的下一步。</CardDescription>
      </CardHeader>
      <CardContent class="space-y-4 px-6 pb-6">
        <div class="flex flex-wrap items-center gap-2">
          <Label for="control-empty-state">空态类型</Label>
          <Select v-model="emptyState">
            <SelectTrigger id="control-empty-state" class="w-48">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="empty">没有记录</SelectItem>
              <SelectItem value="filtered">筛选无结果</SelectItem>
            </SelectContent>
          </Select>
        </div>

        <div class="rounded-lg border border-dashed border-border">
          <Empty v-if="!emptyHasRecords" class="gap-4 p-6 md:p-6">
            <EmptyHeader class="gap-2">
              <EmptyMedia variant="icon" class="mb-0">
                <component :is="emptyCopy.icon" class="size-6" aria-hidden="true" />
              </EmptyMedia>
              <EmptyTitle class="text-base leading-6">{{ emptyCopy.title }}</EmptyTitle>
              <EmptyDescription class="text-sm leading-6">{{ emptyCopy.description }}</EmptyDescription>
            </EmptyHeader>
            <EmptyContent>
              <Button type="button" @click="completeEmptyAction">{{ emptyCopy.action }}</Button>
            </EmptyContent>
          </Empty>
          <div v-else class="space-y-4 p-6">
            <div class="flex flex-wrap items-center justify-between gap-4">
              <div class="space-y-2">
                <p class="text-sm leading-6 font-medium">示例记录 · 地方资料摘录</p>
                <p class="text-xs leading-6 text-muted-foreground">合成内容，仅用于观察空态动作后的控件效果。</p>
              </div>
              <Badge variant="secondary">1 条记录</Badge>
            </div>
            <Separator />
            <Button type="button" variant="outline" @click="resetEmptyState">再次查看空态</Button>
          </div>
        </div>
        <p v-if="emptyFeedback" role="status" class="text-sm leading-6 text-muted-foreground">{{ emptyFeedback }}</p>
      </CardContent>
    </Card>
  </div>
</template>
