<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'
import { CircleCheck, CircleHelp, CircleX, Info, Pencil, Plus, RefreshCw } from '@lucide/vue'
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
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Separator } from '@/components/ui/separator'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { suppressNativeViews } from '@/nativeViews'

// Sources: shadcn-vue Card, Table, Dialog and Select component examples.
// https://shadcn-vue.com/docs/components/dialog
// Reused: standard component composition. Adapted: 8px grid and in-memory demo semantics.
type ModelType = 'ocr' | 'embedding'
type Platform = 'paddleocr-api' | 'mineru-api' | 'dashscope' | 'openai-compatible'
type TestState = 'success' | 'unconfirmed' | 'failure'

interface ExampleService {
  id: string
  type: ModelType
  platform: Platform
  model: string
  alias: string
  endpoint: string
  credentialPresent: boolean
  testState: TestState
}

const initialServices: ExampleService[] = [
  {
    id: 'demo-paddle',
    type: 'ocr',
    platform: 'paddleocr-api',
    model: 'PaddleOCR-VL-1.6',
    alias: '扫描件正文解析',
    endpoint: 'https://paddleocr.aistudio-app.com',
    credentialPresent: true,
    testState: 'success',
  },
  {
    id: 'demo-embedding',
    type: 'embedding',
    platform: 'openai-compatible',
    model: 'example-embedding-v1',
    alias: '研究资料向量',
    endpoint: 'https://models.example.org/v1',
    credentialPresent: true,
    testState: 'unconfirmed',
  },
]

const platformNames: Record<Platform, string> = {
  'paddleocr-api': 'PaddleOCR 官方',
  'mineru-api': 'MinerU 官方',
  dashscope: '百炼原生',
  'openai-compatible': 'OpenAI 兼容',
}
const platformDefaults: Record<Platform, { model: string; endpoint: string }> = {
  'paddleocr-api': {
    model: 'PaddleOCR-VL-1.6',
    endpoint: 'https://paddleocr.aistudio-app.com',
  },
  'mineru-api': { model: 'vlm', endpoint: 'https://mineru.net/api/v4' },
  dashscope: {
    model: 'text-embedding-v4',
    endpoint: 'https://demo-workspace.cn-beijing.maas.aliyuncs.com/api/v1',
  },
  'openai-compatible': { model: '', endpoint: '' },
}
const statusPresentation = {
  success: {
    label: '测试通过',
    detail: '当前版本已确认（演示）',
    icon: CircleCheck,
    classes: 'border-success bg-success-soft text-success',
    description: '演示当前保存版本测试通过；这不是供应商连接验证。',
  },
  unconfirmed: {
    label: '尚未确认',
    detail: '测试未完成（演示）',
    icon: CircleHelp,
    classes: 'border-warning bg-warning-soft text-warning',
    description: '未测试、配置修改或网络未确认均显示黄色，不代表凭据失效。',
  },
  failure: {
    label: '测试失败',
    detail: '认证被拒绝（演示）',
    icon: CircleX,
    classes: 'border-destructive bg-destructive-soft text-destructive',
    description: '演示认证被拒绝：请检查 API Key；输入会保留供修改。',
  },
} as const

const services = ref(initialServices.map(service => ({ ...service })))
const open = ref(false)
const formId = useId()
const overlayReason = `reference-model-${formId}`
const draft = ref<ExampleService>({ ...initialServices[0]!, id: '' })
const apiKey = ref('')
const removeKey = ref(false)
const error = ref('')
const feedback = ref('')
const demoOutcome = ref<TestState>('success')
const demoResult = ref<TestState | null>(null)
const isNew = ref(false)
let returnFocus: HTMLElement | null = null
let nextId = 1

const platforms = computed<Platform[]>(() => draft.value.type === 'ocr'
  ? ['paddleocr-api', 'mineru-api', 'openai-compatible']
  : ['dashscope', 'openai-compatible'])
