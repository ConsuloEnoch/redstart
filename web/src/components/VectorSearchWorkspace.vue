<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import {
  AlertTriangle,
  ChevronDown,
  FileSearch,
  LockKeyhole,
  RefreshCw,
  Search,
  Settings,
  SlidersHorizontal,
  Sparkles,
  X,
} from '@lucide/vue'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Table, TableBody } from '@/components/ui/table'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import CatalogueFilters from './CatalogueFilters.vue'
import CatalogueTools from './CatalogueTools.vue'
import VectorPassageOptions from './VectorPassageOptions.vue'
import VectorIndexManager from './VectorIndexManager.vue'
import VectorResultRow from './VectorResultRow.vue'
import { useLibraryStore } from '../stores/library'
import { useVectorSearchStore, vectorTextFields, vectorTextKeys, type VectorChipKey } from '../stores/vectorSearch'

const emit = defineEmits<{
  embed: [ids: number[]]
  openSettings: []
  switchNormal: []
}>()

const library = useLibraryStore()
const vector = useVectorSearchStore()

const filtersOpen = ref(false)
const optionsOpen = ref(false)
const optionsId = useId()
const limits: Array<10 | 20 | 50> = [10, 20, 50]
const rankOptions = [
  { value: 'document', label: '按文献' },
  { value: 'passage', label: '按片段' },
] as const
const passageResults = computed(() => vector.resultRankBy === 'passage')
const resultUnit = computed(() => {
  if (!passageResults.value) return '部'
  return vector.lastResult?.indexKind === 'legacy_page' ? '页' : '段'
})
const resultKind = computed(() => passageResults.value
  ? (resultUnit.value === '页' ? '页面' : '片段')
  : '文献')
const retrievalNames = { vector: '向量', hybrid: '混合', fulltext: '全文' }
const modeNames = { exact: '精确', fast: '快速' }
const optionsSummary = computed(() => [
  modeNames[vector.searchMode],
  vector.retrieval === 'hybrid' ? '混合' : '仅向量',
  vector.wantsRerank ? (vector.reranker ? `重排 ${vector.rerankLimit} 条` : '重排不可用') : '不重排',
].join(' · '))
const rescanMode = computed(() => vector.lastResult?.searchMode === 'fast' ? 'exact' : 'fast')
const maintenanceEnabled = Boolean(window.shiliao?.vector?.maintenance)

const serviceLabel = computed(() => {
  if (vector.statusStopped) return '已停止核对，可刷新状态重新检查'
  if (vector.statusLoading && !vector.serviceInfo) return '正在读取当前向量服务…'
  const info = vector.serviceInfo
  if (!info) return '未配置可用向量服务'
  const details = [info.provider, info.model, info.dimension ? `${info.dimension} 维` : ''].filter(Boolean).join(' · ')
  const name = (info.serviceName || '').trim()
  if (name && name !== info.model) return details ? `${name}（${details}）` : name
  return details || name || '未命名向量服务'
})

const filterChips = computed(() => {
  const f = vector.filters
  const chips: Array<{ key: VectorChipKey; label: string }> = []
  for (const key of vectorTextKeys) {
    if (f[key]) chips.push({ key, label: vectorTextFields[key] + '：' + f[key] })
  }
  if (f.customConditions?.length) chips.push({ key: 'customConditions', label: '著录字段 ' + f.customConditions.length + ' 项' })
  if (f.docType) chips.push({ key: 'docType', label: `类型：${f.docType}` })
  if (f.tag) chips.push({ key: 'tag', label: `标签：${f.tag}` })
  if (f.isbn) chips.push({ key: 'isbn', label: `ISBN：${f.isbn}` })
  if (f.unknownYearOnly) chips.push({ key: 'unknownYearOnly', label: '出版年：时间不详' })
  else if (f.pubFrom || f.pubTo) {
    const years = f.pubFrom === f.pubTo ? f.pubFrom : `${f.pubFrom || '…'}–${f.pubTo || '…'}`
    chips.push({ key: 'pubYear', label: '出版年：' + years })
  }
  if (f.itemTimeFrom || f.itemTimeTo) chips.push({ key: 'itemTime', label: `条目时间：${f.itemTimeFrom || '…'}–${f.itemTimeTo || '…'}` })
  if (f.timeFrom || f.timeTo) chips.push({ key: 'pageTime', label: `页面年代：${f.timeFrom || '…'}–${f.timeTo || '…'}` })
  if (f.confirmedOnly) chips.push({ key: 'confirmedOnly', label: '仅已确认时间标注' })
  return chips
})

