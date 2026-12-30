<script setup lang="ts">
import { ref, useId } from 'vue'
import {
  CircleCheck,
  CircleDashed,
  CircleHelp,
  CircleX,
  Info,
  LoaderCircle,
  Save,
} from '@lucide/vue'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Separator } from '@/components/ui/separator'
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@/components/ui/tooltip'

// Official component compositions: https://shadcn-vue.com/docs/components
// These controls only update local demonstration state; no data is persisted.
const normalId = useId()
const requiredId = useId()
const disabledId = useId()
const normalValue = ref('上海总商会月报（合成示例）')
const requiredValue = ref('')
const fieldError = ref('题名为必填项，请补全后再验证。')
const validationMessage = ref('')
const busy = ref(false)
const actionMessage = ref('点击按钮可查看交互反馈，全部操作仅在本页演示。')

function demonstrate(label: string) {
  actionMessage.value = `已触发“${label}”示例；未执行真实资料操作。`
}

function validateRequired() {
  validationMessage.value = ''
  if (!requiredValue.value.trim()) {
    fieldError.value = '题名为必填项，请补全后再验证。'
    return
  }
  fieldError.value = ''
  validationMessage.value = `校验通过：“${requiredValue.value.trim()}”。此示例不会保存到资料库。`
}

function updateRequired(value: string | number) {
  requiredValue.value = String(value)
  fieldError.value = ''
  validationMessage.value = ''
}

function toggleBusy() {
  busy.value = !busy.value
  actionMessage.value = busy.value
    ? '正在演示忙碌状态。使用“结束忙碌演示”恢复按钮，没有后台任务。'
    : '忙碌演示已结束，保存按钮恢复可用。'
}
</script>

