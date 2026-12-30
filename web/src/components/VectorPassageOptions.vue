<script setup lang="ts">
import { onBeforeUnmount, onMounted } from 'vue'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { useSettingsOverlay } from './useSettingsOverlay'
import { useModelStore } from '../stores/models'
import { useVectorSearchStore } from '../stores/vectorSearch'

defineProps<{ expanded: boolean; controlsId: string }>()
const vector = useVectorSearchStore()
const models = useModelStore()
const overlay = useSettingsOverlay()
const modes = [{ key: 'exact', title: '精确' }, { key: 'fast', title: '快速' }] as const
const methods = [{ key: 'vector', title: '仅向量' }, { key: 'hybrid', title: '混合' }] as const
const emit = defineEmits<{ settings: [] }>()
onMounted(() => { if (window.shiliao?.modelServices) void models.reload() })
onBeforeUnmount(() => { vector.allowRerank = false })
</script>

<template>
  <div
    v-show="expanded"
    :id="controlsId"
    class="grid min-w-0 gap-2 rounded-md bg-muted/50 p-2 text-sm leading-6"
  >
    <div class="flex min-w-0 flex-wrap items-center gap-4">
      <div class="flex flex-wrap items-center gap-2" role="group" aria-label="向量检索方式">
        <span>检索方式</span>
        <Button
          v-for="mode in modes"
          :key="mode.key"
          type="button"
          variant="outline"
          size="sm"
          :class="{ 'border-primary bg-accent text-accent-foreground': vector.searchMode === mode.key }"
          :aria-pressed="vector.searchMode === mode.key"
          :disabled="vector.searching"
          @click="vector.searchMode = mode.key"
        >
          {{ mode.title }}
        </Button>
      </div>
      <div class="flex flex-wrap items-center gap-2" role="group" aria-label="召回方式">
        <span>召回方式</span>
        <Button
          v-for="method in methods"
          :key="method.key"
          type="button"
          variant="outline"
          size="sm"
          :class="{ 'border-primary bg-accent text-accent-foreground': vector.retrieval === method.key }"
          :aria-pressed="vector.retrieval === method.key"
          :disabled="vector.searching"
          @click="vector.retrieval = method.key"
        >
          {{ method.title }}
        </Button>
      </div>
      <div class="flex min-w-0 flex-wrap items-center gap-2">
        <span>重排服务</span>
        <Select
          :model-value="vector.rerankServiceId || 0"
          :disabled="vector.searching || vector.fulltextOnly"
          @update:model-value="vector.rerankServiceId = $event ? String($event) : ''"
          @update:open="overlay('rerank', $event)"
        >
          <SelectTrigger size="sm" class="w-48 max-w-full" aria-label="重排服务">
            <SelectValue />
          </SelectTrigger>
          <SelectContent class="import-modern max-w-[min(28rem,calc(100vw-2rem))]">
            <SelectItem :value="0">不重排</SelectItem>
            <SelectItem v-if="vector.rerankServiceId && !vector.reranker" :value="vector.rerankServiceId" disabled>原服务不可用</SelectItem>
            <SelectItem v-for="service in vector.rerankServices" :key="service.id" :value="service.id" class="wrap-anywhere">
              {{ service.name }} · {{ service.model }}
            </SelectItem>
          </SelectContent>
        </Select>
        <Button v-if="!vector.rerankServices.length" type="button" variant="link" size="sm" @click="emit('settings')">
          配置重排服务
        </Button>
      </div>
    </div>
    <p v-if="vector.searchMode === 'fast'" class="m-0 text-xs text-muted-foreground">
      请先在“检索空间与索引”中构建本机向量矩阵。快速索引不可用时，改用精确检索。
    </p>
  </div>

  <!-- Active inputs and consent stay visible even when the option pickers are folded. -->
  <label v-if="vector.retrieval === 'hybrid'" class="flex min-w-0 flex-wrap items-center gap-2 text-sm leading-6">
    全文关键词
    <Input
      v-model="vector.lexicalQuery"
      class="min-w-0 flex-1 basis-48"
      aria-label="全文关键词"
      placeholder="可选，留空使用查询文字"
      maxlength="4000"
      :disabled="vector.searching"
    />
    <span class="text-xs text-muted-foreground">空格分隔，最多 32 个词，每词最多 128 字。</span>
  </label>
  <div v-if="vector.wantsRerank && vector.reranker" class="grid min-w-0 gap-2 rounded-md border border-border px-4 py-2 text-sm leading-6">
    <div class="flex min-w-0 flex-wrap items-center gap-2" role="group" aria-label="重排条数">
      <strong class="min-w-0 wrap-anywhere font-medium">{{ vector.reranker.name }}</strong>
      <span class="min-w-0 wrap-anywhere text-xs text-muted-foreground">{{ vector.reranker.model }} · {{ vector.reranker.base_url }}</span>
      <Button
        v-for="count in ([20, 50] as const)"
        :key="count"
        type="button"
        size="sm"
        variant="outline"
        :class="{ 'border-primary bg-accent text-accent-foreground': vector.rerankLimit === count }"
        :aria-pressed="vector.rerankLimit === count"
        :disabled="vector.searching"
        @click="vector.rerankLimit = count"
      >
        {{ count }} 条
      </Button>
    </div>
    <label class="flex items-start gap-2">
      <Checkbox v-model="vector.allowRerank" class="mt-0" :disabled="vector.searching" aria-label="授权本次重排" />
      <span>仅本次允许向上述重排服务发送问题及最多 {{ vector.rerankLimit }} 条候选原文，每条最多 240 字符。</span>
    </label>
  </div>
  <p v-else-if="vector.wantsRerank" class="m-0 text-xs leading-6 text-warning" role="alert">原重排服务不可用。请更换服务或选择不重排。</p>
  <p v-if="vector.fulltextOnly" class="m-0 text-xs leading-6 text-warning" role="status">当前范围暂无向量。提交时仍无向量则只查本地全文，不调用重排。</p>
</template>
