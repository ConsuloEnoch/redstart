<script setup lang="ts">
import { onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { Button } from './ui/button'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from './ui/collapsible'
import type { TaskFailures } from '../../electron/contracts'

const props = defineProps<{ generation: string; submissionId: string; number: number; count: number }>()
const api = window.shiliao?.tasks.failures
const open = ref(false)
const loading = ref(false)
const page = shallowRef<TaskFailures>()
const error = ref('')
let ticket = 0

async function load(offset = 0) {
  if (!api) return
  const serial = ++ticket
  loading.value = true
  error.value = ''
  try {
    const result = await api(props.generation, props.submissionId, offset)
    if (serial !== ticket || !open.value) return
    if (result.generation !== props.generation || result.submission_id !== props.submissionId || result.offset !== offset) {
      throw new Error('批次已变化，请重新核对。')
    }
    if (offset && !result.rows.length) return await load()
    page.value = result
  } catch (exc) {
    if (serial === ticket) error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (serial === ticket) loading.value = false
  }
}
watch(open, show => {
  ticket++
  page.value = undefined
  loading.value = false
  error.value = ''
  if (show) void load()
})
watch(() => [props.submissionId, props.generation, props.count], () => {
  if (open.value) void load()
})
onBeforeUnmount(() => { ticket++ })
</script>

<template>
  <Collapsible v-if="api && count" v-model:open="open" class="grid min-w-0 gap-2">
    <CollapsibleTrigger as-child>
      <Button type="button" size="sm" variant="outline" class="w-fit" :aria-label="'批次 #' + number + ' 失败清单'">
        {{ open ? '收起失败清单' : '查看失败清单' }} · {{ count }} 篇
      </Button>
    </CollapsibleTrigger>
    <CollapsibleContent class="grid min-w-0 gap-2 rounded-md bg-muted p-4 text-sm leading-6">
      <p class="text-xs text-muted-foreground">按最新一次任务列出失败和部分完成记录。可在任务历史按作业编号查看诊断并继续。</p>
      <p v-if="loading" role="status">正在读取失败记录…</p>
      <p v-if="error" class="text-destructive" role="alert">{{ error }}</p>
      <template v-if="page">
        <p v-if="!page.rows.length">这批任务已没有待处理的失败记录。</p>
        <div
          v-for="(item, index) in page.rows"
          :key="index"
          class="grid min-w-0 gap-2 border-t border-border pt-2 wrap-anywhere"
        >
          <p class="font-medium">
            作业 #{{ item.job_id }} · {{ item.title }} · {{ item.stage }}
            <span v-if="item.page_no"> · 文献第 {{ item.page_no }} 页</span>
          </p>
          <p>{{ item.reason }}</p>
        </div>
      </template>
      <div class="flex flex-wrap items-center gap-2">
        <template v-if="page?.rows.length">
          <span class="mr-auto tabular-nums">{{ page.offset + 1 }}–{{ page.offset + page.rows.length }} / {{ page.total }} 条</span>
          <Button v-if="page.offset" type="button" variant="outline" size="sm" :disabled="loading" @click="load(page.offset - 10)">上一页记录</Button>
          <Button v-if="page.offset + page.rows.length < page.total" type="button" variant="outline" size="sm" :disabled="loading" @click="load(page.offset + page.rows.length)">下一页记录</Button>
        </template>
        <Button type="button" variant="outline" size="sm" :disabled="loading" @click="load(page?.offset)">刷新清单</Button>
      </div>
    </CollapsibleContent>
  </Collapsible>
</template>
