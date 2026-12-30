<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import {
  BookOpenText,
  ChevronLeft,
  ChevronRight,
  CircleCheck,
  CircleDashed,
  FileSearch,
  PanelRightClose,
  PanelRightOpen,
  Search,
  X,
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
import { Checkbox } from '@/components/ui/checkbox'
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
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@/components/ui/tooltip'

// Composition source: https://shadcn-vue.com/docs/components/data-table
// Only synthetic records and excerpts live in this isolated reference page.
interface PreviewPage {
  scan: number
  printed: string
  paragraphs: string[]
}

interface ExampleDocument {
  id: string
  title: string
  author: string
  publisher: string
  place: string
  year: number
  pages: number
  kind: string
  ocr: 'complete' | 'partial' | 'missing'
  preview: PreviewPage[]
}

type SearchScope = 'all' | 'title' | 'author'

const records: ExampleDocument[] = [
  {
    id: 'SYN-001',
    title: '江海关贸易报告与统计（1912 年）',
    author: '江海关税务司',
    publisher: '江海关',
    place: '上海',
    year: 1913,
    pages: 168,
    kind: '海关报告',
    ocr: 'complete',
    preview: [
      {
        scan: 12,
        printed: '8',
        paragraphs: [
          '沪上为南北货物汇集之区。轮舶往来，岁有增益，内地出产亦多由此转运。欲考商埠之盛衰，当合货价、运费与各业交易情形而观之。',
          '本年商会所陈各项意见，以改良码头、疏浚河道为先。盖运输便利，则货物得以及时集散；道路有阻，虽产出丰饶，亦未必能通于远方。',
          '以下分列进出口货物及沿江航运概况。统计所据各表，起讫时间不同，使用时仍须逐项核对。',
        ],
      },
      {
        scan: 13,
        printed: '9',
        paragraphs: [
          '商会复议仓栈章程，谓货物寄存须立明契，出入日期、件数及承运人姓名皆应记载，以便查核。',
          '沿江各埠运费，因水位与季节而异。本表仅记年末所见，不可据以推算全年平均。',
        ],
      },
    ],
  },
  {
    id: 'SYN-002',
    title: '上海总商会月报（1926 年第三期）',
    author: '上海总商会',
    publisher: '上海总商会',
    place: '上海',
    year: 1926,
    pages: 48,
    kind: '期刊',
    ocr: 'complete',
    preview: [
      {
        scan: 6,
        printed: '4',
        paragraphs: [
          '本会本月会务，分为交通、实业、商业教育三项。各业代表所提议案，经商会常会逐一讨论，记录如后。',
          '议决设商业调查处，搜集物价、运输及工厂生产资料。所收报告应记明出处，保存原件，以备复核。',
        ],
      },
      {
        scan: 7,
        printed: '5',
        paragraphs: [
          '商业教育一项，商会拟与各校合办夜间讲习，课程以簿记、货物知识及商业法为主。',
          '议案尚在征求意见，实施日期与经费未定。此处记录为会议讨论情形。',
        ],
      },
    ],
  },
  {
    id: 'SYN-003',
    title: '中国实业调查录：江苏卷',
    author: '实业调查处',
    publisher: '商务印书馆',
    place: '上海',
    year: 1933,
    pages: 284,
    kind: '调查资料',
    ocr: 'complete',
    preview: [
      {
        scan: 24,
        printed: '18',
        paragraphs: [
          '此次调查以工厂登记及实地访问为据，并参酌地方商会所存历年报告。各县资料详略不一，未见记载者留空。',
          '江苏纺织各业，兼有机器工厂与家庭作坊，其生产组织、雇工数目及原料来源殊有不同，故分项列述。',
        ],
      },
      {
        scan: 25,
        printed: '19',
        paragraphs: [
          '各地商会提供之工厂名录，多记资本、职工与产品。个别年份缺报，表内另作说明，未以邻年数字替代。',
          '比较各表时，应注意调查时点及统计单位。以户计者，不宜径与以厂计者合并。',
        ],
      },
    ],
  },
  {
    id: 'SYN-004',
    title: '汉口商埠市政调查（1921—1923）',
    author: '汉口市政调查处',
    publisher: '汉口市政调查处',
    place: '汉口',
    year: 1924,
    pages: 96,
    kind: '调查资料',
    ocr: 'partial',
    preview: [
      {
        scan: 15,
        printed: '11',
        paragraphs: [
          '汉口商埠依江而兴，市街与码头相接。商会所列改善事项，以道路、排水及消防为切要。',
          '调查人员按街区访问，绘成简图，并登记仓栈及店铺分布。本节所述，为访问当时情形。',
        ],
      },
      {
        scan: 16,
        printed: '12',
        paragraphs: [
          '商会建议整修沿江道路，分清行人、货车及装卸所用之地，以免相互妨碍。',
          '部分访问记录字迹不清，仍待核对。此段为合成示例节录，不能用于史实引用。',
        ],
      },
    ],
  },
  {
    id: 'SYN-005',
    title: '津海关十年报告（1922—1931）',
    author: '津海关税务司',
    publisher: '津海关',
    place: '天津',
    year: 1933,
    pages: 212,
    kind: '海关报告',
    ocr: 'complete',
    preview: [
      {
        scan: 18,
        printed: '14',
        paragraphs: [
          '天津贸易近十年之变化，须合铁路与内河运输而考察。商会历次意见，多涉及货运转接与仓储费用。',
          '本报告将大宗商品分年列示，附记统计口径的变更；遇缺报年度，则于表下注明。',
        ],
      },
      {
        scan: 19,
        printed: '15',
        paragraphs: [
          '商会所述货运困难，集中于季节性水浅及换装迟滞两项。各业损益并不一致，须参阅分业报告。',
          '本页为合成示例，所列文字旨在展示阅读层级与检索高亮。',
        ],
      },
    ],
  },
  {
    id: 'SYN-006',
    title: '近代工厂法令汇编（修订本）',
    author: '实业法令编纂处',
    publisher: '大东书局',
    place: '上海',
    year: 1935,
    pages: 138,
    kind: '法规汇编',
    ocr: 'missing',
    preview: [
      {
        scan: 10,
        printed: '6',
        paragraphs: [
          '本编汇集工厂登记、劳动保护及检查办法，依颁布年月编次。商会关于施行办法所提意见，另录于附编。',
          '凡经修订之条文，分别记载旧文与新文，便于读者查考适用时间。',
        ],
      },
      {
        scan: 11,
        printed: '7',
        paragraphs: [
          '附编所收商会意见为讨论材料，应与正式颁布文本区别使用。适用日期及具体条文须另据原件核对。',
          '本示例不含真实 OCR 输出；未识别状态仅用于展示组件样式。',
        ],
      },
    ],
  },
]

const scopeLabels: Record<SearchScope, string> = {
  all: '全文与元数据',
  title: '题名',
  author: '责任者',
}
const ocrLabels = { complete: '已识别', partial: '部分识别', missing: '未识别' }
const ocrClasses = {
  complete: 'border-success bg-success-soft text-success',
  partial: 'border-warning bg-warning-soft text-warning',
  missing: 'border-border bg-muted text-muted-foreground',
}
const keywordId = useId()
const scopeId = useId()
const keyword = ref('商会')
const scope = ref<SearchScope>('all')
const appliedKeyword = ref('商会')
const appliedScope = ref<SearchScope>('all')
const page = ref(1)
const pageSize = 3
const currentId = ref('SYN-001')
const checkedIds = ref<string[]>([])
const previewId = ref('SYN-001')
const previewKeyword = ref('商会')
const previewPage = ref(0)
const readerOpen = ref(true)

const filteredRecords = computed(() => {
  const query = appliedKeyword.value.toLocaleLowerCase()
  if (!query) return records
  return records.filter(document => {
    const text = appliedScope.value === 'title'
      ? document.title
      : appliedScope.value === 'author'
        ? document.author
        : [
          document.title,
          document.author,
          document.publisher,
          ...document.preview.flatMap(item => item.paragraphs),
        ].join(' ')
    return text.toLocaleLowerCase().includes(query)
  })
})
const pageCount = computed(() => Math.max(1, Math.ceil(filteredRecords.value.length / pageSize)))
const pageRecords = computed(() => filteredRecords.value.slice((page.value - 1) * pageSize, page.value * pageSize))
const checkedOnPage = computed(() => pageRecords.value.filter(document => checkedIds.value.includes(document.id)).length)
const pageCheckState = computed<boolean | 'indeterminate'>(() => {
  if (checkedOnPage.value === 0) return false
  return checkedOnPage.value === pageRecords.value.length ? true : 'indeterminate'
})
const previewDocument = computed(() => records.find(document => document.id === previewId.value) ?? records[0]!)
const activePreviewPage = computed(() => previewDocument.value.preview[previewPage.value]!)
const firstRecord = computed(() => filteredRecords.value.length === 0 ? 0 : (page.value - 1) * pageSize + 1)
const lastRecord = computed(() => Math.min(page.value * pageSize, filteredRecords.value.length))

function submitSearch() {
  appliedKeyword.value = keyword.value.trim()
  appliedScope.value = scope.value
  page.value = 1
  checkedIds.value = []
}

function clearSearch() {
  keyword.value = ''
  scope.value = 'all'
  submitSearch()
}

function setChecked(id: string, checked: boolean | 'indeterminate') {
  checkedIds.value = checked === true
    ? [...new Set([...checkedIds.value, id])]
    : checkedIds.value.filter(value => value !== id)
}

function setPageChecked(checked: boolean | 'indeterminate') {
  const ids = pageRecords.value.map(document => document.id)
  checkedIds.value = checked === true
    ? [...new Set([...checkedIds.value, ...ids])]
    : checkedIds.value.filter(id => !ids.includes(id))
}

function openPreview(document: ExampleDocument) {
  previewId.value = document.id
  previewKeyword.value = appliedKeyword.value
  previewPage.value = 0
  readerOpen.value = true
}

function highlight(text: string) {
  const query = previewKeyword.value
  if (!query) return [{ text, hit: false }]
  const parts: { text: string; hit: boolean }[] = []
  const normalized = text.toLocaleLowerCase()
  const needle = query.toLocaleLowerCase()
  let offset = 0
  let index = normalized.indexOf(needle)
  while (index !== -1) {
    if (index > offset) parts.push({ text: text.slice(offset, index), hit: false })
    parts.push({ text: text.slice(index, index + query.length), hit: true })
    offset = index + query.length
    index = normalized.indexOf(needle, offset)
  }
  if (offset < text.length) parts.push({ text: text.slice(offset), hit: false })
  return parts
}
</script>

<template>
  <TooltipProvider>
    <section class="@container/catalogue min-w-0 space-y-6" aria-label="全目与检索规范示例">
      <div class="flex flex-wrap items-center justify-between gap-4">
        <p class="text-sm leading-6 text-muted-foreground">
          从目录到原文，把相关资料放回研究语境。
        </p>
        <Badge variant="outline" class="h-6 px-2 py-0 text-xs leading-6 text-muted-foreground">
          6 部合成文献 · 非真实史料
        </Badge>
      </div>

      <Card class="min-w-0 gap-0 py-0 shadow-none">
        <CardContent class="space-y-4 p-6">
          <form class="flex flex-wrap items-end gap-4" @submit.prevent="submitSearch">
            <div class="grid min-w-0 flex-[1_1_15rem] gap-2">
              <Label :for="keywordId" class="text-sm leading-6">检索内容</Label>
              <div class="relative min-w-0">
                <Search class="pointer-events-none absolute top-1/2 left-4 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden="true" />
                <Input
                  :id="keywordId"
                  v-model="keyword"
                  class="h-10 min-w-0 pr-4 pl-10"
                  placeholder="输入关键词，如“商会”"
                  :aria-describedby="`${keywordId}-help`"
                  autocomplete="off"
                />
              </div>
            </div>
            <div class="grid min-w-0 flex-[0_1_10rem] gap-2">
              <Label :for="scopeId" class="text-sm leading-6">检索范围</Label>
              <Select v-model="scope">
                <SelectTrigger :id="scopeId" class="h-10 w-full px-4">
                  <SelectValue placeholder="选择范围" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">全文与元数据</SelectItem>
                  <SelectItem value="title">题名</SelectItem>
                  <SelectItem value="author">责任者</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <Button type="submit" class="h-10 gap-2 px-4">
              <Search class="size-4" aria-hidden="true" />
              检索文献
            </Button>
            <Button type="button" variant="outline" class="h-10 px-4" @click="clearSearch">
              清空条件
            </Button>
          </form>
          <p :id="`${keywordId}-help`" class="text-xs leading-6 text-muted-foreground">
            输入后按 Enter 或点击检索。此示例按字词包含匹配；检索结果与已打开的阅览相互独立。
          </p>
        </CardContent>
      </Card>

      <div
        class="grid min-w-0 grid-cols-1 items-start gap-6"
        :class="readerOpen ? '@min-[1120px]/catalogue:grid-cols-[minmax(0,1fr)_26rem]' : ''"
      >
        <Card class="min-w-0 gap-0 overflow-hidden py-0 shadow-none">
          <CardHeader class="gap-4 p-6">
            <div class="flex flex-wrap items-start justify-between gap-4">
              <div class="min-w-0 space-y-2">
                <CardTitle class="text-base leading-6 font-semibold">文献目录</CardTitle>
                <CardDescription class="text-sm leading-6" aria-live="polite">
                  共 {{ filteredRecords.length }} 部文献
                  <span v-if="appliedKeyword"> · {{ scopeLabels[appliedScope] }}包含“{{ appliedKeyword }}”</span>
                </CardDescription>
              </div>
              <Button
                v-if="!readerOpen"
                type="button"
                variant="outline"
                class="h-8 gap-2 px-2"
                @click="readerOpen = true"
              >
                <PanelRightOpen class="size-4" aria-hidden="true" />
                展开阅览
              </Button>
            </div>
            <div class="flex min-h-8 flex-wrap items-center justify-between gap-2">
              <p class="text-xs leading-6 text-muted-foreground" aria-live="polite">
                已勾选 <span class="font-medium text-foreground tabular-nums">{{ checkedIds.length }}</span> 部
                <span v-if="checkedIds.length > checkedOnPage">（其他页 {{ checkedIds.length - checkedOnPage }} 部）</span>
              </p>
              <Button
                type="button"
                variant="ghost"
                class="h-8 gap-2 px-2 text-xs"
                :disabled="checkedIds.length === 0"
                @click="checkedIds = []"
              >
                <X class="size-4" aria-hidden="true" />
                取消勾选
              </Button>
            </div>
          </CardHeader>
          <Separator />

          <Table class="min-w-[640px] text-sm leading-6">
            <TableHeader class="bg-muted">
              <TableRow class="hover:bg-muted">
                <TableHead class="h-12 w-12 px-4 py-2">
                  <Checkbox
                    :model-value="pageCheckState"
                    :disabled="pageRecords.length === 0"
                    aria-label="勾选当前页的全部文献"
                    @update:model-value="setPageChecked"
                  />
                </TableHead>
                <TableHead class="h-12 min-w-64 px-4 py-2">题名与责任者</TableHead>
                <TableHead class="h-12 px-4 py-2">出版信息</TableHead>
                <TableHead class="h-12 whitespace-nowrap px-4 py-2">正文状态</TableHead>
                <TableHead class="h-12 w-20 px-4 py-2 text-right">操作</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              <TableRow
                v-for="document in pageRecords"
                :key="document.id"
                class="h-24 outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
                :class="currentId === document.id ? 'bg-accent hover:bg-accent' : 'hover:bg-muted'"
                :aria-current="currentId === document.id ? 'true' : undefined"
                :aria-label="`${document.title}，按 Enter 阅览，按空格勾选`"
                tabindex="0"
                @click="currentId = document.id"
                @keydown.enter.self.prevent="openPreview(document)"
                @keydown.space.self.prevent="setChecked(document.id, !checkedIds.includes(document.id))"
              >
                <TableCell class="px-4 py-4" @click.stop @keydown.stop>
                  <Checkbox
                    :model-value="checkedIds.includes(document.id)"
                    :aria-label="`勾选${document.title}`"
                    @update:model-value="setChecked(document.id, $event)"
                  />
                </TableCell>
                <TableCell class="max-w-80 px-4 py-4">
                  <div class="min-w-0 space-y-2">
                    <Button
                      type="button"
                      variant="link"
                      class="h-auto min-h-8 max-w-full justify-start whitespace-normal p-0 text-left text-sm leading-6 font-medium text-foreground hover:text-primary"
                      @click.stop="openPreview(document)"
                    >
                      {{ document.title }}
                    </Button>
                    <div class="flex flex-wrap items-center gap-2 text-xs leading-6 text-muted-foreground">
                      <span>{{ document.author }}</span>
                      <Badge v-if="currentId === document.id" variant="outline" class="h-6 border-primary px-2 py-0 text-primary">
                        当前行
                      </Badge>
                    </div>
                  </div>
                </TableCell>
                <TableCell class="px-4 py-4">
                  <p class="whitespace-nowrap tabular-nums">{{ document.year }} · {{ document.place }}</p>
                  <p class="text-xs leading-6 text-muted-foreground tabular-nums">{{ document.pages }} 页 · {{ document.kind }}</p>
                </TableCell>
                <TableCell class="px-4 py-4">
                  <Badge variant="outline" class="h-6 gap-2 whitespace-nowrap px-2 py-0" :class="ocrClasses[document.ocr]">
                    <CircleCheck v-if="document.ocr === 'complete'" class="size-4" aria-hidden="true" />
                    <CircleDashed v-else class="size-4" aria-hidden="true" />
                    {{ ocrLabels[document.ocr] }}
                  </Badge>
                </TableCell>
                <TableCell class="px-4 py-4 text-right">
                  <Button type="button" variant="ghost" class="h-8 gap-2 px-2" @click.stop="openPreview(document)">
                    <BookOpenText class="size-4" aria-hidden="true" />
                    阅览
                  </Button>
                </TableCell>
              </TableRow>
              <TableRow v-if="pageRecords.length === 0" class="hover:bg-transparent">
                <TableCell :colspan="5" class="px-6 py-12">
                  <div class="grid justify-items-center gap-4 text-center">
                    <FileSearch class="size-6 text-muted-foreground" aria-hidden="true" />
                    <div class="space-y-2">
                      <h3 class="text-base leading-6 font-semibold">未找到匹配文献</h3>
                      <p class="text-sm leading-6 text-muted-foreground">尝试“商会”或“实业”，也可以清空条件查看全部合成资料。</p>
                    </div>
                    <Button type="button" variant="outline" class="h-10 px-4" @click="clearSearch">查看全部文献</Button>
                  </div>
                </TableCell>
              </TableRow>
            </TableBody>
          </Table>

          <Separator />
          <div class="flex flex-wrap items-center justify-between gap-4 p-4">
            <p class="text-xs leading-6 text-muted-foreground tabular-nums">
              第 {{ firstRecord }}–{{ lastRecord }} 条 · 示例每页 3 条
            </p>
            <div class="flex items-center gap-2">
              <Tooltip>
                <TooltipTrigger as-child>
                  <Button type="button" variant="outline" class="size-8 p-0" :disabled="page === 1" aria-label="上一页文献" @click="page -= 1">
                    <ChevronLeft class="size-4" aria-hidden="true" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>上一页文献</TooltipContent>
              </Tooltip>
              <span class="min-w-12 text-center text-xs leading-6 tabular-nums">{{ page }} / {{ pageCount }}</span>
              <Tooltip>
                <TooltipTrigger as-child>
                  <Button type="button" variant="outline" class="size-8 p-0" :disabled="page >= pageCount" aria-label="下一页文献" @click="page += 1">
                    <ChevronRight class="size-4" aria-hidden="true" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>下一页文献</TooltipContent>
              </Tooltip>
            </div>
          </div>
        </Card>

        <Card v-if="readerOpen" class="min-w-0 gap-0 overflow-hidden py-0 shadow-none" aria-label="文献阅读预览">
          <CardHeader class="gap-4 p-6">
            <div class="flex items-center justify-between gap-4">
              <div class="flex items-center gap-2 text-sm leading-6 font-medium">
                <BookOpenText class="size-4 text-primary" aria-hidden="true" />
                文本阅览
              </div>
              <Tooltip>
                <TooltipTrigger as-child>
                  <Button type="button" variant="ghost" class="size-8 p-0" aria-label="收起文献阅览" @click="readerOpen = false">
                    <PanelRightClose class="size-4" aria-hidden="true" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>收起阅览，保留当前文献与页码</TooltipContent>
              </Tooltip>
            </div>
            <div class="min-w-0 space-y-2">
              <CardTitle class="break-words text-base leading-6 font-semibold">{{ previewDocument.title }}</CardTitle>
              <CardDescription class="break-words text-xs leading-6">
                {{ previewDocument.author }} · {{ previewDocument.publisher }} · {{ previewDocument.year }} 年
              </CardDescription>
            </div>
          </CardHeader>
          <Separator />
          <div class="flex flex-wrap items-center justify-between gap-2 bg-muted px-6 py-2 text-xs leading-6 text-muted-foreground">
            <span class="tabular-nums">扫描第 {{ activePreviewPage.scan }} 页 · 原书第 {{ activePreviewPage.printed }} 页</span>
            <span v-if="previewKeyword" class="min-w-0 break-words">检索快照：{{ previewKeyword }}</span>
          </div>
          <CardContent class="space-y-6 p-6">
            <article class="space-y-6 font-serif text-lg leading-8 text-foreground" aria-label="合成正文节录">
              <p v-for="(paragraph, index) in activePreviewPage.paragraphs" :key="`${previewId}-${previewPage}-${index}`">
                <template v-for="(part, partIndex) in highlight(paragraph)" :key="partIndex">
                  <mark v-if="part.hit" class="rounded-sm bg-highlight text-highlight-foreground">{{ part.text }}</mark>
                  <template v-else>{{ part.text }}</template>
                </template>
              </p>
            </article>
            <p class="text-xs leading-6 text-muted-foreground">
              以上元数据与正文均为合成内容，仅供规范示例，不可用作史实或引用依据。
            </p>
          </CardContent>
          <Separator />
          <div class="flex flex-wrap items-center justify-between gap-4 p-4">
            <Button type="button" variant="ghost" class="h-8 gap-2 px-2" :disabled="previewPage === 0" @click="previewPage -= 1">
              <ChevronLeft class="size-4" aria-hidden="true" />
              上一节录页
            </Button>
            <span class="text-xs leading-6 text-muted-foreground tabular-nums">{{ previewPage + 1 }} / {{ previewDocument.preview.length }}</span>
            <Button type="button" variant="ghost" class="h-8 gap-2 px-2" :disabled="previewPage >= previewDocument.preview.length - 1" @click="previewPage += 1">
              下一节录页
              <ChevronRight class="size-4" aria-hidden="true" />
            </Button>
          </div>
        </Card>
      </div>
      <p class="text-xs leading-6 text-muted-foreground">
        单击行定位，复选框用于勾选；点击题名或“阅览”打开正文。翻页保留勾选，新检索清空勾选。
      </p>
    </section>
  </TooltipProvider>
</template>
