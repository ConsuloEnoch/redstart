<script setup lang="ts">
import { computed, defineAsyncComponent, inject } from 'vue'
import { AlertCircle, ChevronDown, Database, DatabaseBackup, FolderOpen, Plus, ShieldCheck, X } from '@lucide/vue'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader } from '@/components/ui/card'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import CatalogueTools from '../components/CatalogueTools.vue'
import LibraryMaintenance from '../components/LibraryMaintenance.vue'
import LibraryUpgradeProgress from '../components/LibraryUpgradeProgress.vue'
import { useLibraryStore } from '../stores/library'
import { hostPanelContext } from '../hostContext'

const library = useLibraryStore()
const CatalogueExchange = defineAsyncComponent(() => import('../components/CatalogueExchange.vue'))
const ArchiveCatalogue = defineAsyncComponent(() => import('../components/ArchiveCatalogue.vue'))
const nativeMaintenance = Boolean(window.shiliao?.maintenance)
const nativeCatalogue = Boolean(window.shiliao?.cataloguing)
const warnings = computed(() => library.value.warnings.filter(text =>
  !nativeMaintenance || !library.ready || !library.value.indexWarnings?.includes(text)))
const host = inject(hostPanelContext)
const needsUpgrade = computed(() => library.value.mode === 'needs_upgrade')
const upgrade = computed(() => {
  const task = host?.task.value
  if (task?.kind !== 'upgrade') return null
  if (task.library_generation && task.library_generation !== library.value.generation &&
    task.result?.library?.generation !== library.value.generation) return null
  return task
})
const upgradeActive = computed(() => upgrade.value && ['pending', 'running', 'stopping'].includes(upgrade.value.state))
const counts = computed(() => [
  { label: '文献', value: library.value.counts.documents },
  { label: '总页数', value: library.value.counts.pages },
  { label: '原件', value: library.value.counts.files },
  { label: '库结构版本', value: library.value.schema_version },
])
const maintenance = [
  {
    title: '库完整性检查', icon: ShieldCheck, toggle: '查看 CLI 检查用法',
    summary: '检查数据库关联、全文索引、原件、向量、未结束任务和最近备份。',
    commands: [['只读检查', 'sk doctor <库>']],
    note: '此处只展示用法，不会运行检查。',
  },
  {
    title: '备份与恢复', icon: DatabaseBackup, toggle: '查看 CLI 备份与恢复用法',
    summary: '创建、验证或恢复完整快照。删除记录前生成的数据库恢复快照不等于完整库备份。',
    commands: [['创建并校验', 'sk backup <库>'], ['验证快照', 'sk backup-verify <快照>'], ['整体恢复', 'sk restore <库> <快照>']],
    note: '恢复会替换当前库内容。已有库先自动备份，恢复失败时回滚。此处只展示用法，不会创建快照或执行恢复。',
  },
]
</script>

