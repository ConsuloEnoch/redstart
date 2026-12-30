<script setup lang="ts">
import { computed, reactive, ref, useId } from 'vue'
import { Check, ChevronsUpDown, Eye, EyeOff, Highlighter, RotateCcw } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import { Command, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList } from '@/components/ui/command'
import { Field, FieldDescription, FieldError, FieldGroup, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Separator } from '@/components/ui/separator'
import { Slider } from '@/components/ui/slider'
import { Switch } from '@/components/ui/switch'
import { Textarea } from '@/components/ui/textarea'
import { Toggle } from '@/components/ui/toggle'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'

// Official Field / Combobox / Toggle Group compositions, using local shadcn-vue components.
// This isolated reference has no store, persistence, host bridge, or network requests.
const prefix = useId()
const fieldId = (name: string) => `${prefix}-${name}`
const initialValues = () => ({
  title: '江南商埠调查（合成示例）',
  requiredTitle: '',
  password: 'synthetic-preview-key',
  compact: '商埠',
  notes: '本段为合成校对备注，可在此修改并观察多行输入的样式。',
  pageSize: '',
  model: '',
  selected: ['title'],
  showOriginal: true,
  showPageLabel: false,
  range: 'current',
  fontSize: [18],
  zoom: [100],
  readingMode: 'text',
  highlight: true,
})
const draft = reactive(initialValues())
const passwordVisible = ref(false)
const candidateOpen = ref(false)
const requiredChecked = ref(true)
const feedback = ref('全部控件只修改本页内存，可随时重置。')
const columns = [
  { value: 'title', label: '题名' },
  { value: 'author', label: '责任者' },
  { value: 'year', label: '出版年代' },
]
const candidates = [
  { value: 'synthetic-ocr-standard', label: 'synthetic-ocr-standard' },
  { value: 'synthetic-ocr-fast', label: 'synthetic-ocr-fast' },
  { value: 'synthetic-ocr-detail', label: 'synthetic-ocr-detail' },
]
const requiredError = computed(() => requiredChecked.value && !draft.requiredTitle.trim())
const fontSize = computed(() => draft.fontSize[0] ?? 18)
const zoom = computed(() => draft.zoom[0] ?? 100)
const allColumns = computed<boolean | 'indeterminate'>({
  get: () => draft.selected.length === 0
    ? false
    : draft.selected.length === columns.length ? true : 'indeterminate',
  set: value => { draft.selected = value === true ? columns.map(column => column.value) : [] },
})

function toggleColumn(value: string, checked: boolean | 'indeterminate') {
  draft.selected = checked === true
    ? [...new Set([...draft.selected, value])]
    : draft.selected.filter(item => item !== value)
}

function chooseCandidate(value: string) {
  draft.model = value
  candidateOpen.value = false
}

function updateReadingMode(value: unknown) {
  if (typeof value === 'string') draft.readingMode = value
}

function validateTitle() {
  requiredChecked.value = true
  feedback.value = draft.requiredTitle.trim()
    ? '必填校验通过，演示内容保留在本页。'
    : '请补全题名，错误已显示在对应字段下方。'
}

function reset() {
  Object.assign(draft, initialValues())
  passwordVisible.value = false
  candidateOpen.value = false
  requiredChecked.value = true
  feedback.value = '已恢复全部表单控件的初始示例。'
}
</script>

