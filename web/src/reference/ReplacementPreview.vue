<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import { CircleCheck, CircleHelp, CircleX, MoreHorizontal, Search, Settings2 } from '@lucide/vue'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Field, FieldDescription, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Progress } from '@/components/ui/progress'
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
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'

const fieldId = useId()
const active = ref('buttons')
const message = ref('点击控件即可查看交互；操作仅作用于本页示例。')
const query = ref('商会')
const mode = ref('title')
const formState = ref('default')
const dialogOpen = ref(false)
const savedName = ref('文献整理偏好')
const draftName = ref(savedName.value)
const checked = ref<number[]>([2])
const current = ref(1)
const rows = [
  { id: 1, name: '合成资料甲', detail: '当前行与批量勾选相互独立', state: '已完成' },
  { id: 2, name: '合成资料乙', detail: '可勾选、翻页与查看操作菜单', state: '部分完成' },
]
const allChecked = computed<boolean | 'indeterminate'>(() =>
  checked.value.length === rows.length ? true : checked.value.length ? 'indeterminate' : false,
)

function act(label: string) {
  message.value = `已触发“${label}”示例。正式页面和资料未改变。`
}
function clearQuery() {
  query.value = ''
  act('清空条件')
}
function inspectRow(id: number) {
  current.value = id
  act('查看合成条目')
}
function toggle(id: number, value: boolean | 'indeterminate') {
  checked.value =
    value === true
      ? [...new Set([...checked.value, id])]
      : checked.value.filter((item) => item !== id)
}
function save() {
  if (!draftName.value.trim()) return
  savedName.value = draftName.value.trim()
  dialogOpen.value = false
  act('保存本页示例草稿')
}
</script>