const needsSettingsAction = computed(() => {
  const code = vector.error?.code || vector.status?.state || ''
  return ['auth_error', 'endpoint_error', 'service_disabled', 'service_mismatch', 'legacy_paused', 'no_index'].includes(code)
})

const canDirectEmbed = computed(() => {
  const cov = vector.coverage
  return Boolean(vector.supplementReady && cov && !cov.embedCandidatesTruncated && cov.embedCandidateIds.length > 0)
})
const batchSize = ref<number | string>(100)
const batchLimit = computed(() => Math.min(4096, vector.coverage?.embedCandidateIds.length ?? 0))
const batchValid = computed(() => Number.isInteger(Number(batchSize.value)) && Number(batchSize.value) > 0
  && Number(batchSize.value) <= batchLimit.value && vector.supplementReady)


function triggerScopeEmbed() {
  const ids = vector.coverage?.embedCandidateIds ?? []
  if (vector.coverage?.embedCandidatesTruncated) {
    if (batchValid.value) emit('embed', ids.slice(0, Number(batchSize.value)))
  } else if (canDirectEmbed.value) emit('embed', [...ids])
}
</script>

<template>
  <div class="vector-workspace flex min-w-0 flex-1 flex-col gap-4" data-testid="vector-search-workspace">
    <!-- Query & Scope Card -->
    <section class="search-panel flex min-w-0 shrink-0 flex-col gap-2" aria-label="向量检索条件">
      <form class="flex flex-wrap items-center gap-2" @submit.prevent="vector.submitSearch()">
        <div class="vector-rank flex flex-wrap items-center gap-2" role="group" aria-label="排名方式">
          <Button
            v-for="option in rankOptions"
            :key="option.value"
            type="button"
            variant="outline"
            :aria-pressed="vector.rankBy === option.value"
            :class="{ 'border-primary bg-accent text-accent-foreground': vector.rankBy === option.value }"
            :disabled="vector.searching"
            @click="vector.rankBy = option.value"
          >
            {{ option.label }}
          </Button>
        </div>
        <div class="flex min-w-0 flex-1 basis-48 items-center">
          <Input
            v-model="vector.queryDraft"
            aria-label="向量检索问题"
            class="w-full"
            placeholder="输入研究问题"
            :disabled="!library.ready"
          />
        </div>
        <Button
          type="submit"
          class="vector-submit"
          :aria-busy="vector.searching"
          :disabled="!vector.canSubmit"
        >
          <Search class="size-4" aria-hidden="true" />
          {{ vector.searching ? '检索中…' : vector.statusLoading && !vector.canSubmit ? '核对服务…' : '向量检索' }}
        </Button>
        <Button
          v-if="vector.searching"
          type="button"
          variant="outline"
          class="h-10 gap-2 px-4"
          @click="vector.cancelSearch"
        >
          <X class="size-4" aria-hidden="true" />
          取消
        </Button>
      </form>
      <div class="flex min-w-0 flex-wrap items-center gap-2" aria-label="向量检索生效范围">
        <span v-if="vector.scopeIds === null" class="text-xs leading-6 text-muted-foreground">范围：全部文献</span>
        <Button
          v-else
          type="button"
          size="sm"
          variant="secondary"
          class="h-auto min-h-8 max-w-full whitespace-normal"
          @click="vector.clearScope"
        >
          <LockKeyhole class="size-4" aria-hidden="true" />
          圈定范围：{{ vector.scopeIds.length }} 部
          <X class="size-4" aria-hidden="true" />
        </Button>
        <Button
          v-for="chip in filterChips"
          :key="chip.key"
          type="button"
          size="sm"
          variant="secondary"
          class="max-w-full"
          @click="vector.removeFilter(chip.key)"
        >
          <span class="truncate" :title="chip.label">{{ chip.label }}</span>
          <X class="size-4" aria-hidden="true" />
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          :aria-expanded="filtersOpen"
          @click="filtersOpen = !filtersOpen"
        >
          <SlidersHorizontal class="size-4" aria-hidden="true" />
          调整筛选
        </Button>
        <Button
          v-if="vector.rankBy === 'passage' && library.ready"
          type="button"
          size="sm"
          variant="outline"
          class="ml-auto h-auto min-h-8 max-w-full whitespace-normal border-border text-primary"
          data-testid="vector-options-toggle"
          :aria-controls="optionsId"
          :aria-expanded="optionsOpen"
          :aria-label="'检索参数：' + optionsSummary"
          @click="optionsOpen = !optionsOpen"
        >
          {{ optionsSummary }}
          <ChevronDown class="size-4" :class="{ 'rotate-180': optionsOpen }" aria-hidden="true" />
        </Button>
      </div>
      <p
        v-if="vector.ignoredNormalConditions"
        class="m-0 text-xs leading-6 text-muted-foreground"
        data-testid="vector-ignored-normal-hint"
      >
        向量检索只查已采用版。普通检索的关键词、字段条件和自定义字段筛选不带入。
      </p>

      <VectorPassageOptions
        v-if="vector.rankBy === 'passage' && library.ready"
        :expanded="optionsOpen"
        :controls-id="optionsId"
        @settings="emit('openSettings')"
      />

      <!-- The recipient and sending scope must remain visible with the options folded. -->
      <div class="flex min-w-0 flex-wrap items-center gap-2 text-xs leading-6 text-muted-foreground">
        <div class="flex min-w-0 items-start gap-2">
          <Sparkles class="size-4 shrink-0 self-center text-primary" aria-hidden="true" />
          <span class="min-w-0 wrap-anywhere">当前向量服务：<strong class="font-medium text-foreground">{{ serviceLabel }}</strong></span>
        </div>
        <span v-if="vector.scopeIds?.length === 0">圈定范围为空，不向模型发送查询。</span>
        <span v-else-if="vector.serviceInfo && vector.wantsRerank">向量服务仅接收查询文字，重排需另行授权。</span>
        <span v-else-if="vector.serviceInfo && !vector.fulltextOnly">仅向该服务发送本次查询文字</span>
        <Badge v-if="vector.status?.indexKind === 'legacy_page'" variant="secondary" class="h-6 px-2 text-xs">
          页级相似
        </Badge>
        <div v-if="library.ready" class="ml-auto flex min-w-0 flex-wrap items-center gap-2">
          <VectorIndexManager v-if="maintenanceEnabled" />
          <TooltipProvider>
            <Tooltip>
              <TooltipTrigger as-child>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-sm"
                  aria-label="刷新向量索引状态"
                  :disabled="vector.statusLoading"
                  @click="vector.refreshStatus"
                >
                  <RefreshCw class="size-4" :class="{ 'animate-spin motion-reduce:animate-none': vector.statusLoading }" aria-hidden="true" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>刷新向量索引状态</TooltipContent>
            </Tooltip>
          </TooltipProvider>
        </div>
      </div>
      <div
        v-if="vector.statusLoading && vector.statusProgress"
        class="flex flex-wrap items-center gap-2 text-xs leading-6 tabular-nums text-muted-foreground"
      >
        <span role="status">
          正在核对正文和向量覆盖，已检查 {{ vector.statusProgress.completed }} / {{ vector.statusProgress.total }} 篇。
          <template v-if="vector.serviceInfo">已可检索当前范围内的有效向量。</template>
        </span>
        <Button type="button" variant="outline" size="sm" @click="vector.stopStatus">停止核对</Button>
      </div>

      <CatalogueFilters
        v-if="filtersOpen"
        vector
        :filters="vector.filters"
        @change="vector.updateFilters"
      />
      <CatalogueTools
        v-if="filtersOpen"
        :vector-rules="vector.filters.customConditions ?? []"
        @vector-filter="vector.updateFilters({ customConditions: $event })"
      />
      <p
        v-if="vector.filterDraftHint"
        class="m-0 text-xs leading-6 text-warning"
        role="status"
        data-testid="vector-filter-draft-hint"
      >
        {{ vector.filterDraftHint }}
      </p>

      <!-- Demo library notice -->
      <Alert v-if="!library.ready" class="py-2">
        <AlertDescription class="flex flex-wrap items-center justify-between gap-2 text-xs">
          <span>当前为合成演示库或未打开资料库；向量检索需打开已建立向量索引的真实资料库。</span>
          <Button type="button" size="sm" variant="outline" @click="emit('switchNormal')">
            返回普通检索
          </Button>
        </AlertDescription>
      </Alert>

      <!-- Active error banner (retains queryDraft & lastResult) -->
      <Alert
        v-else-if="vector.error"
        :variant="vector.error.code === 'cancelled' ? 'default' : 'destructive'"
        role="alert"
        class="py-2"
        data-testid="vector-error-alert"
      >
        <AlertDescription class="flex flex-wrap items-center justify-between gap-2 text-xs">
          <div class="flex flex-wrap items-center gap-2">
            <AlertTriangle class="size-4 shrink-0" aria-hidden="true" />
            <span class="min-w-0 break-words leading-6">{{ vector.error.message }}</span>
            <span v-if="vector.lastResult" class="text-muted-foreground">
              （下方保留上一次查询“{{ vector.lastResult.query }}”的结果）
            </span>
          </div>
          <div class="flex flex-wrap items-center gap-2">
            <Button
              v-if="vector.error.retryable"
              type="button"
              size="sm"
              variant="outline"
              @click="vector.submitSearch()"
            >
              重试
            </Button>
            <Button
              v-if="vector.error.code === 'service_mismatch'"
              type="button"
              size="sm"
              variant="outline"
              @click="vector.refreshStatus"
            >
              刷新状态
            </Button>
            <Button
              v-if="needsSettingsAction"
              type="button"
              size="sm"
              variant="outline"
              @click="emit('openSettings')"
            >
              <Settings class="size-4" aria-hidden="true" />
              模型服务设置
            </Button>
            <Button
              v-if="canDirectEmbed && ['no_index', 'no_vectors_in_scope'].includes(vector.error.code)"
              type="button"
              size="sm"
              variant="outline"
              @click="triggerScopeEmbed"
            >
              补向量化
            </Button>
          </div>
        </AlertDescription>
      </Alert>

      <!-- Proactive local status notice when not ready -->
      <Alert
        v-else-if="vector.status && vector.status.state !== 'ready' && !vector.fulltextOnly"
        class="py-2"
        data-testid="vector-status-notice"
      >
        <AlertDescription class="flex flex-wrap items-center justify-between gap-2 text-xs">
          <span>
            {{ vector.status.reason }}
            <template v-if="vector.status.state === 'no_index' || !vector.status.service">也可切回普通检索查找原文。</template>
          </span>
          <div class="flex flex-wrap items-center gap-2">
            <Button
              v-if="canDirectEmbed && ['no_index', 'no_vectors_in_scope'].includes(vector.status.state)"
              type="button"
              size="sm"
              variant="outline"
              @click="triggerScopeEmbed"
            >
              补向量化（{{ vector.coverage?.embedCandidateIds.length }} 部）
            </Button>
            <Button
              v-if="needsSettingsAction"
              type="button"
              size="sm"
              variant="outline"
              @click="emit('openSettings')"
            >
              <Settings class="size-4" aria-hidden="true" />
              模型服务设置
            </Button>
          </div>
        </AlertDescription>
      </Alert>

      <!-- Pages awaiting OCR do not enter the denominator for vector coverage. -->
      <div
        v-if="library.ready && vector.coverage && (vector.coverage.pendingOcrPages || vector.coverage.editionOnlyDocs || vector.coverage.timeExcludedPages || (vector.coverage.partialCoverage && vector.status?.state === 'ready'))"
        class="flex min-w-0 flex-wrap items-center justify-between gap-2 rounded-md border border-border bg-muted/50 px-4 py-2 text-xs leading-6 text-muted-foreground"
        data-testid="vector-partial-coverage"
      >
        <span class="min-w-0 tabular-nums">
          <template v-if="vector.coverage.eligiblePages">
            范围内 {{ vector.coverage.totalDocs }} 部文献中，{{ vector.coverage.coveredDocs + vector.coverage.uncoveredDocs }} 部有符合条件的正文。向量已完整覆盖 {{ vector.coverage.coveredPages }} / {{ vector.coverage.eligiblePages }} 正文页<template v-if="vector.coverage.partialPages">，另有 {{ vector.coverage.partialPages }} 页部分覆盖</template>。
          </template>
          <template v-if="vector.coverage.timeExcludedPages">另有 {{ vector.coverage.timeExcludedPages }} 页已向量化，但所属跨页片段含不符合当前年代条件的来源页，未纳入本次检索。</template>
          <template v-if="vector.coverage.pendingOcrPages">还有 {{ vector.coverage.pendingOcrPages }} 页尚未完成 OCR，未计入正文页数。</template>
          <template v-if="vector.coverage.editionOnlyDocs">其中 {{ vector.coverage.editionOnlyDocs }} 部需在普通检索中右键选择「正文版本与原件」，再点「向量化采用版」。</template>
        </span>
        <Button
          v-if="vector.status?.state === 'ready' && canDirectEmbed"
          type="button"
          size="sm"
          variant="outline"
          @click="triggerScopeEmbed"
        >
          补向量化（{{ vector.coverage.embedCandidateIds.length }} 部）
        </Button>
      </div>
      <div
        v-if="vector.coverage?.embedCandidatesTruncated && vector.status && ['ready', 'no_index', 'no_vectors_in_scope'].includes(vector.status.state)"
        class="grid min-w-0 gap-2 text-xs leading-6 text-muted-foreground"
      >
        <p>待补文献超过 4096 篇。按文献 ID 升序取前一批，完成后刷新状态再补。也可切回普通检索分批勾选。</p>
        <div class="flex flex-wrap items-center gap-2">
          <label class="flex flex-wrap items-center gap-2">
            本次篇数
            <Input v-model="batchSize" type="number" class="w-24" min="1" :max="batchLimit" />
          </label>
          <Button type="button" variant="outline" :disabled="!batchValid" @click="triggerScopeEmbed">
            分批补向量化
          </Button>
          <span v-if="!batchValid" role="status">请核对筛选条件并填写 1 至 {{ batchLimit }} 之间的整数。</span>
        </div>
      </div>
    </section>

    <!-- Results Panel -->
    <section class="flex min-h-64 min-w-0 flex-1 flex-col rounded-lg border border-border bg-card" aria-label="向量检索结果">
      <!-- These details belong to the successful query even while the next one is being edited. -->
      <div
        v-if="vector.lastResult"
        class="flex min-w-0 shrink-0 flex-wrap items-center gap-x-4 gap-y-2 border-b border-border px-4 py-2 text-xs leading-6 text-muted-foreground"
      >
        <div class="flex min-w-0 flex-wrap items-center gap-2">
          <strong class="text-sm font-semibold text-foreground">相似{{ resultKind }}</strong>
          <span class="min-w-0 wrap-anywhere text-foreground">“{{ vector.lastResult.query }}”</span>
          <span class="tabular-nums">
            <strong class="text-foreground">{{ vector.lastResult.rows.length }}</strong> {{ resultUnit }}
            <template v-if="passageResults"> · 涉及 {{ vector.lastResult.matchedDocsTotal }} 部文献</template>
          </span>
          <span
            v-if="vector.lastResultScopeSummary"
            class="min-w-0 wrap-anywhere"
            data-testid="vector-result-scope-summary"
          >
            原范围：{{ vector.lastResultScopeSummary }}
          </span>
          <Badge v-if="vector.lastResult.indexKind === 'legacy_page'" variant="secondary">页级相似</Badge>
        </div>

        <template v-if="passageResults && vector.lastResult.retrieval">
          <div class="flex min-w-0 flex-wrap items-center gap-2">
            <Badge variant="secondary">{{ retrievalNames[vector.lastResult.retrieval] }}召回</Badge>
            <Badge v-if="vector.lastResult.searchMode && vector.lastResult.retrieval !== 'fulltext'" variant="secondary">
              {{ modeNames[vector.lastResult.searchMode] }}检索
            </Badge>
            <Badge v-if="vector.lastResult.rerankStatus === 'applied'" variant="secondary">已重排 {{ vector.lastResult.rerankCandidates }} 条</Badge>
          </div>
          <div v-if="vector.lastResult.queryId && vector.lastResult.retrieval !== 'fulltext' && !vector.isStale"
            class="flex min-w-0 flex-wrap items-center gap-2">
            <Button
              type="button"
              variant="link"
              size="sm"
              :disabled="vector.searching"
              @click="vector.submitSearch({ rescan: rescanMode })"
            >
              本地改用{{ modeNames[rescanMode] }}检索
            </Button>
            <span>仅复查原条件，不外发、不重排</span>
          </div>
        </template>
        <div class="ml-auto flex min-w-0 flex-wrap items-center gap-2" role="group" :aria-label="'显示' + resultKind + '上限'">
          <span>上限 {{ vector.lastResult.limit }} {{ resultUnit }}</span>
          <Button
            v-for="opt in limits"
            :key="opt"
            type="button"
            size="sm"
            :variant="vector.limit === opt ? 'secondary' : 'ghost'"
            :aria-pressed="vector.limit === opt"
            :class="{ 'bg-accent text-accent-foreground': vector.limit === opt }"
            :disabled="vector.searching"
            @click="vector.setLimit(opt)"
          >
            {{ opt }} {{ resultUnit }}
          </Button>
        </div>

        <div
          v-if="vector.isStale || vector.filtersDifferFromLastResult || vector.optionsDifferFromLastResult ||
            vector.rankBy !== vector.resultRankBy || vector.lastResult.fallbackReason || vector.lastResult.rerankStatus === 'fallback'"
          class="flex min-w-0 basis-full flex-wrap items-center gap-x-4 gap-y-2 text-warning"
          role="status"
        >
          <span v-if="vector.isStale">资料库已更新，建议重新检索</span>
          <span v-if="vector.filtersDifferFromLastResult" data-testid="vector-scope-changed-badge">
            筛选已改，下方仍为原范围结果
          </span>
          <span v-if="vector.rankBy !== vector.resultRankBy">
            仍按{{ passageResults ? '片段' : '文献' }}排名，重新检索后切换
          </span>
          <span v-else-if="vector.optionsDifferFromLastResult" data-testid="vector-options-changed">
            问题或参数已改，重新检索后更新结果
          </span>
          <span v-if="vector.lastResult.fallbackReason">{{ vector.lastResult.fallbackReason }}</span>
          <span v-if="vector.lastResult.rerankStatus === 'fallback'">
            {{ vector.lastResult.rerankReason || '重排未完成，保留原排名。' }}
          </span>
        </div>
      </div>

      <!-- Loading state when no previous results -->
      <div
        v-if="vector.searching && !vector.lastResult"
        class="flex flex-1 flex-col items-center justify-center gap-2 p-6 text-sm text-muted-foreground"
        role="status"
      >
        <span v-if="vector.scopeIds?.length === 0">正在核对圈定范围…</span>
        <span v-else-if="vector.fulltextOnly">正在核对向量并检索全文…</span>
        <span v-else>正在向当前向量服务编码查询并检索{{ vector.rankBy === 'passage' ? '相似片段' : '相似文献' }}…</span>
        <span class="text-xs">等待期间可随时取消或继续翻阅右侧原文。</span>
      </div>

      <!-- Initial idle state -->
      <div
        v-else-if="!vector.lastResult"
        class="flex flex-1 flex-col items-center justify-center gap-2 p-6 text-center text-muted-foreground"
      >
        <FileSearch class="size-6" aria-hidden="true" />
        <p class="m-0 text-sm font-medium text-foreground">{{ library.ready ? '输入自然语言研究问题开始向量检索' : '暂无向量检索结果' }}</p>
        <p v-if="vector.rankBy === 'document'" class="m-0 text-xs leading-6">每部文献先显示最佳命中，可左右切换同篇片段，展开原文查看上下文。</p>
        <p v-else-if="vector.status?.indexKind === 'legacy_page'" class="m-0 text-xs leading-6">当前索引按整页排名，同一文献可显示多页。</p>
        <p v-else class="m-0 text-xs leading-6">同一文献的片段可分别排名。高度重叠的片段折叠显示，可展开核对。</p>
      </div>

      <!-- Zero result state -->
      <div
        v-else-if="vector.lastResult.rows.length === 0"
        class="flex flex-1 flex-col items-center justify-center gap-2 p-6 text-center text-muted-foreground"
      >
        <FileSearch class="size-6" aria-hidden="true" />
        <p class="m-0 text-sm font-medium text-foreground">未找到符合条件的相似{{ resultKind }}</p>
        <p class="m-0 text-xs">
          {{
            vector.lastResult.emptyReason === 'scope_empty'
              ? '当前圈定范围为空，未向模型发送查询。'
              : vector.lastResult.retrieval === 'fulltext'
                ? '当前范围没有可用向量，全文也没有命中。请调整关键词或范围。'
                : '当前范围内没有可用的已向量化片段，请调整范围或补向量化。'
          }}
        </p>
      </div>

      <!-- The completed query determines the units and expansion targets. -->
      <TooltipProvider v-else>
        <Table
          :container-attrs="{ class: 'min-h-56 flex-1 rounded-lg', 'data-testid': 'vector-results-scroll' }"
          class="table-fixed border-collapse text-left"
          :aria-label="'相似' + resultKind + '与出处'"
        >
          <TableBody :key="vector.lastResult.queryId">
            <VectorResultRow
              v-for="(row, index) in vector.rows"
              :key="row.key"
              :row="row"
              :index="index"
              @embed="emit('embed', [$event])"
            />
          </TableBody>
        </Table>
      </TooltipProvider>
    </section>
  </div>
</template>

<style scoped>
.vector-workspace { overflow-wrap: anywhere; }
@container search-form (max-width: 495px) {
  .vector-rank { flex-basis: 100%; }
}
@container search-form (max-width: 343px) {
  .vector-submit { width: 100%; }
}
</style>