const original = computed(() => services.value.find(service => service.id === draft.value.id))
const connectionChanged = computed(() => {
  const saved = original.value
  return !saved || saved.type !== draft.value.type || saved.platform !== draft.value.platform
    || saved.model !== draft.value.model || saved.endpoint !== draft.value.endpoint
    || Boolean(apiKey.value) || removeKey.value
})
const displayedState = computed<TestState>(() => demoResult.value
  ?? (connectionChanged.value ? 'unconfirmed' : draft.value.testState))

function beginEdit(event: MouseEvent, service?: ExampleService) {
  returnFocus = event.currentTarget instanceof HTMLElement ? event.currentTarget : null
  isNew.value = !service
  draft.value = service ? { ...service } : {
    id: '',
    type: 'ocr',
    platform: 'paddleocr-api',
    model: platformDefaults['paddleocr-api'].model,
    alias: '',
    endpoint: platformDefaults['paddleocr-api'].endpoint,
    credentialPresent: false,
    testState: 'unconfirmed',
  }
  apiKey.value = ''
  removeKey.value = false
  error.value = ''
  demoOutcome.value = 'success'
  demoResult.value = null
  open.value = true
}

function closeEditor(next: boolean) {
  open.value = next
  if (!next) {
    apiKey.value = ''
    removeKey.value = false
    error.value = ''
    demoResult.value = null
  }
}

function restoreFocus(event: Event) {
  event.preventDefault()
  void nextTick(() => returnFocus?.isConnected && returnFocus.focus())
}

function changePlatform(value: unknown) {
  const platform = String(value) as Platform
  if (!platforms.value.includes(platform)) return
  draft.value.platform = platform
  draft.value.model = platformDefaults[platform].model
  draft.value.endpoint = platformDefaults[platform].endpoint
  demoResult.value = null
}

function changeType(value: unknown) {
  draft.value.type = String(value) as ModelType
  changePlatform(draft.value.type === 'ocr' ? 'paddleocr-api' : 'openai-compatible')
}

function save() {
  error.value = ''
  if (!draft.value.model.trim()) {
    error.value = '请填写模型名称，使用接口中的模型 ID。'
    return
  }
  try {
    const address = new URL(draft.value.endpoint)
    if (!['http:', 'https:'].includes(address.protocol)) throw new Error()
  } catch {
    error.value = '请填写完整的 HTTP 或 HTTPS API 根地址。'
    return
  }
  if (apiKey.value && removeKey.value) {
    error.value = '填写新示例凭据与移除已有凭据不能同时进行。'
    return
  }
  const saved: ExampleService = {
    ...draft.value,
    id: draft.value.id || `demo-added-${nextId++}`,
    model: draft.value.model.trim(),
    alias: draft.value.alias.trim() || draft.value.model.trim(),
    endpoint: draft.value.endpoint.trim(),
    credentialPresent: removeKey.value ? false : Boolean(apiKey.value) || draft.value.credentialPresent,
    testState: displayedState.value,
  }
  const index = services.value.findIndex(service => service.id === saved.id)
  if (index === -1) services.value.push(saved)
  else services.value[index] = saved
  feedback.value = '示例草稿已保存到当前页面。刷新页面后恢复初始数据。'
  closeEditor(false)
}

function refreshExample() {
  feedback.value = '已重新显示当前页面保存的示例数据，未读取真实模型配置。'
}

watch(
  () => [draft.value.type, draft.value.platform, draft.value.model, draft.value.endpoint, apiKey.value, removeKey.value],
  () => { demoResult.value = null },
)
watch(open, value => suppressNativeViews(value, overlayReason), { flush: 'sync' })
onBeforeUnmount(() => suppressNativeViews(false, overlayReason))
</script>

