<script setup lang="ts">
import { Archive, FolderInput, History, RefreshCw } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Card } from '@/components/ui/card'
import { Progress } from '@/components/ui/progress'
import ImportWorkbench from '../components/ImportWorkbench.vue'
import TaskHistoryView from './TaskHistoryView.vue'
import { useDocumentManagementStore } from '../stores/documentManagement'
import { useLibraryStore } from '../stores/library'
import { taskStateLabels } from '../domain/taskState'
import type { TaskSnapshot } from '../../electron/contracts'

const library = useLibraryStore()
const management = useDocumentManagementStore()
defineProps<{ task: TaskSnapshot; connected: boolean; error: string }>()
defineEmits<{ task: [op: 'start' | 'cancel']; panel: []; snapshot: [TaskSnapshot] }>()
</script>
<template>
  <header class="management-header import-modern">
    <h1>{{ management.page === 'history' ? '任务历史' : '导入文献' }}</h1>
    <nav class="management-tabs flex max-w-full flex-wrap gap-2" aria-label="文献管理子页">
      <Button
        v-for="item in ['import', 'history'] as const"
        :key="item"
        type="button"
        size="sm"
        variant="ghost"
        :class="{ 'bg-accent text-accent-foreground': management.page === item }"
        :aria-current="management.page === item ? 'page' : undefined"
        @click="management.page = item"
        >{{ item === 'import' ? '导入文献' : '任务历史' }}</Button
      >
    </nav>
  </header>
  <TaskHistoryView
    v-if="library.ready && management.page === 'history'"
    :task="task"
    :connected="connected"
    @snapshot="$emit('snapshot', $event)"
  />
  <ImportWorkbench
    v-else-if="library.ready"
    :task="task"
    :connected="connected"
    @snapshot="$emit('snapshot', $event)"
    @panel="$emit('panel')"
  />
  <section v-else class="demo-management import-modern grid min-w-0 gap-4 text-sm leading-6">
    <Card v-if="management.page === 'import'" class="gap-4 p-6">
      <h2 class="flex items-center gap-2 text-base font-semibold">
        <FolderInput class="size-6" aria-hidden="true" />合成演示模式
      </h2>
      <p class="text-muted-foreground">这里只运行交互样例。请在桌面端新建或打开资料库，再导入文件和目录。</p>
      <div class="flex flex-wrap gap-2">
        <Button type="button" disabled>选择文件…</Button>
        <Button variant="outline" disabled>选择目录…</Button>
      </div>
    </Card>
    <Card v-if="management.page === 'import'" class="task-card gap-4 p-6">
      <header class="flex flex-wrap items-center justify-between gap-2">
        <h2 class="flex items-center gap-2 text-base font-semibold">
          <Archive class="size-6" aria-hidden="true" />合成后台任务
        </h2>
        <Badge variant="secondary">{{ taskStateLabels[task.state] }}</Badge>
      </header>
      <p role="status" class="wrap-anywhere">{{ task.message }}</p>
      <Progress
        v-if="task.state !== 'idle'"
        aria-label="合成任务进度"
        :model-value="task.total ? (task.completed / task.total) * 100 : null"
      />
      <p v-if="task.state !== 'idle'" class="text-xs text-muted-foreground tabular-nums">
        {{ task.completed }} / {{ task.total || '待确定' }}
      </p>
      <div class="flex flex-wrap gap-2">
        <Button
          :disabled="!connected || ['running', 'stopping'].includes(task.state)"
          @click="$emit('task', 'start')"
        >
          <RefreshCw class="size-4" aria-hidden="true" />启动合成任务
        </Button>
        <Button variant="outline" :disabled="task.state !== 'running'" @click="$emit('task', 'cancel')"
          >停止</Button
        >
        <Button variant="outline" @click="$emit('panel')">打开任务进程</Button>
      </div>
      <p v-if="error" role="alert" class="wrap-anywhere text-destructive">{{ error }}</p>
      <p class="text-xs text-muted-foreground">
        {{ connected ? '合成任务不执行 OCR、文件复制或数据库写入。' : '请在桌面端连接宿主后启动合成任务。' }}
      </p>
    </Card>
    <Card v-else class="col-span-full gap-4 p-6">
      <h2 class="flex items-center gap-2 text-base font-semibold">
        <History class="size-6" aria-hidden="true" />历史记录
      </h2>
      <p class="text-muted-foreground">以下为合成记录。打开资料库后可查看真实任务。</p>
      <div
        v-for="row in [
          { id: '003', status: '已完成', done: 60 },
          { id: '002', status: '部分完成', done: 54 },
          { id: '001', status: '已取消', done: 24 },
        ]"
        :key="row.id"
        class="flex min-h-12 flex-wrap items-center gap-4 border-t py-2"
      >
        <Badge variant="outline">{{ row.status }}</Badge>
        <span>演示任务 #{{ row.id }}</span
        ><span class="ml-auto tabular-nums">{{ row.done }} / 60 页</span>
      </div>
    </Card>
  </section>
</template>

<style scoped>
.demo-management {
  grid-template-columns: repeat(auto-fit, minmax(min(320px, 100%), 1fr));
  align-items: start;
}
@container main-area (width < 640px) {
  .demo-management [data-slot='card'] {
    padding: 16px;
  }
}
</style>