<template>
  <TooltipProvider>
    <section class="@container/components min-w-0 space-y-6" aria-label="基础组件与排版规范示例">
      <p class="text-sm leading-6 text-muted-foreground">
        统一控件、状态与文字层级，让每个研究页面遵循同一套视觉语言。
      </p>

      <Card class="min-w-0 gap-0 py-0 shadow-none">
        <CardHeader class="gap-2 p-6">
          <CardTitle class="text-base leading-6 font-semibold">按钮与操作层级</CardTitle>
          <CardDescription class="text-sm leading-6">
            标准操作高 40px；同一操作区域只突出一个主动作，其余按用途选择现成 variant。
          </CardDescription>
        </CardHeader>
        <CardContent class="space-y-6 px-6 pb-6">
          <div class="grid grid-cols-1 gap-6 @min-[880px]/components:grid-cols-2">
            <div class="space-y-2">
              <p class="text-xs leading-6 text-muted-foreground">default · 主动作</p>
              <Button type="button" class="h-10 gap-2 px-4" :disabled="busy" :aria-busy="busy" @click="demonstrate('保存元数据')">
                <LoaderCircle v-if="busy" class="size-4 animate-spin motion-reduce:animate-none" aria-hidden="true" />
                <Save v-else class="size-4" aria-hidden="true" />
                {{ busy ? '正在保存…' : '保存元数据' }}
              </Button>
            </div>
            <div class="space-y-2">
              <p class="text-xs leading-6 text-muted-foreground">outline / secondary · 常规与次要操作</p>
              <div class="flex flex-wrap items-center gap-2">
                <Button type="button" variant="outline" class="h-10 px-4" @click="demonstrate('取消编辑')">取消编辑</Button>
                <Button type="button" variant="secondary" class="h-10 px-4" @click="demonstrate('查看详情')">查看详情</Button>
              </div>
            </div>
            <div class="space-y-2">
              <p class="text-xs leading-6 text-muted-foreground">ghost / link · 轻量入口</p>
              <div class="flex flex-wrap items-center gap-2">
                <Button type="button" variant="ghost" class="h-10 px-4" @click="demonstrate('重置条件')">重置条件</Button>
                <Button type="button" variant="link" class="h-10 px-4" @click="demonstrate('查看使用说明')">查看使用说明</Button>
              </div>
            </div>
            <div class="space-y-2">
              <p class="text-xs leading-6 text-muted-foreground">destructive / disabled · 危险与不可用状态</p>
              <div class="flex flex-wrap items-center gap-2">
                <Button type="button" variant="destructive" class="h-10 px-4" @click="demonstrate('危险操作样式')">危险操作示例</Button>
                <Button type="button" variant="outline" class="h-10 px-4" disabled>暂未接入</Button>
              </div>
            </div>
          </div>
          <Separator />
          <div class="flex flex-wrap items-center gap-4">
            <Button type="button" variant="outline" class="h-10 px-4" :aria-pressed="busy" @click="toggleBusy">
              {{ busy ? '结束忙碌演示' : '开始忙碌演示' }}
            </Button>
            <p class="min-w-0 flex-1 basis-64 text-xs leading-6 text-muted-foreground" role="status" aria-live="polite">
              {{ actionMessage }}
            </p>
          </div>
        </CardContent>
      </Card>

      <div class="grid min-w-0 grid-cols-1 items-start gap-6 @min-[880px]/components:grid-cols-2">
        <Card class="min-w-0 gap-0 py-0 shadow-none">
          <CardHeader class="gap-2 p-6">
            <CardTitle class="text-base leading-6 font-semibold">表单与就地反馈</CardTitle>
            <CardDescription class="text-sm leading-6">
              可见标签、40px 输入框与字段帮助组成完整字段；错误紧随对应输入。
            </CardDescription>
          </CardHeader>
          <CardContent class="space-y-6 px-6 pb-6">
            <div class="grid gap-2">
              <Label :for="normalId" class="text-sm leading-6">默认 · 文献题名</Label>
              <Input :id="normalId" v-model="normalValue" class="h-10 px-4" :aria-describedby="`${normalId}-help`" />
              <p :id="`${normalId}-help`" class="text-xs leading-6 text-muted-foreground">使用资料原有题名；较长内容可在输入框内横向查看。</p>
            </div>
            <form class="space-y-4" novalidate @submit.prevent="validateRequired">
              <div class="grid gap-2">
                <Label :for="requiredId" class="text-sm leading-6">校验示例 · 题名（必填）</Label>
                <Input
                  :id="requiredId"
                  :model-value="requiredValue"
                  class="h-10 px-4"
                  placeholder="填写题名后验证"
                  aria-required="true"
                  :aria-invalid="Boolean(fieldError)"
                  :aria-describedby="fieldError ? `${requiredId}-error` : `${requiredId}-help`"
                  @update:model-value="updateRequired"
                />
                <p v-if="fieldError" :id="`${requiredId}-error`" class="flex items-start gap-2 text-xs leading-6 text-destructive" role="alert">
                  <CircleX class="mt-2 size-4 shrink-0" aria-hidden="true" />
                  {{ fieldError }}
                </p>
                <p v-else :id="`${requiredId}-help`" class="text-xs leading-6 text-muted-foreground">校验只检查本页必填内容，不写入资料库。</p>
              </div>
              <div class="flex flex-wrap items-start gap-4">
                <Button type="submit" variant="outline" class="h-10 px-4">验证必填内容</Button>
                <p v-if="validationMessage" class="min-w-0 flex-1 basis-48 break-words text-xs leading-6 text-success" role="status" aria-live="polite">
                  {{ validationMessage }}
                </p>
              </div>
            </form>
            <div class="grid gap-2">
              <Label :for="disabledId" class="text-sm leading-6">禁用 · 资料编号</Label>
              <Input :id="disabledId" class="h-10 px-4" model-value="SYN-001 · 由系统生成" disabled :aria-describedby="`${disabledId}-help`" />
              <p :id="`${disabledId}-help`" class="text-xs leading-6 text-muted-foreground">此字段由系统生成，当前表单不可修改。</p>
            </div>
          </CardContent>
        </Card>

        <div class="grid min-w-0 gap-6">
          <Card class="min-w-0 gap-0 py-0 shadow-none">
            <CardHeader class="gap-2 p-6">
              <CardTitle class="text-base leading-6 font-semibold">语义状态</CardTitle>
              <CardDescription class="text-sm leading-6">
                固定 token 配合文字与图标表达含义，保存与成功、未确认与失败分别呈现。
              </CardDescription>
            </CardHeader>
            <CardContent class="space-y-4 px-6 pb-6">
              <div class="flex flex-wrap items-center gap-2">
                <Badge variant="outline" class="h-6 gap-2 border-border bg-muted px-2 py-0 text-muted-foreground">
                  <CircleDashed class="size-4" aria-hidden="true" />
                  未开始
                </Badge>
                <Badge variant="outline" class="h-6 gap-2 border-info bg-info-soft px-2 py-0 text-info">
                  <Info class="size-4" aria-hidden="true" />
                  进行中
                </Badge>
                <Badge variant="outline" class="h-6 gap-2 border-success bg-success-soft px-2 py-0 text-success">
                  <CircleCheck class="size-4" aria-hidden="true" />
                  成功
                </Badge>
                <Badge variant="outline" class="h-6 gap-2 border-warning bg-warning-soft px-2 py-0 text-warning">
                  <CircleHelp class="size-4" aria-hidden="true" />
                  尚未确认
                </Badge>
                <Badge variant="outline" class="h-6 gap-2 border-destructive bg-destructive-soft px-2 py-0 text-destructive">
                  <CircleX class="size-4" aria-hidden="true" />
                  明确失败
                </Badge>
              </div>
              <p class="text-xs leading-6 text-muted-foreground">这里展示样式；具体状态名称及转换须依照业务与模型约定。</p>
            </CardContent>
          </Card>

          <Card class="min-w-0 gap-0 py-0 shadow-none">
            <CardHeader class="gap-2 p-6">
              <div class="flex items-start justify-between gap-4">
                <div class="min-w-0 space-y-2">
                  <CardTitle class="text-base leading-6 font-semibold">提示与可访问名称</CardTitle>
                  <CardDescription class="text-sm leading-6">图标按钮同时提供可访问名称与 Tooltip。</CardDescription>
                </div>
                <Tooltip>
                  <TooltipTrigger as-child>
                    <Button type="button" variant="ghost" class="size-10 shrink-0 p-0" aria-label="查看辅助提示示例说明" @click="demonstrate('辅助提示')">
                      <CircleHelp class="size-4" aria-hidden="true" />
                    </Button>
                  </TooltipTrigger>
                  <TooltipContent class="max-w-64 text-sm leading-6">辅助提示补充说明，不承载唯一的错误原因或操作条件。</TooltipContent>
                </Tooltip>
              </div>
            </CardHeader>
            <CardContent class="px-6 pb-6">
              <p class="text-xs leading-6 text-muted-foreground">关键说明保持可见。按 Tab 可聚焦右上角帮助按钮，辅助提示也可通过键盘触达。</p>
            </CardContent>
          </Card>
        </div>
      </div>

      <Card class="min-w-0 gap-0 py-0 shadow-none">
        <CardHeader class="gap-2 p-6">
          <CardTitle class="text-base leading-6 font-semibold">排版与阅读</CardTitle>
          <CardDescription class="text-sm leading-6">界面使用 Sans，史料正文使用 Serif；研究文本保留舒适行距。</CardDescription>
        </CardHeader>
        <CardContent class="grid min-w-0 grid-cols-1 gap-8 px-6 pb-6 @min-[880px]/components:grid-cols-2">
          <div class="min-w-0 space-y-6">
            <div class="space-y-2">
              <p class="text-xs leading-6 text-muted-foreground">页面标题 · 24 / 32px · 600</p>
              <p class="font-sans text-2xl leading-8 font-semibold">全目与检索</p>
            </div>
            <div class="space-y-2">
              <p class="text-xs leading-6 text-muted-foreground">分区标题 · 16 / 24px · 600</p>
              <p class="font-sans text-base leading-6 font-semibold">文献目录</p>
            </div>
            <div class="space-y-2">
              <p class="font-sans text-sm leading-6">界面正文 14 / 24px。用明确动词说明操作，信息按用途聚合。</p>
              <p class="text-xs leading-6 text-muted-foreground">辅助信息 12 / 24px · 共 <span class="tabular-nums">6</span> 部合成文献</p>
            </div>
          </div>
          <div class="min-w-0 space-y-4">
            <p class="text-xs leading-6 text-muted-foreground">史料正文 · 18 / 32px · Serif</p>
            <article class="space-y-6 font-serif text-lg leading-8">
              <p>沪上为南北货物汇集之区。欲考商埠之盛衰，当合货价、运费与各业交易情形而观之。</p>
              <p>本年<mark class="rounded-sm bg-highlight text-highlight-foreground">商会</mark>所陈各项意见，以改良码头、疏浚河道为先。</p>
            </article>
            <p class="text-xs leading-6 text-muted-foreground">合成正文。黄色仅标记搜索命中，状态提示使用相应状态 token。</p>
          </div>
        </CardContent>
      </Card>

      <Card class="min-w-0 gap-0 py-0 shadow-none">
        <CardHeader class="gap-2 p-6">
          <CardTitle class="text-base leading-6 font-semibold">8px 间距系统</CardTitle>
          <CardDescription class="text-sm leading-6">布局留白采用 8px 的整数倍；下列四档覆盖常见页面组合。</CardDescription>
        </CardHeader>
        <CardContent class="px-6 pb-6">
          <dl class="grid grid-cols-1 gap-6 @min-[560px]/components:grid-cols-2 @min-[1040px]/components:grid-cols-4">
            <div class="space-y-2">
              <dt class="text-2xl leading-8 font-semibold tabular-nums">8 px</dt>
              <dd class="text-sm leading-6">图标与文字、标签与控件</dd>
              <dd class="font-mono text-xs leading-6 text-muted-foreground">gap-2</dd>
            </div>
            <div class="space-y-2">
              <dt class="text-2xl leading-8 font-semibold tabular-nums">16 px</dt>
              <dd class="text-sm leading-6">相邻字段、工具栏操作组</dd>
              <dd class="font-mono text-xs leading-6 text-muted-foreground">gap-4</dd>
            </div>
            <div class="space-y-2">
              <dt class="text-2xl leading-8 font-semibold tabular-nums">24 px</dt>
              <dd class="text-sm leading-6">页面与卡片内边距、分区间隔</dd>
              <dd class="font-mono text-xs leading-6 text-muted-foreground">p-6 · gap-6</dd>
            </div>
            <div class="space-y-2">
              <dt class="text-2xl leading-8 font-semibold tabular-nums">32 px</dt>
              <dd class="text-sm leading-6">阅读与管理区等大区块分隔</dd>
              <dd class="font-mono text-xs leading-6 text-muted-foreground">gap-8</dd>
            </div>
          </dl>
        </CardContent>
      </Card>
    </section>
  </TooltipProvider>
</template>