<template>
  <TooltipProvider>
    <section
      class="min-w-0 space-y-6"
      aria-label="模型服务交互示例"
    >
      <header class="flex flex-wrap items-start justify-end gap-4">
        <div class="flex items-center gap-2">
          <Tooltip>
            <TooltipTrigger as-child>
              <Button
                type="button"
                variant="outline"
                class="size-10"
                aria-label="刷新示例列表"
                @click="refreshExample"
              >
                <RefreshCw
                  class="size-4"
                  aria-hidden="true"
                />
              </Button>
            </TooltipTrigger>
            <TooltipContent>刷新示例列表</TooltipContent>
          </Tooltip>
          <Button
            type="button"
            class="h-10 gap-2 px-4"
            @click="beginEdit($event)"
          >
            <Plus
              class="size-4"
              aria-hidden="true"
            />
            新增模型
          </Button>
        </div>
      </header>

      <Card class="min-w-0 gap-0 rounded-lg py-0 shadow-none">
        <CardHeader class="gap-2 p-6">
          <div class="flex flex-wrap items-center justify-between gap-4">
            <CardTitle class="text-base leading-6 font-semibold">已保存的模型</CardTitle>
            <Badge
              variant="outline"
              class="h-6 px-2 py-0 tabular-nums"
            >{{ services.length }} 个服务</Badge>
          </div>
          <CardDescription class="text-sm leading-6">保存服务后，可在每个资料库中设置不同的业务模型。</CardDescription>
        </CardHeader>
        <CardContent class="min-w-0 px-0 pb-0">
          <Table>
            <TableHeader>
              <TableRow class="bg-muted/50 hover:bg-muted/50">
                <TableHead class="h-12 px-6 text-xs leading-6">模型名称</TableHead>
                <TableHead class="h-12 px-4 text-xs leading-6">类型与平台</TableHead>
                <TableHead class="h-12 px-4 text-xs leading-6">连接状态</TableHead>
                <TableHead class="h-12 px-6 text-right text-xs leading-6">操作</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              <TableRow
                v-for="service in services"
                :key="service.id"
                class="h-24"
              >
                <TableCell class="min-w-64 px-6 py-4">
                  <p class="break-words text-sm leading-6 font-medium">{{ service.model }}</p>
                  <p class="break-words text-xs leading-6 text-muted-foreground">{{ service.alias }}</p>
                </TableCell>
                <TableCell class="px-4 py-4">
                  <p class="text-sm leading-6">{{ service.type === 'ocr' ? '文档解析' : '文本向量' }}</p>
                  <p class="whitespace-nowrap text-xs leading-6 text-muted-foreground">{{ platformNames[service.platform] }}</p>
                </TableCell>
                <TableCell class="px-4 py-4">
                  <Tooltip>
                    <TooltipTrigger as-child>
                      <Badge
                        variant="outline"
                        class="h-6 gap-2 whitespace-nowrap px-2 py-0"
                        :class="statusPresentation[service.testState].classes"
                        tabindex="0"
                      >
                        <component
                          :is="statusPresentation[service.testState].icon"
                          class="size-4"
                          aria-hidden="true"
                        />
                        {{ statusPresentation[service.testState].label }}
                      </Badge>
                    </TooltipTrigger>
                    <TooltipContent class="max-w-72">{{ statusPresentation[service.testState].description }}</TooltipContent>
                  </Tooltip>
                  <p class="whitespace-nowrap text-xs leading-6 text-muted-foreground">{{ statusPresentation[service.testState].detail }}</p>
                </TableCell>
                <TableCell class="px-6 py-4 text-right">
                  <Button
                    type="button"
                    variant="outline"
                    class="h-8 gap-2 px-2"
                    :aria-label="`编辑 ${service.model}`"
                    @click="beginEdit($event, service)"
                  >
                    <Pencil
                      class="size-4"
                      aria-hidden="true"
                    />
                    编辑
                  </Button>
                </TableCell>
              </TableRow>
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      <Alert class="border-info/30 bg-info-soft p-4 text-info">
        <Info
          class="size-4"
          aria-hidden="true"
        />
        <AlertTitle class="text-sm leading-6 font-medium">可交互的规范示例</AlertTitle>
        <AlertDescription class="text-sm leading-6 text-info">可以新增、编辑和取消。所有服务与测试结果仅存于当前页面；不会读取真实配置或发送网络请求。请只填写示例凭据。</AlertDescription>
      </Alert>
      <p
        v-if="feedback"
        role="status"
        class="text-sm leading-6 text-muted-foreground"
      >{{ feedback }}</p>

      <Dialog
        :open="open"
        @update:open="closeEditor"
      >
        <DialogContent
          class="flex max-h-[calc(100dvh-2rem)] w-[calc(100vw-2rem)] flex-col gap-6 rounded-xl p-6 sm:max-w-2xl"
          @close-auto-focus="restoreFocus"
        >
          <DialogHeader class="gap-2">
            <DialogTitle class="text-base leading-6 font-semibold">{{ isNew ? '新增模型' : '编辑模型' }}</DialogTitle>
            <DialogDescription class="text-sm leading-6">修改当前页面的示例草稿。取消或关闭弹窗会放弃本次修改。</DialogDescription>
          </DialogHeader>
          <form
            class="flex min-h-0 flex-col gap-6"
            @submit.prevent="save"
          >
            <div class="grid min-h-0 gap-4 overflow-y-auto">
              <div class="grid gap-4 sm:grid-cols-2">
                <div class="grid gap-2">
                  <Label
                    :for="`${formId}-type`"
                    class="text-sm leading-6"
                  >模型类型</Label>
                  <Select
                    :model-value="draft.type"
                    @update:model-value="changeType"
                  >
                    <SelectTrigger
                      :id="`${formId}-type`"
                      class="h-10 w-full px-4"
                    ><SelectValue /></SelectTrigger>
                    <SelectContent>
                      <SelectItem value="ocr">文档解析（OCR）</SelectItem>
                      <SelectItem value="embedding">文本向量</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                <div class="grid gap-2">
                  <Label
                    :for="`${formId}-platform`"
                    class="text-sm leading-6"
                  >模型平台</Label>
                  <Select
                    :model-value="draft.platform"
                    @update:model-value="changePlatform"
                  >
                    <SelectTrigger
                      :id="`${formId}-platform`"
                      class="h-10 w-full px-4"
                    ><SelectValue /></SelectTrigger>
                    <SelectContent>
                      <SelectItem
                        v-for="platform in platforms"
                        :key="platform"
                        :value="platform"
                      >{{ platformNames[platform] }}</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
              </div>
              <div class="grid gap-2">
                <Label
                  :for="`${formId}-model`"
                  class="text-sm leading-6"
                >模型名称</Label>
                <Input
                  :id="`${formId}-model`"
                  v-model="draft.model"
                  class="h-10 px-4"
                  :aria-describedby="`${formId}-model-help`"
                  placeholder="填写接口使用的模型 ID"
                />
                <p
                  :id="`${formId}-model-help`"
                  class="text-xs leading-6 text-muted-foreground"
                >可自由输入完整模型 ID，例如 PaddleOCR-VL-1.6。</p>
              </div>
              <div class="grid gap-2">
                <Label
                  :for="`${formId}-alias`"
                  class="text-sm leading-6"
                >名称别名</Label>
                <Input
                  :id="`${formId}-alias`"
                  v-model="draft.alias"
                  class="h-10 px-4"
                  placeholder="留空时使用模型名称"
                />
              </div>
              <div class="grid gap-2">
                <Label
                  :for="`${formId}-endpoint`"
                  class="text-sm leading-6"
                >Base URL</Label>
                <Input
                  :id="`${formId}-endpoint`"
                  v-model="draft.endpoint"
                  class="h-10 px-4"
                  type="url"
                  autocomplete="off"
                  :aria-describedby="`${formId}-endpoint-help`"
                  placeholder="https://models.example.org/v1"
                />
                <p
                  :id="`${formId}-endpoint-help`"
                  class="text-xs leading-6 text-muted-foreground"
                >填写 API 根地址。切换平台会将当前草稿恢复为该平台的示例默认值。</p>
              </div>
              <div class="grid gap-2">
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <Label
                    :for="`${formId}-key`"
                    class="text-sm leading-6"
                  >API Key <span class="text-muted-foreground">（仅示例）</span></Label>
                  <Badge
                    variant="outline"
                    class="h-6 gap-2 px-2 py-0"
                    :class="statusPresentation[displayedState].classes"
                  >
                    <component
                      :is="statusPresentation[displayedState].icon"
                      class="size-4"
                      aria-hidden="true"
                    />
                    {{ statusPresentation[displayedState].label }}
                  </Badge>
                </div>
                <Input
                  :id="`${formId}-key`"
                  v-model="apiKey"
                  class="h-10 px-4"
                  type="password"
                  autocomplete="new-password"
                  :aria-describedby="`${formId}-key-help`"
                  :placeholder="draft.credentialPresent ? '留空保留已保存的示例凭据' : '只填写示例值，例如 DEMO_ONLY'"
                />
                <p
                  :id="`${formId}-key-help`"
                  class="text-xs leading-6 text-muted-foreground"
                >{{ draft.credentialPresent ? '已有示例凭据。留空保留，填写新值替换；示例不会保存密钥原文。' : '当前未保存示例凭据。此页面不连接真实服务。' }}</p>
                <div
                  v-if="draft.credentialPresent"
                  class="flex items-center gap-2"
                >
                  <Checkbox
                    :id="`${formId}-remove-key`"
                    :model-value="removeKey"
                    @update:model-value="removeKey = $event === true"
                  />
                  <Label
                    :for="`${formId}-remove-key`"
                    class="text-sm leading-6 font-normal"
                  >移除已保存的示例 API Key</Label>
                </div>
              </div>
              <Separator />
              <div class="grid gap-2">
                <Label
                  :for="`${formId}-outcome`"
                  class="text-sm leading-6"
                >演示测试结果</Label>
                <div class="flex flex-wrap items-center gap-2">
                  <Select v-model="demoOutcome">
                    <SelectTrigger
                      :id="`${formId}-outcome`"
                      class="h-10 min-w-40 flex-1 px-4"
                    ><SelectValue /></SelectTrigger>
                    <SelectContent>
                      <SelectItem value="success">成功：测试通过</SelectItem>
                      <SelectItem value="unconfirmed">未确认：等待恢复</SelectItem>
                      <SelectItem value="failure">失败：明确拒绝</SelectItem>
                    </SelectContent>
                  </Select>
                  <Button
                    type="button"
                    variant="outline"
                    class="h-10 px-4"
                    @click="demoResult = demoOutcome"
                  >演示测试</Button>
                </div>
                <p class="text-xs leading-6 text-muted-foreground">仅切换范式展示的红、黄、绿状态，不执行真实连接测试。</p>
                <p
                  v-if="demoResult"
                  role="status"
                  class="text-sm leading-6"
                  :class="demoResult === 'success' ? 'text-success' : demoResult === 'failure' ? 'text-destructive' : 'text-warning'"
                >{{ statusPresentation[demoResult].description }}</p>
              </div>
              <Alert
                v-if="error"
                variant="destructive"
                role="alert"
                class="p-4"
              >
                <CircleX
                  class="size-4"
                  aria-hidden="true"
                />
                <AlertDescription>{{ error }}</AlertDescription>
              </Alert>
            </div>
            <DialogFooter class="shrink-0 gap-2">
              <DialogClose as-child><Button type="button" variant="outline" class="h-10 px-4">取消</Button></DialogClose>
              <Button
                type="submit"
                class="h-10 px-4"
              >保存示例</Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </section>
  </TooltipProvider>
</template>