<template>
  <section class="@container/replacement min-w-0 space-y-6" aria-label="组件替换后的效果预览">
    <div class="flex flex-wrap items-center gap-2">
      <Badge variant="outline" class="border-info bg-info-soft text-info">
        真实 shadcn-vue 组件
      </Badge>
      <Badge variant="outline">8px 间距</Badge>
      <Badge variant="outline">普通 40px / 紧凑 32px</Badge>
      <Badge variant="outline" class="border-warning bg-warning-soft text-warning">
        正式替换未执行
      </Badge>
    </div>

    <Tabs v-model="active" class="gap-4">
      <TabsList class="h-auto w-full flex-wrap justify-start">
        <TabsTrigger value="buttons">按钮与操作组</TabsTrigger>
        <TabsTrigger value="fields">输入与选择</TabsTrigger>
        <TabsTrigger value="table">表格控件</TabsTrigger>
        <TabsTrigger value="dialog">编辑弹窗</TabsTrigger>
        <TabsTrigger value="feedback">状态与进度</TabsTrigger>
      </TabsList>

      <TabsContent value="buttons" class="space-y-4">
        <Card>
          <CardHeader>
            <CardTitle>统一操作按钮</CardTitle>
            <CardDescription>
              拟将现有 primary、outline、ghost 与图标按钮归到同一 Button variant。
            </CardDescription>
          </CardHeader>
          <CardContent class="space-y-6">
            <div class="grid gap-6 @min-[880px]/replacement:grid-cols-2">
              <div class="space-y-4">
                <p class="text-sm font-medium">普通操作 · 40px</p>
                <div class="flex flex-wrap items-center gap-2">
                  <Button @click="act('保存')">保存更改</Button>
                  <Button variant="outline" @click="act('取消')">取消</Button>
                  <Button variant="secondary" @click="act('查看详情')">查看详情</Button>
                  <Button variant="ghost" @click="act('更多选项')">更多选项</Button>
                </div>
              </div>
              <div class="space-y-4">
                <p class="text-sm font-medium">紧凑操作 · 32px</p>
                <div class="flex flex-wrap items-center gap-2">
                  <Button size="sm" @click="act('紧凑保存')">保存</Button>
                  <Button size="sm" variant="outline" @click="act('紧凑取消')">取消</Button>
                  <Button size="sm" variant="ghost" @click="act('紧凑详情')">详情</Button>
                </div>
              </div>
            </div>
            <Separator />
            <div class="flex flex-wrap items-center gap-4">
              <div class="flex items-center gap-2">
                <Tooltip>
                  <TooltipTrigger as-child>
                    <Button
                      variant="outline"
                      size="icon"
                      aria-label="控件设置示例"
                      @click="act('设置')"
                    >
                      <Settings2 class="size-4" />
                    </Button>
                  </TooltipTrigger>
                  <TooltipContent>控件设置</TooltipContent>
                </Tooltip>
                <DropdownMenu>
                  <DropdownMenuTrigger as-child>
                    <Button variant="outline" size="icon" aria-label="更多控件操作">
                      <MoreHorizontal class="size-4" />
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="start">
                    <DropdownMenuItem @select="act('菜单编辑')">编辑</DropdownMenuItem>
                    <DropdownMenuItem @select="act('复制示例名称')">复制名称</DropdownMenuItem>
                    <DropdownMenuSeparator />
                    <DropdownMenuItem disabled>当前不可用</DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              </div>
              <Button variant="destructive" @click="act('危险样式预览')">危险操作样式</Button>
              <Button disabled>禁用状态</Button>
            </div>
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>同一组检索控件的替换效果</CardTitle>
            <CardDescription>
              这里只预览 Select、Input 和 Button 的对齐，不规定全目页面布局。
            </CardDescription>
          </CardHeader>
          <CardContent>
            <form class="flex flex-wrap items-end gap-4" @submit.prevent="act('控件组合检索')">
              <Field class="w-40 shrink-0">
                <FieldLabel :for="`${fieldId}-scope`">字段</FieldLabel>
                <Select v-model="mode">
                  <SelectTrigger :id="`${fieldId}-scope`" class="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="title">题名</SelectItem>
                    <SelectItem value="text">全文</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
              <Field class="min-w-48 flex-1">
                <FieldLabel :for="`${fieldId}-query`">关键词</FieldLabel>
                <Input :id="`${fieldId}-query`" v-model="query" />
              </Field>
              <Button type="submit">
                <Search class="size-4" />
                检索
              </Button>
              <Button type="button" variant="outline" @click="clearQuery">清空</Button>
            </form>
          </CardContent>
        </Card>
      </TabsContent>

      <TabsContent value="fields">
        <Card>
          <CardHeader>
            <CardTitle>字段的默认、错误、只读与禁用</CardTitle>
            <CardDescription>
              拟采用 Field + Input / Select，保留原有字段值、校验和提交时机。
            </CardDescription>
          </CardHeader>
          <CardContent class="grid gap-6 @min-[880px]/replacement:grid-cols-2">
            <Field>
              <FieldLabel :for="`${fieldId}-state`">查看状态</FieldLabel>
              <Select v-model="formState">
                <SelectTrigger :id="`${fieldId}-state`" class="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="default">默认</SelectItem>
                  <SelectItem value="error">错误</SelectItem>
                  <SelectItem value="readonly">只读</SelectItem>
                  <SelectItem value="disabled">禁用</SelectItem>
                </SelectContent>
              </Select>
            </Field>
            <Field :data-invalid="formState === 'error'">
              <FieldLabel :for="`${fieldId}-name`">名称</FieldLabel>
              <Input
                :id="`${fieldId}-name`"
                v-model="savedName"
                :disabled="formState === 'disabled'"
                :readonly="formState === 'readonly'"
                :aria-invalid="formState === 'error'"
                :aria-describedby="`${fieldId}-name-help`"
              />
              <FieldDescription
                :id="`${fieldId}-name-help`"
                :class="formState === 'error' ? 'text-destructive' : ''"
              >
                {{
                  formState === 'error'
                    ? '请检查名称；示例输入保持可见。'
                    : '默认输入保留清晰标签和必要说明。'
                }}
              </FieldDescription>
            </Field>
          </CardContent>
        </Card>
      </TabsContent>

      <TabsContent value="table">
        <Card>
          <CardHeader>
            <CardTitle>表格行、当前行、复选与状态</CardTitle>
            <CardDescription>
              拟采用 Table + Checkbox + Badge，当前行与勾选仍分别表达。
            </CardDescription>
          </CardHeader>
          <CardContent class="space-y-4 px-0">
            <Table class="min-w-[640px]">
              <TableHeader>
                <TableRow>
                  <TableHead class="w-16">
                    <Checkbox
                      :model-value="allChecked"
                      aria-label="勾选全部合成条目"
                      @update:model-value="
                        checked = $event === true ? rows.map((row) => row.id) : []
                      "
                    />
                  </TableHead>
                  <TableHead>名称</TableHead>
                  <TableHead>状态</TableHead>
                  <TableHead class="text-right">操作</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                <TableRow
                  v-for="row in rows"
                  :key="row.id"
                  :class="current === row.id ? 'bg-accent' : ''"
                  @click="current = row.id"
                >
                  <TableCell @click.stop>
                    <Checkbox
                      :model-value="checked.includes(row.id)"
                      :aria-label="`勾选${row.name}`"
                      @update:model-value="toggle(row.id, $event)"
                    />
                  </TableCell>
                  <TableCell>
                    <p class="font-medium">{{ row.name }}</p>
                    <p class="text-xs text-muted-foreground">{{ row.detail }}</p>
                  </TableCell>
                  <TableCell>
                    <Badge
                      variant="outline"
                      :class="
                        row.id === 1
                          ? 'border-success bg-success-soft text-success'
                          : 'border-warning bg-warning-soft text-warning'
                      "
                    >
                      {{ row.state }}
                    </Badge>
                  </TableCell>
                  <TableCell class="text-right">
                    <Button size="sm" variant="ghost" @click.stop="inspectRow(row.id)">查看</Button>
                  </TableCell>
                </TableRow>
              </TableBody>
            </Table>
            <p class="px-6 text-xs text-muted-foreground">
              当前行 {{ current }} · 已勾选
              {{ checked.length }} 项。这里不替换排序、分页或目标快照逻辑。
            </p>
          </CardContent>
        </Card>
      </TabsContent>

      <TabsContent value="dialog">
        <Card>
          <CardHeader>
            <CardTitle>标准编辑弹窗</CardTitle>
            <CardDescription>
              拟采用 Dialog；标题、描述、关闭、焦点约束和返回焦点由原组件承担。
            </CardDescription>
          </CardHeader>
          <CardContent class="space-y-4">
            <p class="text-muted-foreground">当前示例名称：{{ savedName }}</p>
            <Dialog v-model:open="dialogOpen">
              <DialogTrigger as-child>
                <Button @click="draftName = savedName">打开编辑弹窗</Button>
              </DialogTrigger>
              <DialogContent>
                <DialogHeader>
                  <DialogTitle>编辑控件示例</DialogTitle>
                  <DialogDescription>查看统一的字段、留白、按钮与焦点效果。</DialogDescription>
                </DialogHeader>
                <form class="space-y-6" @submit.prevent="save">
                  <Field>
                    <FieldLabel :for="`${fieldId}-draft`">名称</FieldLabel>
                    <Input :id="`${fieldId}-draft`" v-model="draftName" required />
                  </Field>
                  <DialogFooter>
                    <DialogClose as-child>
                      <Button type="button" variant="outline">取消</Button>
                    </DialogClose>
                    <Button type="submit">保存示例</Button>
                  </DialogFooter>
                </form>
              </DialogContent>
            </Dialog>
          </CardContent>
        </Card>
      </TabsContent>

      <TabsContent value="feedback">
        <Card>
          <CardHeader>
            <CardTitle>可靠状态与阶段进度</CardTitle>
            <CardDescription>
              拟采用 Badge、Alert 和 Progress，保留后端状态及可靠分母。
            </CardDescription>
          </CardHeader>
          <CardContent class="space-y-6">
            <div class="flex flex-wrap gap-2">
              <Badge variant="outline" class="border-success bg-success-soft text-success">
                <CircleCheck class="size-4" />
                已确认
              </Badge>
              <Badge variant="outline" class="border-warning bg-warning-soft text-warning">
                <CircleHelp class="size-4" />
                尚未确认
              </Badge>
              <Badge
                variant="outline"
                class="border-destructive bg-destructive-soft text-destructive"
              >
                <CircleX class="size-4" />
                明确失败
              </Badge>
            </div>
            <div class="space-y-2">
              <p class="text-sm">已知阶段总量 · 64 / 100</p>
              <Progress :model-value="64" class="h-2" aria-label="合成阶段已完成64，共100" />
            </div>
            <Alert variant="destructive">
              <AlertTitle>示例请求未完成</AlertTitle>
              <AlertDescription>
                输入和已完成结果保持可见。具体恢复范围沿用原业务逻辑。
              </AlertDescription>
            </Alert>
          </CardContent>
        </Card>
      </TabsContent>
    </Tabs>

    <p role="status" aria-live="polite" class="text-xs text-muted-foreground">{{ message }}</p>
  </section>
</template>
