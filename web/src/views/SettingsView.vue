<script setup lang="ts">
import { ref } from 'vue'
import { AlertCircle, BookMarked, RefreshCw } from '@lucide/vue'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader } from '@/components/ui/card'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Slider } from '@/components/ui/slider'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import ModelServiceSettings from '../components/ModelServiceSettings.vue'
import TaskConcurrencyControl from '../components/TaskConcurrencyControl.vue'
import { useSettingsOverlay } from '../components/useSettingsOverlay'
import { useWorkbenchStore } from '../stores/workbench'
import type { HostState } from '../bridge'
import type { TaskSnapshot, ZoteroBridgeStatus } from '../../electron/contracts'

defineProps<{ host: HostState; warning: string; task: TaskSnapshot }>()
defineEmits<{ snapshot: [TaskSnapshot] }>()
const store = useWorkbenchStore()
const overlay = useSettingsOverlay()
const activeTab = ref<'models' | 'display' | 'tasks' | 'integrations'>('models')
const zoteroAvailable = Boolean(window.shiliao?.zotero)
const zoteroChecking = ref(false)
const zoteroChecked = ref(false)
const zoteroStatus = ref<ZoteroBridgeStatus | null>(null)
const zoteroError = ref('')

async function checkZotero() {
  if (!window.shiliao?.zotero || zoteroChecking.value) return
  zoteroChecking.value = true
  zoteroError.value = ''
  try {
    const envelope = await window.shiliao.zotero.status()
    if (envelope.ok) {
      zoteroStatus.value = envelope.result
    } else {
      zoteroStatus.value = null
      zoteroError.value = envelope.error?.message || '未能读取 Zotero 桥接状态。'
    }
    zoteroChecked.value = true
  } catch (exc) {
    zoteroError.value = exc instanceof Error ? exc.message : String(exc)
    zoteroStatus.value = null
    zoteroChecked.value = true
  } finally {
    zoteroChecking.value = false
  }
}

const zoteroConnected = () => Boolean(zoteroStatus.value?.connected)
</script>