<template>
  <TooltipProvider>
    <section class="@container/forms min-w-0 space-y-6" aria-label="表单与选择控件示例">
      <div class="flex flex-wrap items-center justify-between gap-4">
        <p class="min-w-0 text-sm leading-6 text-muted-foreground" role="status" aria-live="polite">
          {{ feedback }}
        </p>
        <Button type="button" variant="outline" class="h-10 gap-2 px-4" @click="reset">
          <RotateCcw class="size-4" aria-hidden="true" />
          重置控件
        </Button>
      </div>

      <Card class="min-w-0 gap-0 py-0 shadow-none">
        <CardHeader class="gap-2 p-6">
          <CardTitle class="text-base leading-6 font-semibold">文本输入与字段状态</CardTitle>
          <CardDescription class="text-sm leading-6">常规高度 40px，密集工具栏 32px。标签、帮助与错误组成完整字段。</CardDescription>
        </CardHeader>
        <CardContent class="px-6 pb-6">
          <FieldGroup class="grid min-w-0 grid-cols-1 gap-6 @min-[760px]/forms:grid-cols-2">
            <Field>
              <FieldLabel :for="fieldId('title')">默认 · 题名</FieldLabel>
              <Input :id="fieldId('title')" v-model="draft.title" :aria-describedby="fieldId('title-help')" />
              <FieldDescription :id="fieldId('title-help')">保留可见标签，placeholder 仅作输入提示。</FieldDescription>
            </Field>
            <Field :data-invalid="requiredError">
              <FieldLabel :for="fieldId('required')">错误 · 题名（必填）</FieldLabel>
              <Input
                :id="fieldId('required')"
                v-model="draft.requiredTitle"
                placeholder="填写题名后验证"
                aria-required="true"
                :aria-invalid="requiredError"
                :aria-describedby="fieldId(requiredError ? 'required-error' : 'required-help')"
              />
              <FieldError v-if="requiredError" :id="fieldId('required-error')" class="text-xs leading-6">请填写题名。</FieldError>
              <FieldDescription v-else :id="fieldId('required-help')">输入已保留，可使用下方按钮验证。</FieldDescription>
            </Field>
            <Field data-disabled="true">
              <FieldLabel :for="fieldId('disabled')">禁用 · 资料编号</FieldLabel>
              <Input :id="fieldId('disabled')" model-value="SYN-001" disabled :aria-describedby="fieldId('disabled-help')" />
              <FieldDescription :id="fieldId('disabled-help')">当前状态不可编辑，也不进入键盘 Tab 顺序。</FieldDescription>
            </Field>
            <Field>
              <FieldLabel :for="fieldId('readonly')">只读 · 来源标识</FieldLabel>
              <Input :id="fieldId('readonly')" model-value="synthetic-source-001" readonly :aria-describedby="fieldId('readonly-help')" />
              <FieldDescription :id="fieldId('readonly-help')">允许聚焦和复制，不允许修改。</FieldDescription>
            </Field>
            <Field>
              <FieldLabel :for="fieldId('password')">密码 · 显示与隐藏</FieldLabel>
              <div class="flex min-w-0 items-center gap-2">
                <Input
                  :id="fieldId('password')"
                  v-model="draft.password"
                  :type="passwordVisible ? 'text' : 'password'"
                  autocomplete="off"
                  :aria-describedby="fieldId('password-help')"
                />
                <Tooltip>
                  <TooltipTrigger as-child>
                    <Button
                      type="button"
                      variant="outline"
                      size="icon"
                      :aria-label="passwordVisible ? '隐藏示例密码' : '显示示例密码'"
                      :aria-pressed="passwordVisible"
                      :aria-controls="fieldId('password')"
                      @click="passwordVisible = !passwordVisible"
                    >
                      <EyeOff v-if="passwordVisible" class="size-4" aria-hidden="true" />
                      <Eye v-else class="size-4" aria-hidden="true" />
                    </Button>
                  </TooltipTrigger>
                  <TooltipContent>{{ passwordVisible ? '隐藏示例密码' : '显示示例密码' }}</TooltipContent>
                </Tooltip>
              </div>
              <FieldDescription :id="fieldId('password-help')">内容为合成字符串，不是真实凭据。</FieldDescription>
            </Field>
            <Field>
              <FieldLabel :for="fieldId('compact')">密集 · 工具栏输入</FieldLabel>
              <div class="flex min-w-0 items-center gap-2">
                <Input :id="fieldId('compact')" v-model="draft.compact" class="h-8 px-2 py-0" :aria-describedby="fieldId('compact-help')" />
                <Button type="button" variant="outline" size="sm" @click="draft.compact = ''">清空</Button>
              </div>
              <FieldDescription :id="fieldId('compact-help')">仅限密集工具栏，输入与相邻按钮同高 32px。</FieldDescription>
            </Field>
            <Field class="@min-[760px]/forms:col-span-2">
              <FieldLabel :for="fieldId('notes')">多行 · 校对备注</FieldLabel>
              <Textarea :id="fieldId('notes')" v-model="draft.notes" class="min-h-24 px-4 py-2" :aria-describedby="fieldId('notes-help')" />
              <FieldDescription :id="fieldId('notes-help')">最小高度 96px，长内容保持可读。</FieldDescription>
            </Field>
          </FieldGroup>
          <div class="mt-6 flex flex-wrap items-center gap-4">
            <Button type="button" variant="outline" @click="validateTitle">验证必填内容</Button>
            <p class="text-xs leading-6 text-muted-foreground">不会提交或保存到资料库。</p>
          </div>
        </CardContent>
      </Card>

      <Card class="min-w-0 gap-0 py-0 shadow-none">
        <CardHeader class="gap-2 p-6">
          <CardTitle class="text-base leading-6 font-semibold">选择器与可手填候选</CardTitle>
          <CardDescription class="text-sm leading-6">固定选项用 Select，自由输入与可搜索候选组合使用 Input + Popover + Command。</CardDescription>
        </CardHeader>
        <CardContent class="px-6 pb-6">
          <FieldGroup class="grid min-w-0 grid-cols-1 gap-6 @min-[760px]/forms:grid-cols-2">
            <Field>
              <FieldLabel :for="fieldId('page-size')">固定选项 · 每页数量</FieldLabel>
              <Select v-model="draft.pageSize">
                <SelectTrigger :id="fieldId('page-size')" class="w-full" :aria-describedby="fieldId('page-size-help')">
                  <SelectValue placeholder="请选择每页数量" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="20">20 条</SelectItem>
                  <SelectItem value="50">50 条</SelectItem>
                  <SelectItem value="100">100 条</SelectItem>
                </SelectContent>
              </Select>
              <FieldDescription :id="fieldId('page-size-help')">初始未选择，明确操作后才采用选项。</FieldDescription>
            </Field>
            <Field data-disabled="true">
              <FieldLabel :for="fieldId('empty-select')">空态 · 可用服务</FieldLabel>
              <Select disabled>
                <SelectTrigger :id="fieldId('empty-select')" class="w-full" :aria-describedby="fieldId('empty-select-help')">
                  <SelectValue placeholder="暂无可用服务" />
                </SelectTrigger>
              </Select>
              <FieldDescription :id="fieldId('empty-select-help')">尚未保存可用服务；实际业务提供“新增模型服务”入口。</FieldDescription>
            </Field>
            <Field class="@min-[760px]/forms:col-span-2">
              <FieldLabel :for="fieldId('model')">可手填 · 模型 ID</FieldLabel>
              <div class="flex min-w-0 items-center gap-2">
                <Input
                  :id="fieldId('model')"
                  v-model="draft.model"
                  placeholder="手填模型 ID，或从候选选择"
                  spellcheck="false"
                  :aria-describedby="fieldId('model-help')"
                />
                <Popover v-model:open="candidateOpen">
                  <PopoverTrigger as-child>
                    <Button type="button" variant="outline" class="h-10 gap-2 px-4">
                      候选
                      <ChevronsUpDown class="size-4" aria-hidden="true" />
                    </Button>
                  </PopoverTrigger>
                  <PopoverContent align="end" class="w-80 max-w-[calc(100vw-2rem)] p-0">
                    <Command>
                      <CommandInput placeholder="搜索合成候选…" aria-label="搜索模型候选" />
                      <CommandList :id="fieldId('candidate-list')">
                        <CommandEmpty class="px-4 py-6 text-sm leading-6">没有匹配候选。关闭列表后可直接手填。</CommandEmpty>
                        <CommandGroup heading="合成模型候选">
                          <CommandItem v-for="candidate in candidates" :key="candidate.value" :value="candidate.value" @select="chooseCandidate(candidate.value)">
                            <Check class="size-4 shrink-0" :class="draft.model === candidate.value ? 'opacity-100' : 'opacity-0'" aria-hidden="true" />
                            <span class="min-w-0 truncate text-sm leading-6">{{ candidate.label }}</span>
                          </CommandItem>
                        </CommandGroup>
                      </CommandList>
                    </Command>
                  </PopoverContent>
                </Popover>
              </div>
              <FieldDescription :id="fieldId('model-help')">搜索、打开或关闭候选均不会代选。按 Enter 或点击候选才更新输入；Escape 关闭候选。</FieldDescription>
              <p class="break-words text-xs leading-6 text-muted-foreground">当前输入：{{ draft.model || '尚未填写' }}</p>
            </Field>
          </FieldGroup>
        </CardContent>
      </Card>

      <Card class="min-w-0 gap-0 py-0 shadow-none">
        <CardHeader class="gap-2 p-6">
          <CardTitle class="text-base leading-6 font-semibold">复选、开关与单选</CardTitle>
          <CardDescription class="text-sm leading-6">复选表达独立选择，Switch 表达即时偏好，RadioGroup 表达一组选一。</CardDescription>
        </CardHeader>
        <CardContent class="grid min-w-0 grid-cols-1 gap-8 px-6 pb-6 @min-[880px]/forms:grid-cols-3">
          <div class="space-y-4" role="group" :aria-labelledby="fieldId('columns-label')">
            <p :id="fieldId('columns-label')" class="text-sm leading-6 font-medium">显示列 · 含部分选中</p>
            <div class="flex min-h-8 items-center gap-2">
              <Checkbox :id="fieldId('all-columns')" v-model="allColumns" />
              <Label :for="fieldId('all-columns')">全选示例列</Label>
            </div>
            <div class="grid gap-2 pl-6">
              <div v-for="column in columns" :key="column.value" class="flex min-h-8 items-center gap-2">
                <Checkbox :id="fieldId(`column-${column.value}`)" :model-value="draft.selected.includes(column.value)" @update:model-value="toggleColumn(column.value, $event)" />
                <Label :for="fieldId(`column-${column.value}`)">{{ column.label }}</Label>
              </div>
            </div>
            <div class="flex min-h-8 items-center gap-2">
              <Checkbox :id="fieldId('checkbox-disabled')" disabled />
              <Label :for="fieldId('checkbox-disabled')">禁用选项</Label>
            </div>
            <p class="text-xs leading-6 text-muted-foreground">已选择 {{ draft.selected.length }} / {{ columns.length }} 列。</p>
          </div>
          <div class="space-y-4" role="group" :aria-labelledby="fieldId('switch-label')">
            <p :id="fieldId('switch-label')" class="text-sm leading-6 font-medium">即时偏好 · Switch</p>
            <div class="flex min-h-8 items-center gap-2">
              <Switch :id="fieldId('show-original')" v-model="draft.showOriginal" />
              <Label :for="fieldId('show-original')">显示原件</Label>
            </div>
            <div class="flex min-h-8 items-center gap-2">
              <Switch :id="fieldId('show-page-label')" v-model="draft.showPageLabel" />
              <Label :for="fieldId('show-page-label')">显示原书页码</Label>
            </div>
            <div class="flex min-h-8 items-center gap-2">
              <Switch :id="fieldId('switch-disabled')" disabled />
              <Label :for="fieldId('switch-disabled')">禁用开关</Label>
            </div>
            <p class="text-xs leading-6 text-muted-foreground">在开与关之间切换，标签保持不变。</p>
          </div>
          <div class="space-y-4">
            <p :id="fieldId('radio-label')" class="text-sm leading-6 font-medium">范围 · RadioGroup</p>
            <RadioGroup v-model="draft.range" class="gap-4" :aria-labelledby="fieldId('radio-label')">
              <div class="flex min-h-8 items-center gap-2">
                <RadioGroupItem :id="fieldId('range-current')" value="current" />
                <Label :for="fieldId('range-current')">当前页</Label>
              </div>
              <div class="flex min-h-8 items-center gap-2">
                <RadioGroupItem :id="fieldId('range-selected')" value="selected" />
                <Label :for="fieldId('range-selected')">已选文献</Label>
              </div>
              <div class="flex min-h-8 items-center gap-2">
                <RadioGroupItem :id="fieldId('range-disabled')" value="disabled" disabled />
                <Label :for="fieldId('range-disabled')">禁用选项</Label>
              </div>
            </RadioGroup>
            <p class="text-xs leading-6 text-muted-foreground">方向键切换，同组保持一项选中。</p>
          </div>
        </CardContent>
      </Card>

      <Card class="min-w-0 gap-0 py-0 shadow-none">
        <CardHeader class="gap-2 p-6">
          <CardTitle class="text-base leading-6 font-semibold">连续值与分段切换</CardTitle>
          <CardDescription class="text-sm leading-6">Slider 显示当前数值，Toggle 与 ToggleGroup 明确展示选中状态。</CardDescription>
        </CardHeader>
        <CardContent class="space-y-6 px-6 pb-6">
          <div class="grid min-w-0 grid-cols-1 gap-8 @min-[760px]/forms:grid-cols-2">
            <Field>
              <div class="flex items-center justify-between gap-4">
                <FieldLabel :id="fieldId('font-label')">阅读字号</FieldLabel>
                <output class="text-sm leading-6 tabular-nums">{{ fontSize }} px</output>
              </div>
              <Slider v-model="draft.fontSize" class="min-h-10" :min="14" :max="26" :step="2" :aria-labelledby="fieldId('font-label')" />
              <FieldDescription>14–26px，步长 2px。方向键调整，Home / End 到边界。</FieldDescription>
            </Field>
            <Field>
              <div class="flex items-center justify-between gap-4">
                <FieldLabel :id="fieldId('zoom-label')">原件缩放</FieldLabel>
                <output class="text-sm leading-6 tabular-nums">{{ zoom }}%</output>
              </div>
              <Slider v-model="draft.zoom" class="min-h-10" :min="50" :max="200" :step="10" :aria-labelledby="fieldId('zoom-label')" />
              <FieldDescription>50–200%，步长 10%。数值仅演示，不缩放真实原件。</FieldDescription>
            </Field>
          </div>
          <Separator />
          <div class="flex flex-wrap items-start gap-8">
            <div class="space-y-2">
              <p :id="fieldId('mode-label')" class="text-sm leading-6 font-medium">分段切换 · 单选</p>
              <ToggleGroup :model-value="draft.readingMode" type="single" variant="outline" :aria-labelledby="fieldId('mode-label')" @update:model-value="updateReadingMode">
                <ToggleGroupItem value="original" class="h-10 px-4">原件</ToggleGroupItem>
                <ToggleGroupItem value="text" class="h-10 px-4">正文</ToggleGroupItem>
                <ToggleGroupItem value="split" class="h-10 px-4">对照</ToggleGroupItem>
              </ToggleGroup>
            </div>
            <div class="space-y-2">
              <p class="text-sm leading-6 font-medium">独立切换 · 按下状态</p>
              <Toggle v-model="draft.highlight" variant="outline" class="h-10 gap-2 px-4" aria-label="显示搜索命中">
                <Highlighter class="size-4" aria-hidden="true" />
                显示命中
              </Toggle>
            </div>
            <div class="space-y-2">
              <p class="text-sm leading-6 font-medium">禁用</p>
              <Toggle variant="outline" class="h-10 px-4" disabled>禁用切换</Toggle>
            </div>
          </div>
          <p class="break-words font-serif leading-8" :style="{ fontSize: `${fontSize}px` }">
            合成正文：欲考<mark v-if="draft.highlight" class="rounded-sm bg-highlight text-highlight-foreground">商埠</mark><template v-else>商埠</template>之盛衰，当合货价、运费与各业交易情形而观之。
          </p>
        </CardContent>
      </Card>
    </section>
  </TooltipProvider>
</template>
