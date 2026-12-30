<script setup lang="ts">
import { onMounted } from 'vue'
import { AlertCircle, ChevronRight, Clock3, Database, FolderOpen, FolderPlus, Plus, RotateCw, X } from '@lucide/vue'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardFooter, CardHeader } from '@/components/ui/card'
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from '@/components/ui/empty'
import { Skeleton } from '@/components/ui/skeleton'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import LibraryMaintenance from '../components/LibraryMaintenance.vue'
import { useLibraryStore } from '../stores/library'

const library = useLibraryStore()
onMounted(() => void library.loadRecent())
</script>

<template>
  <div class="library-welcome import-modern grid min-w-0 gap-6 text-sm leading-6">
    <div class="welcome-card-grid grid gap-4">
      <Card class="welcome-action-card" role="region" aria-labelledby="welcome-create">
        <CardHeader>
          <h2 id="welcome-create" class="flex items-center gap-2 text-base font-semibold leading-6">
            <FolderPlus class="size-6 text-primary" aria-hidden="true" />新建资料库
          </h2>
          <p class="text-muted-foreground">选择保存位置，输入库名。新库会放在独立目录中，不会覆盖已有文件。</p>
        </CardHeader>
        <CardFooter class="mt-auto">
          <Button type="button" :disabled="library.switchBlocked" @click="library.choose('create')">
            <Plus class="size-4" aria-hidden="true" />新建资料库
          </Button>
        </CardFooter>
      </Card>
      <Card class="welcome-action-card" role="region" aria-labelledby="welcome-open">
        <CardHeader>
          <h2 id="welcome-open" class="flex items-center gap-2 text-base font-semibold leading-6">
            <FolderOpen class="size-6 text-primary" aria-hidden="true" />打开资料库
          </h2>
          <p class="text-muted-foreground">选择已有资料库目录。打开时会检查数据库，需要升级时会先请你确认。</p>
        </CardHeader>
        <CardFooter class="mt-auto">
          <Button type="button" variant="outline" :disabled="library.switchBlocked" @click="library.choose('open')">
            <FolderOpen class="size-4" aria-hidden="true" />打开已有库
          </Button>
        </CardFooter>
      </Card>
    </div>
    <LibraryMaintenance welcome />
    <p v-if="library.maintenanceSummary" class="wrap-anywhere" role="status">{{ library.maintenanceSummary }}</p>
    <p v-if="library.active" role="status" class="text-warning">任务进行中，结束后可以新建或打开资料库。</p>
    <p v-else-if="library.choosing" role="status" class="text-muted-foreground">正在处理资料库请求…</p>
    <Alert v-if="library.error && !library.createParent" variant="destructive">
      <AlertCircle aria-hidden="true" /><AlertDescription class="text-sm">{{ library.error }}</AlertDescription>
    </Alert>
    <Alert v-for="warning in library.value.warnings" :key="warning">
      <AlertCircle aria-hidden="true" /><AlertDescription class="text-sm">{{ warning }}</AlertDescription>
    </Alert>
    <Card class="recent-libraries gap-4" role="region" aria-labelledby="recent-heading">
      <CardHeader class="flex flex-wrap items-center justify-between gap-2">
        <h2 id="recent-heading" class="flex items-center gap-2 text-base font-semibold leading-6">
          <Clock3 class="size-6 text-muted-foreground" aria-hidden="true" />最近使用
        </h2>
        <span v-if="library.recent.length" class="text-xs text-muted-foreground">移除记录会保留资料库和原件</span>
      </CardHeader>
      <CardContent :aria-busy="library.loadingRecent">
        <Alert v-if="library.recentError" variant="destructive" class="mb-4">
          <AlertCircle aria-hidden="true" />
          <AlertDescription class="grid justify-items-start gap-2 text-sm">
            {{ library.recentError }}
            <Button variant="outline" size="sm" :disabled="library.loadingRecent" @click="library.loadRecent">
              <RotateCw class="size-4" aria-hidden="true" />重新读取
            </Button>
          </AlertDescription>
        </Alert>
        <div v-if="library.loadingRecent && !library.recent.length" class="grid gap-2" role="status">
          <span class="text-muted-foreground">正在读取最近记录…</span>
          <Skeleton class="h-12 w-full" />
        </div>
        <Empty v-else-if="!library.recent.length && !library.recentError" class="bg-muted p-4 md:p-6">
          <EmptyHeader>
            <EmptyTitle>还没有资料库记录</EmptyTitle>
            <EmptyDescription>新建或打开资料库后，可以在这里快速返回。</EmptyDescription>
          </EmptyHeader>
        </Empty>
        <TooltipProvider v-else>
          <div v-for="item in library.recent" :key="item.id" class="recent-library-row flex min-w-0 items-center gap-2 border-t py-2 last:pb-0">
            <Button type="button" variant="ghost" class="recent-library h-auto min-w-0 flex-1 shrink justify-start gap-4 whitespace-normal p-2 text-left disabled:opacity-100"
              :aria-label="`打开 ${item.name}`" :disabled="library.switchBlocked || item.available === false || !!library.forgetting"
              @click="library.openRecent(item.id)">
              <Database class="size-4 text-muted-foreground" aria-hidden="true" />
              <span class="grid min-w-0 flex-1">
                <span class="font-medium">{{ item.name }}</span>
                <span class="recent-path text-xs font-normal text-muted-foreground">{{ item.displayPath }}</span>
                <span v-if="item.available === false" class="flex items-start gap-2 text-xs font-normal text-warning">
                  <AlertCircle class="size-4 self-center" aria-hidden="true" />
                  <span>{{ item.unavailableReason || '路径已失效' }}</span>
                </span>
              </span>
              <ChevronRight v-if="item.available !== false" class="size-4 text-muted-foreground" aria-hidden="true" />
            </Button>
            <Tooltip>
              <TooltipTrigger as-child>
                <Button type="button" size="icon-sm" variant="ghost" class="forget-recent text-muted-foreground"
                  :aria-label="`移除最近记录 ${item.name}`" :disabled="!!library.forgetting || library.loadingRecent || library.choosing"
                  @click="library.forgetRecent(item.id)">
                  <X class="size-4" aria-hidden="true" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>只移除记录，保留资料库和原件</TooltipContent>
            </Tooltip>
          </div>
        </TooltipProvider>
      </CardContent>
    </Card>
    <p v-if="library.recent.some(item => item.available === false)" class="text-muted-foreground">
      资料库已移动时，请用“打开已有库”重新选择目录。
    </p>
  </div>
</template>

<style scoped>
.library-welcome { overflow-wrap: anywhere; }
.welcome-card-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
@container main-area (width < 640px) {
  .welcome-card-grid { grid-template-columns: minmax(0, 1fr); }
}
</style>