<template>
  <TooltipProvider :delay-duration="300">
    <div class="library-management import-modern grid min-w-0 gap-6 text-sm leading-6">
      <header class="flex min-w-0 flex-wrap items-center justify-between gap-4">
        <div class="grid min-w-0 gap-2">
          <h1 class="text-2xl font-semibold leading-8">库管理</h1>
          <p class="text-sm text-muted-foreground">查看当前资料库状态，执行体检备份、编目字段与迁移归档。</p>
        </div>
        <div v-if="!library.demo" class="flex min-w-0 flex-wrap gap-2">
          <Button variant="outline" :disabled="library.switchBlocked" @click="library.choose('create')">
            <Plus class="size-4" aria-hidden="true" />新建资料库
          </Button>
          <Button variant="outline" :disabled="library.switchBlocked" @click="library.choose('open')">
            <FolderOpen class="size-4" aria-hidden="true" />打开已有库
          </Button>
        </div>
      </header>

      <Card class="library-information gap-4" role="region" aria-label="当前资料库">
        <CardHeader class="gap-2">
          <div class="flex min-w-0 flex-wrap items-center gap-2">
            <Database class="size-6 shrink-0 text-primary" aria-hidden="true" />
            <h2 class="min-w-0 break-words text-base font-semibold leading-6">{{ library.value.name }}</h2>
            <Badge v-if="library.demo" variant="secondary" class="h-6 px-2 py-0">演示预览</Badge>
            <Badge v-else-if="needsUpgrade" variant="outline" class="h-6 border-warning/30 bg-warning-soft px-2 py-0 text-warning">待升级</Badge>
            <Badge v-else variant="outline" class="h-6 border-success/30 bg-success-soft px-2 py-0 text-success">已打开</Badge>
          </div>
          <p v-if="library.demo" class="text-muted-foreground">当前使用合成资料。请在桌面端打开资料库，查看真实目录和统计。</p>
          <p v-else class="library-path break-words text-xs text-muted-foreground">{{ library.value.path }}</p>
        </CardHeader>
        <CardContent v-if="!library.demo" class="grid gap-4">
          <dl class="library-counts m-0 grid min-w-0 gap-4 border-t border-border pt-4">
            <div v-for="entry in counts" :key="entry.label" class="grid min-w-0 gap-2">
              <dt class="text-xs text-muted-foreground">{{ entry.label }}</dt>
              <dd class="m-0 text-2xl font-semibold leading-8 tabular-nums">{{ entry.value?.toLocaleString('zh-CN') ?? '—' }}</dd>
            </div>
          </dl>
          <p v-if="library.active" class="text-warning" role="status">当前有未结束的任务，完成或停止后才能切换资料库。</p>
          <p v-else-if="library.choosing" role="status" class="text-muted-foreground">正在处理资料库请求…</p>
        </CardContent>
      </Card>

      <Alert v-if="library.maintenanceSummary" class="border-border bg-muted text-foreground" role="status">
        <div class="flex min-w-0 items-start justify-between gap-4">
          <AlertDescription class="min-w-0 break-words text-sm text-foreground">{{ library.maintenanceSummary }}</AlertDescription>
          <Tooltip>
            <TooltipTrigger as-child>
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                aria-label="关闭维护提示"
                @click="library.maintenanceSummary = ''"
              ><X class="size-4" aria-hidden="true" /></Button>
            </TooltipTrigger>
            <TooltipContent>关闭维护提示</TooltipContent>
          </Tooltip>
        </div>
      </Alert>
      <Alert v-if="library.error && !library.pendingSwitch && !library.createParent" variant="destructive">
        <AlertCircle aria-hidden="true" /><AlertDescription class="text-sm">{{ library.error }}</AlertDescription>
      </Alert>
      <Alert v-for="warning in warnings" :key="warning" class="border-warning/30 bg-warning-soft text-warning">
        <AlertCircle aria-hidden="true" /><AlertDescription class="text-sm text-warning">{{ warning }}</AlertDescription>
      </Alert>

      <section v-if="needsUpgrade || upgrade" class="grid min-w-0 gap-4" aria-label="库结构升级">
        <LibraryUpgradeProgress v-if="upgrade" :key="upgrade.task_id ?? undefined" :task="upgrade" />
        <Alert v-if="needsUpgrade" class="border-warning/30 bg-warning-soft text-warning" :role="upgradeActive ? 'note' : 'alert'">
          <AlertCircle aria-hidden="true" />
          <AlertTitle v-if="!upgradeActive" class="text-base font-semibold">需要升级到库结构版本 {{ library.value.target_schema }}</AlertTitle>
          <AlertDescription class="flex min-w-0 flex-wrap items-center justify-between gap-4 text-sm text-foreground">
            <p v-if="upgradeActive">正在升级到库结构版本 {{ library.value.target_schema }}，请保持应用运行。</p>
            <p v-else>升级前将自动创建并验证完整快照。备份或验证失败会停止升级。</p>
            <Button :disabled="library.switchBlocked || !!upgradeActive" @click="library.upgrade">
              {{ library.upgrading ? '正在提交升级…' : '确认备份并升级' }}
            </Button>
          </AlertDescription>
        </Alert>
      </section>

      <LibraryMaintenance v-if="nativeMaintenance && !library.demo" :has-catalogue="nativeCatalogue && library.ready">
        <template #catalogue>
          <Card class="gap-4">
            <CardHeader class="gap-2">
              <h2 class="text-base font-semibold leading-6">编目字段与目录导出</h2>
              <p class="text-muted-foreground">管理当前资料库的自定义著录字段、新建无原件手工条目，或将目录导出为 CSV。</p>
            </CardHeader>
            <CardContent class="grid gap-4">
              <CatalogueTools v-if="nativeCatalogue && library.ready" manage />
            </CardContent>
          </Card>
          <CatalogueExchange />
          <ArchiveCatalogue />
        </template>
      </LibraryMaintenance>

      <template v-else>
        <Card v-if="nativeCatalogue && library.ready" class="gap-4">
          <CardHeader class="gap-2">
            <h2 class="text-base font-semibold leading-6">编目字段与目录导出</h2>
            <p class="text-muted-foreground">管理当前资料库的自定义著录字段、新建手工条目或导出目录 CSV。</p>
          </CardHeader>
          <CardContent>
            <CatalogueTools manage />
          </CardContent>
        </Card>

        <section class="grid min-w-0 gap-4" aria-labelledby="maintenance-heading">
          <div class="grid gap-2">
            <h2 id="maintenance-heading" class="text-base font-semibold leading-6">资料库维护</h2>
            <p class="text-muted-foreground">当前宿主的完整性检查与完整备份恢复暂未接入桌面端。可以在命令行手动执行。</p>
          </div>
          <div class="library-tools grid items-start gap-4">
            <Card v-for="item in maintenance" :key="item.title" class="library-tool gap-4">
              <CardHeader class="content-start">
                <h3 class="flex items-center gap-2 text-base font-semibold leading-6">
                  <component :is="item.icon" class="size-6 shrink-0 text-muted-foreground" aria-hidden="true" />{{ item.title }}
                </h3>
                <p class="text-muted-foreground">{{ item.summary }}</p>
              </CardHeader>
              <CardContent>
                <Collapsible class="library-cli-help" v-slot="{ open }">
                  <CollapsibleTrigger as-child>
                    <Button type="button" variant="outline" class="h-auto min-h-10 max-w-full whitespace-normal py-0 text-left">
                      <span class="min-w-0">{{ item.toggle }}</span><ChevronDown class="size-4" :class="{ 'rotate-180': open }" aria-hidden="true" />
                    </Button>
                  </CollapsibleTrigger>
                  <CollapsibleContent>
                    <div class="mt-4 grid min-w-0 gap-4 border-t border-border pt-4">
                      <div v-for="[label, command] in item.commands" :key="command" class="grid min-w-0 gap-2">
                        <span class="font-medium">{{ label }}</span>
                        <code class="rounded-md bg-muted p-2 font-mono">{{ command }}</code>
                      </div>
                      <p class="text-muted-foreground">用实际路径替换命令中的占位符。路径含空格时请加引号。</p>
                      <p :class="item.commands.length > 1 ? 'text-warning' : 'text-muted-foreground'">{{ item.note }}</p>
                    </div>
                  </CollapsibleContent>
                </Collapsible>
              </CardContent>
            </Card>
          </div>
          <p class="text-xs text-muted-foreground">源码环境可以用 <code class="font-mono">python -m src.cli</code> 替换 <code class="font-mono">sk</code>。</p>
        </section>
      </template>
    </div>
  </TooltipProvider>
</template>

<style scoped>
.library-management { overflow-wrap: anywhere; grid-template-columns: minmax(0, 1fr); }
.library-tools { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.library-counts { grid-template-columns: repeat(4, minmax(0, 1fr)); }
@container main-area (width >= 720px) {
  .library-tool { display: grid; grid-row: span 2; grid-template-rows: subgrid; align-content: start; }
  .library-tool [data-slot="card-content"] { align-self: start; }
}
@container main-area (width < 720px) {
  .library-tools { grid-template-columns: minmax(0, 1fr); }
}
@container main-area (width < 512px) {
  .library-counts { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container main-area (width < 296px) {
  .library-counts { grid-template-columns: minmax(0, 1fr); }
}
</style>
