<script setup lang="ts">
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { proposedBatches, replacementEntries } from './replacement-catalogue'
</script>

<template>
  <section class="@container/plan min-w-0 space-y-6" aria-label="尚未执行的组件替换方案">
    <Card>
      <CardHeader>
        <div class="flex flex-wrap items-center justify-between gap-4">
          <CardTitle>替换范围与保留边界</CardTitle>
          <Badge variant="outline" class="border-warning bg-warning-soft text-warning">
            仅方案 · 未执行
          </Badge>
        </div>
        <CardDescription>
          本轮交付组件规范、可操作控件和替换后的外观。正式页面替换等待你审阅后另行确定。
        </CardDescription>
      </CardHeader>
      <CardContent class="grid gap-4 @min-[880px]/plan:grid-cols-3">
        <div class="space-y-2">
          <p class="font-medium">拟统一</p>
          <p class="text-sm text-muted-foreground">基础组件、状态外观、间距、控件尺寸与焦点。</p>
        </div>
        <div class="space-y-2">
          <p class="font-medium">继续保留</p>
          <p class="text-sm text-muted-foreground">
            页面结构、导航、业务规则、数据接口、任务及阅读状态。
          </p>
        </div>
        <div class="space-y-2">
          <p class="font-medium">暂缓整页设计</p>
          <p class="text-sm text-muted-foreground">
            全目与检索、导入与任务的完整布局和复杂工作区设计。
          </p>
        </div>
      </CardContent>
    </Card>

    <Card>
      <CardHeader>
        <CardTitle>组件替换清单</CardTitle>
        <CardDescription>以下风险等级用于安排审阅顺序，所有正式页面替换均未执行。</CardDescription>
      </CardHeader>
      <CardContent class="px-0">
        <Table class="min-w-[880px]">
          <TableHeader>
            <TableRow>
              <TableHead class="w-56">现有控件</TableHead>
              <TableHead class="w-64">拟采用 shadcn 组合</TableHead>
              <TableHead class="w-24">批次 / 风险</TableHead>
              <TableHead>必须保留</TableHead>
              <TableHead class="w-24">状态</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            <TableRow v-for="item in replacementEntries" :key="item.id">
              <TableCell class="whitespace-normal font-medium">{{ item.current }}</TableCell>
              <TableCell class="whitespace-normal text-muted-foreground">
                {{ item.target }}
              </TableCell>
              <TableCell>{{ item.batch }} / {{ item.risk }}</TableCell>
              <TableCell class="whitespace-normal text-muted-foreground">
                {{ item.preserve }}
              </TableCell>
              <TableCell><Badge variant="outline">未执行</Badge></TableCell>
            </TableRow>
          </TableBody>
        </Table>
      </CardContent>
    </Card>

    <div class="grid gap-4 @min-[880px]/plan:grid-cols-2">
      <Card v-for="batch in proposedBatches" :key="batch.number">
        <CardHeader>
          <div class="flex items-center gap-2">
            <Badge variant="outline">建议批次 {{ batch.number }}</Badge>
            <CardTitle>{{ batch.title }}</CardTitle>
          </div>
        </CardHeader>
        <CardContent>
          <p class="text-muted-foreground">{{ batch.text }}</p>
        </CardContent>
      </Card>
    </div>
  </section>
</template>