<template>
  <div class="settings-page import-modern grid min-w-0 gap-6 text-sm leading-6">
    <header class="grid min-w-0 gap-2">
      <h1 class="text-2xl leading-8 font-semibold">设置</h1>
      <p class="text-sm text-muted-foreground">管理跨库共用的模型服务、阅读界面、任务并发与外部集成。</p>
    </header>

    <Tabs v-model="activeTab" class="grid min-w-0 gap-4">
      <TabsList class="min-h-10 max-w-full flex-wrap justify-start bg-muted p-0" aria-label="设置分区">
        <TabsTrigger value="models" class="h-10 px-4">模型服务</TabsTrigger>
        <TabsTrigger value="display" class="h-10 px-4">阅读与界面</TabsTrigger>
        <TabsTrigger value="tasks" class="h-10 px-4">任务与并发</TabsTrigger>
        <TabsTrigger value="integrations" class="h-10 px-4">外部集成</TabsTrigger>
      </TabsList>

      <TabsContent value="models" force-mount class="grid min-w-0 gap-4 data-[state=inactive]:hidden">
        <ModelServiceSettings :task="task" :connected="host.connected" @snapshot="$emit('snapshot', $event)" />
      </TabsContent>

      <TabsContent value="display" force-mount class="grid min-w-0 gap-4 data-[state=inactive]:hidden">
        <div class="settings-grid grid min-w-0 items-start gap-4">
          <Card class="gap-4">
            <CardHeader class="gap-2">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <h2 class="text-base font-semibold">阅读正文字号</h2>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  :disabled="store.preferences.readerFontSize === 18"
                  @click="store.preferences.readerFontSize = 18"
                >恢复默认 18px</Button>
              </div>
              <p class="text-muted-foreground">仅调整史料正文阅读区的字体大小，不影响表格和工具栏。</p>
            </CardHeader>
            <CardContent class="grid gap-4">
              <div class="flex items-center justify-between gap-4 tabular-nums">
                <span class="text-sm font-medium">当前字号</span>
                <Badge variant="secondary" class="h-6 px-2 py-0">{{ store.preferences.readerFontSize }} px</Badge>
              </div>
              <Slider
                aria-label="正文字号"
                :min="14"
                :max="28"
                :step="1"
                :model-value="[store.preferences.readerFontSize]"
                @update:model-value="values => { if (values?.length) store.preferences.readerFontSize = values[0]! }"
              />
              <div class="rounded-md border border-border bg-muted p-4">
                <p
                  class="m-0 font-serif text-foreground"
                  :style="{ fontSize: store.preferences.readerFontSize + 'px', lineHeight: '1.8' }"
                >
                  历史现在、过去、将来都是一样的，就是我们称之为活历史的是合乎理想的当代史。
                </p>
              </div>
            </CardContent>
          </Card>

          <Card class="gap-4">
            <CardHeader class="gap-2">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <h2 class="text-base font-semibold">检索结果显示</h2>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  :disabled="store.preferences.resultFontSize === 14 && store.preferences.resultLineSpacing === 170"
                  @click="Object.assign(store.preferences, { resultFontSize: 14, resultLineSpacing: 170 })"
                >恢复默认</Button>
              </div>
              <p class="text-muted-foreground">调整全目列表和向量检索片段，阅读正文保持独立。</p>
            </CardHeader>
            <CardContent class="grid gap-4">
              <div class="grid gap-2">
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <span class="font-medium">检索结果字号</span>
                  <Badge variant="secondary" class="h-6 px-2 py-0 tabular-nums">{{ store.preferences.resultFontSize }} px</Badge>
                </div>
                <Slider
                  aria-label="检索结果字号"
                  :min="12"
                  :max="22"
                  :step="1"
                  :model-value="[store.preferences.resultFontSize ?? 14]"
                  @update:model-value="values => { if (values?.length) store.preferences.resultFontSize = values[0]! }"
                />
              </div>
              <div class="grid gap-2">
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <span class="font-medium">检索结果行距</span>
                  <Badge variant="secondary" class="h-6 px-2 py-0 tabular-nums">
                    {{ ((store.preferences.resultLineSpacing ?? 170) / 100).toFixed(1) }} 倍
                  </Badge>
                </div>
                <Slider
                  aria-label="检索结果行距"
                  :min="130"
                  :max="240"
                  :step="10"
                  :model-value="[store.preferences.resultLineSpacing ?? 170]"
                  @update:model-value="values => { if (values?.length) store.preferences.resultLineSpacing = values[0]! }"
                />
              </div>
              <div class="grid gap-2 rounded-md border border-border bg-muted p-4" :style="store.resultTextStyle">
                <strong class="font-medium">各埠商情与航运月报</strong>
                <p class="m-0">沿江各埠的商会来函，记载了本月<mark class="bg-search-hit text-search-hit-foreground">航运</mark>班次、货价及各地码头的收发情况。</p>
              </div>
            </CardContent>
          </Card>

          <Card class="gap-4">
            <CardHeader class="gap-2">
              <h2 class="text-base font-semibold">全目分页</h2>
              <p class="text-muted-foreground">调整全目每页显示的文献数量，不影响入库任务的分页。</p>
            </CardHeader>
            <CardContent class="grid gap-4">
              <label class="grid min-w-0 gap-2">
                每页文献
                <Select
                  :model-value="store.pageSize"
                  :disabled="store.loading"
                  @update:model-value="store.setPageSize(Number($event) as 20 | 50 | 100)"
                  @update:open="overlay('settings-page-size', $event)"
                >
                  <SelectTrigger class="w-full" aria-label="每页文献"><SelectValue /></SelectTrigger>
                  <SelectContent class="import-modern">
                    <SelectItem v-for="size in [20, 50, 100]" :key="size" :value="size">{{ size }}</SelectItem>
                  </SelectContent>
                </Select>
              </label>
              <div v-if="store.pageSizeError" role="alert" class="grid min-w-0 justify-items-start gap-2 text-sm text-destructive">
                <span class="wrap-anywhere">{{ store.pageSizeError }}</span>
                <Button size="sm" variant="outline" @click="store.retryPageSize">重试更改每页条数</Button>
              </div>
              <Alert v-if="warning" variant="destructive">
                <AlertCircle aria-hidden="true" /><AlertDescription>{{ warning }}</AlertDescription>
              </Alert>
            </CardContent>
          </Card>
        </div>
      </TabsContent>

      <TabsContent value="tasks" force-mount class="grid min-w-0 gap-4 data-[state=inactive]:hidden">
        <Card class="gap-4">
          <CardHeader class="gap-2">
            <h2 class="text-base font-semibold">文献处理并发</h2>
            <p class="text-muted-foreground">控制同时处理的文献数量，跨资料库共用。与文献管理任务工具栏保持同步。</p>
          </CardHeader>
          <CardContent class="grid gap-4">
            <TaskConcurrencyControl v-if="host.connected" />
            <p v-else class="text-sm text-muted-foreground">连接桌面服务后可调整任务并发。</p>
            <p class="text-xs text-muted-foreground">降低并发不会打断已经开始处理的文献；自动模式会按 CPU 与可用内存保守评估上限（1–4 篇）。</p>
          </CardContent>
        </Card>
      </TabsContent>

      <TabsContent value="integrations" force-mount class="grid min-w-0 gap-4 data-[state=inactive]:hidden">
        <div class="settings-grid grid min-w-0 items-start gap-4">
          <Card class="gap-4">
            <CardHeader class="gap-2">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <h2 class="flex items-center gap-2 text-base font-semibold">
                  <BookMarked class="size-6 shrink-0 text-muted-foreground" aria-hidden="true" />Zotero 桥接
                </h2>
                <Badge
                  v-if="zoteroChecked"
                  variant="outline"
                  class="h-6 px-2 py-0"
                  :class="zoteroConnected() ? 'border-success/30 bg-success-soft text-success' : 'border-warning/30 bg-warning-soft text-warning'"
                >{{ zoteroConnected() ? '已连接' : '未连接' }}</Badge>
              </div>
              <p class="text-muted-foreground">手动检查本机 Zotero 与「水渠桥接」加载项（0.1.2）的连接状态。</p>
            </CardHeader>
            <CardContent class="grid gap-4">
              <div class="flex flex-wrap items-center gap-2">
                <Button type="button" variant="outline" :disabled="!zoteroAvailable || zoteroChecking" @click="checkZotero">
                  <RefreshCw class="size-4" aria-hidden="true" />{{ zoteroChecking ? '正在检查…' : '检查连接' }}
                </Button>
                <span v-if="!zoteroAvailable" class="text-xs text-muted-foreground">当前预览环境未接入 Zotero 宿主接口。</span>
              </div>
              <Alert v-if="zoteroError" variant="destructive">
                <AlertCircle aria-hidden="true" /><AlertDescription>{{ zoteroError }}</AlertDescription>
              </Alert>
              <dl v-else-if="zoteroChecked && zoteroStatus" class="m-0 grid grid-cols-[auto_minmax(0,1fr)] gap-2 text-xs leading-6">
                <dt class="text-muted-foreground">连接状态</dt>
                <dd class="m-0">{{ zoteroConnected() ? '桥接已就绪' : zoteroStatus.error || '未检测到运行中的桥接插件' }}</dd>
                <template v-if="zoteroStatus.pluginVersion">
                  <dt class="text-muted-foreground">插件版本</dt>
                  <dd class="m-0 tabular-nums">{{ zoteroStatus.pluginVersion }}</dd>
                </template>
                <template v-if="zoteroStatus.zoteroVersion">
                  <dt class="text-muted-foreground">Zotero 版本</dt>
                  <dd class="m-0 tabular-nums">{{ zoteroStatus.zoteroVersion }}</dd>
                </template>
                <template v-if="Array.isArray(zoteroStatus.libraries)">
                  <dt class="text-muted-foreground">可见文库</dt>
                  <dd class="m-0 tabular-nums">{{ zoteroStatus.libraries.length }} 个</dd>
                </template>
              </dl>
            </CardContent>
          </Card>
        </div>
      </TabsContent>
    </Tabs>
  </div>
</template>

<style scoped>
.settings-grid { grid-template-columns: minmax(0, 1fr); overflow-wrap: anywhere; }
@container main-area (min-width: 720px) {
  .settings-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container main-area (max-width: 639px) {
  .settings-page [data-slot='card'] { padding: 16px; }
}
</style>
