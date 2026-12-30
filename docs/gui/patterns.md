# GUI 参考范式

这些范式服务于 [GUI 设计与开发规范](design-system.md)，不另行定义颜色、尺寸或业务规则。制定日期：2026-10-22。

仓库已提供独立的可交互控件库，采用真实 shadcn-vue 组件、Tailwind 和同一主题。通用组件规范与替换建议、单独批准的导入、QA 局部控件、侧边阅览与检索结果接入范围统一见[替换范围](replacement-plan.md)。侧边阅览使用领域布局／阅读内核并复用这些基础控件，不把普通 Tabs／Resizable 当作完整文献工作区。下文完整 SFC 标为 `vue`、模板片段标为 `html`；早期整页探索不作为已采纳布局。

## 运行可交互示例

在 `web` 目录运行：

```powershell
npm run reference:dev
# 浏览器打开 http://127.0.0.1:5180/gui-reference.html
```

`npm run reference:build` 单独检查参考页类型并构建到 `web/dist-reference/`。参考页不连接 Electron sidecar、真实资料库或云端；所有资料为合成，编辑和任务演示只影响本页内存。`index.html` 与现有桌面入口保持各自原有业务样式。

| 页面 | 可操作的范式 |
| --- | --- |
| 替换效果（默认入口） | 按钮/紧凑操作组、输入各状态、表格行、编辑弹窗、可靠状态与进度的拟替换外观 |
| 组件规范 | 按钮变体、忙碌/禁用、语义状态、Sans/Serif 字体与 8px 留白 |
| 控件图标 | 40 个 Lucide 常用图标、分组/搜索、16/24px 实际尺寸、图标按钮/菜单/输入/状态/忙碌组合 |
| 输入与选择 | Field、Input、Textarea、Select、手填/搜索候选、复选部分选中、Switch、RadioGroup、Slider、Toggle |
| 反馈与浮层 | Badge、Alert、Progress、Skeleton、Tooltip、Popover、两类菜单、Dialog、AlertDialog、Sheet、Accordion/Collapsible、Sonner |
| 表格与容器 | Table、跨页复选、列菜单、Pagination、普通 Tabs、Empty、ScrollArea 与简单 Resizable |
| 替换范围 | 当前控件到 shadcn 的映射、建议批次与保留契约；区分未执行通用批次与单独批准的导入入口 |

源码入口为 [ReferenceApp.vue](../../web/src/reference/ReferenceApp.vue)，导航使用官方 `sidebar-07` 组合结构，原组件及改动见 [来源记录](../../web/src/components/ui/README.md)。截图取自该示例的合成状态；交互页面以当前源码为准。

![拟替换后的控件效果](assets/control-replacement-preview.jpg)

![输入与选择控件](assets/control-form-gallery.jpg)

![反馈与浮层控件](assets/control-feedback-gallery.jpg)

![标准编辑弹窗](assets/control-dialog-preview.jpg)

![表格与容器控件](assets/control-data-gallery.jpg)

先前 `CatalogueExample.vue`、`ImportExample.vue`、`ModelExample.vue` 和 `gui-reference-*.jpg` 保留为可恢复的早期试作，不再从当前参考页导航导入；其中的整页布局未采纳。本次示例以 `control-*.jpg` 和当前运行页面为准。

[桌面顶栏](../../web/src/components/DesktopMenubar.vue)沿用 [shadcn-vue Menubar](https://www.shadcn-vue.com/docs/components/menubar) 的根节点、触发器、弹层和菜单项组合，使用项目现有 Reka UI 2.11.0。[组件目录](../../web/src/components/ui/menubar)沿用下拉菜单的浮层主题。菜单触发区不可拖动，空白留给窗口拖动。普通窗口使用 [Electron 原生窗口控件](https://www.electronjs.org/docs/latest/tutorial/custom-title-bar)。全屏补充的三个 Button 使用已有 Lucide 图标和 Tooltip，控件区禁用拖动。保持菜单和侧栏的键盘入口。[行为约定](../behavior.md#导航与资料库)

[关于水渠](../../web/src/components/AboutRedstartDialog.vue)使用 Dialog，关闭后恢复焦点和原生帮助视图。临时通知使用 Sonner，主入口和控件预览均须载入其基础定位样式。[提示组件](../../web/src/components/ui/tooltip/TooltipContent.vue)定位时使用实际工作区边界，保留调用方的碰撞边距。

[选库菜单](../../web/src/components/AppSidebar.vue)将新建和打开操作固定在顶部，最近记录独立滚动，按库名、路径和失效原因分层。展开时与触发器同宽，收起导航后以独立宽度显示。悬停或键盘选中可核对全路径。[切库约定](../behavior.md)

## 控件图标

直接打开[图标预览](http://127.0.0.1:5180/gui-reference.html#icons)。目录提供五组图标，可按中文、Lucide 名称或用途搜索，并切换实际 16px / 24px 尺寸；“控件组合效果”展示图标与文案、40/32px 图标按钮、输入与检索按钮、菜单、状态和忙碌/禁用状态。

图标选择和使用规则以[图标规范](design-system.md#21-控件图标)为准，映射唯一源为 [icon-catalogue.ts](../../web/src/reference/icon-catalogue.ts)，界面为 [IconControlsExample.vue](../../web/src/reference/IconControlsExample.vue)。所有交互仅在示例内，不执行正式替换。

![控件图标目录](assets/control-icon-gallery.jpg)

![图标与控件组合](assets/control-icon-composition.jpg)

## P0. 基础层接入

基础层按照 [shadcn-vue 的现有 Vite 项目接入说明](https://shadcn-vue.com/docs/installation/vite)合并配置，保留现有项目与业务源码。**本仓库已完成依赖、别名、组件与隔离样式入口配置，不要再次执行 init 覆盖现有配置。** 新增组件时再按需运行：

```powershell
# 在 web 目录执行；以本次所需条目为例，先确认仓库是否已有
npx shadcn-vue@2.8.2 add field
```

| 接入点 | 必须合并的内容 |
| --- | --- |
| `web/vite.config.ts` | Tailwind 插件与 `@` → `web/src`，保留版本源、允许的字体路径和测试设置 |
| `web/vite.renderer.config.ts` | 同步 renderer 的 Tailwind 插件和相同别名；只改普通 Vite 配置不会覆盖 Forge 构建 |
| `web/tsconfig.app.json` | `@/*` 类型路径；核对继承它的 `tsconfig.app.check.json`，及 CLI 读取的根配置 |
| `web/components.json` | 按 CLI 生成的实际 schema 设置 Vue、TypeScript、CSS variables、真实 CSS 路径和别名；不粘贴 React 配置 |
| renderer CSS 入口 | Tailwind 导入、组件所需动画依赖、本地字体和唯一主题源；核对 Preflight 对旧页的影响 |
| `web/src/components/ui/` | 官方 registry 原组件；在此统一 variant，保留获取来源和依赖许可 |

[主题源](../../web/src/theme.css)使用 Tailwind v4 的 `@theme inline`，参考页由 `reference.css` 导入，正式控件由 `import-ui.css` 导入。[独立帮助页](../../web/help.html)和工作台分别构建，共用主题文件。[Electron 主进程构建](../../web/vite.main.config.ts)从同一文件提取窗口底色。颜色分工见[颜色与主题](design-system.md#3-颜色与主题)。调整时同时检查根节点、业务区域和挂载在页面外层的弹窗，保留旧模块将 `--muted` 作为文字色的[兼容映射](../../web/src/styles.css)。

基础组件的项目调整集中维护：Button/Input/Select 的高度和留白、Card/Header/Content 的间隔、Dialog 的边距与圆角、完整不透明的焦点 ring、统一主色 hover、Overlay 的遮罩色。通过 `class` 合并仍无法消除默认项冲突时改原 variant，勿堆叠 `!important`。不要把 Tailwind 的全局 spacing 单位从 4px 改成 8px，否则 `size-4` 等官方尺寸会整体翻倍。

每次选用代码块记录以下来源卡，随相关实现的注释或提交说明保存，不为每个页面建立一份新报告：

```text
来源：官方组件或 Blocks 的具体 URL
条目：实际 registry 条目名（若适用）
版本：本次 CLI/相关依赖的锁定版本
复用范围：本次采用的结构和组件
项目调整：主题、间距、真实业务状态、必要的领域扩展
```

MCP 用于发现和安装条目；“已配置 MCP”不等于前端依赖已接入或本次会话已成功连接。可先参考官方 Sidebar 分类或 `dashboard-01` 条目的结构，但须在使用时确认条目仍存在；产品导航与字段按项目文档保留。

## P1. 页面标题、内容面与操作组

下面是完整的只读页面骨架。它复用 Card 与 Button，没有新建通用 Page/Card 包装器；实际页面把读取结果传入，用事件调用现有 store。

```vue
<script setup lang="ts">
import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'

defineProps<{ name: string; documentCount: number; refreshing: boolean }>()
const emit = defineEmits<{ refresh: [] }>()
</script>

<template>
  <section class="min-w-0 space-y-6" aria-labelledby="library-heading">
    <header class="flex flex-wrap items-start justify-between gap-4">
      <div class="min-w-0 space-y-2">
        <h1 id="library-heading" class="text-2xl leading-8 font-semibold">
          库管理
        </h1>
        <p class="text-sm leading-6 text-muted-foreground">
          查看当前资料库的登记情况。
        </p>
      </div>
      <Button
        type="button"
        variant="outline"
        class="h-10 gap-2 px-4"
        :disabled="refreshing"
        :aria-busy="refreshing"
        @click="emit('refresh')"
      >
        {{ refreshing ? '正在刷新…' : '刷新概览' }}
      </Button>
    </header>

    <Card class="gap-0 rounded-lg py-0 shadow-none">
      <CardHeader class="gap-2 p-6">
        <CardTitle class="break-words text-base leading-6 font-semibold">
          {{ name }}
        </CardTitle>
        <CardDescription class="text-sm leading-6">
          统计来自当前资料库，不包含尚未导入的外部来源。
        </CardDescription>
      </CardHeader>
      <CardContent class="px-6 pb-6">
        <p class="text-sm leading-6 tabular-nums">
          已登记 {{ documentCount }} 部文献
        </p>
      </CardContent>
    </Card>
  </section>
</template>
```

卡片尾部有动作才用 CardFooter。全目表格复用相同页头和留白，表格内容面内部不再嵌入额外 Card。阅读正文使用 `font-serif`，此骨架的 UI 标题继续使用 Sans。

### 检索面板与筛选

[全目](../../web/src/views/CatalogueView.vue)用 Tabs 管理模式，搜索条件和结果共用内容宽度。[普通检索](../../web/src/components/SearchBuilder.vue)向 [CatalogueFilters](../../web/src/components/CatalogueFilters.vue) 传入草稿，只在提交时应用。[向量检索](../../web/src/components/VectorSearchWorkspace.vue)把同一组件的修改交给原向量 store。共享的是著录字段、年份控件及换列方式，两个模式不共享查询结果。父容器声明 `search-form`，起止年份组再按自身宽度排布。检查示例见[页面场景](../../web/design-e2e/pages.spec.ts)与[向量结果](../../web/design-e2e/vector.spec.ts)。

紧凑检索由 [CatalogueView](../../web/src/views/CatalogueView.vue) 读取主内容净宽，交给检索表单与[出版分布](../../web/src/components/PublicationTimeline.vue)。紧凑态只控制收展，检索草稿、勾选与分页仍由同一 store 管理。[命中页码](../../web/src/components/CatalogueHitPages.vue)复用横向滚动和 Button，长行只挂载邻近页码并保留键盘焦点。表头与工作区共享[调宽手势](../../web/src/components/useHorizontalResize.ts)，直接输入复用[列设置](../../web/src/components/ColumnsMenu.vue)。[窗口适配标准](design-system.md#workspace-layout) · [工作区合成用例](../../web/design-e2e/workspace.spec.ts)

向量结果使用单列 Table。每条[结果行](../../web/src/components/VectorResultRow.vue)持有文献与排名信息，[片段内容](../../web/src/components/VectorPassageContent.vue)复用出处、阅读与收展动作。[行内预览](../../web/src/components/VectorInlinePreview.vue)跟随当前片段读取本机正文，复用阅读器的页面缓存。片段切换、扩读边界和定位目标见[向量检索模式](../behavior.md#向量检索模式)。

## P2. 导入与任务布局

[逐文献导入工作台](../../web/src/components/DocumentImportWorkbench.vue)按[正式页面标准](design-system.md#page-standard)使用局部容器查询。DOM 顺序为来源、设置、任务。宽区首行使用 `min-content`，右侧设置跨两行。窄区自然回流并保持 Tab 顺序。业务语义见[导入、任务与后台](../behavior.md#导入任务与后台)。

- 来源 Card 用 Button 提供导入文件和导入目录。就地显示检查状态与停止操作。问题使用 Dialog，标题和返回操作固定，长清单在中间滚动。
- 设置 Card 使用 Select 选择目录拆篇方式，收展设置复用现有业务组件。
- [文献任务](../../web/src/components/DocumentTaskList.vue)在同一个 Card 中排列工具栏、带计数的筛选和任务行。长题名通过 Tooltip 展示全文，阶段与操作按容器宽度换行。等待时不用已完成比例代替阶段提示。
- [入口与任务检查](../../web/design-e2e/import.spec.ts)覆盖自动入队、暂停、停止检查与返回。[问题弹窗检查](../../web/design-e2e/workflows.spec.ts)覆盖关窗焦点、部分入队和跨页问题。

容器语法参见 [Tailwind 容器查询](https://tailwindcss.com/docs/responsive-design#container-queries)。其他局部区块按相同方法使用自身宽度，避免只判断浏览器窗口。

## P3. 可取消、失败保留输入的编辑弹窗

以下是完整的**元数据标题编辑范式**，用于展示固定目标、字段错误、保存状态和关闭保护。`persist` 由现有业务/store 实现并在失败时 reject，后端继续核对库和目标；`confirmDiscard` 接入已有未保存保护。示例本身不实现数据库访问或删除确认。模型编辑应复用同一组件组合，但字段顺序与密钥语义须以[模型文档](../models.md)为准。

```vue
<script setup lang="ts">
import { computed, onBeforeUnmount, ref, useId, watch } from 'vue'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { Field, FieldError, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { suppressNativeViews } from '@/nativeViews'

interface Target {
  documentId: number
  generation: string
  title: string
}

const props = defineProps<{
  target: Target
  persist: (value: Target) => Promise<void>
  confirmDiscard: () => Promise<boolean>
}>()
const emit = defineEmits<{ saved: [documentId: number] }>()
const fieldId = useId()
const overlayReason = `metadata-editor-${useId()}`
const open = ref(false)
const busy = ref(false)
const title = ref('')
const fieldError = ref('')
const saveError = ref('')
const checkingClose = ref(false)
const snapshot = ref<Target | null>(null)
const dirty = computed(() => title.value !== snapshot.value?.title)

async function requestOpen(next: boolean) {
  if (next) {
    if (open.value || busy.value || checkingClose.value) return
    snapshot.value = { ...props.target }
    title.value = snapshot.value.title
    fieldError.value = ''
    saveError.value = ''
    open.value = true
    return
  }
  if (busy.value || checkingClose.value) return
  checkingClose.value = true
  try {
    if (dirty.value && !await props.confirmDiscard()) return
    open.value = false
  } catch {
    saveError.value = '未能确认关闭，输入已保留。请重试。'
  } finally {
    checkingClose.value = false
  }
}

async function save() {
  if (busy.value || checkingClose.value || !snapshot.value) return
  const fixedTarget = { ...snapshot.value, title: title.value.trim() }
  fieldError.value = ''
  saveError.value = ''
  if (!fixedTarget.title) {
    fieldError.value = '请填写题名。'
    return
  }
  busy.value = true
  try {
    await props.persist(fixedTarget)
    emit('saved', fixedTarget.documentId)
    open.value = false
  } catch {
    saveError.value = '保存未成功，输入已保留。请检查连接或稍后重试。'
  } finally {
    busy.value = false
  }
}

watch(open, value => suppressNativeViews(value, overlayReason), { flush: 'sync' })
onBeforeUnmount(() => suppressNativeViews(false, overlayReason))
</script>

<template>
  <Dialog :open="open" @update:open="requestOpen">
    <DialogTrigger as-child>
      <Button type="button" variant="outline" class="h-10 px-4">编辑元数据</Button>
    </DialogTrigger>
    <DialogContent
      class="flex max-h-[calc(100dvh-2rem)] w-[calc(100vw-2rem)]
        flex-col gap-6 rounded-xl p-6 shadow-dialog sm:max-w-lg"
    >
      <DialogHeader class="gap-2">
        <DialogTitle>编辑元数据</DialogTitle>
        <DialogDescription>保存后更新打开此弹窗时选定的文献。</DialogDescription>
      </DialogHeader>
      <form class="flex min-h-0 flex-col gap-6" @submit.prevent="save">
        <div class="grid min-h-0 gap-4 overflow-y-auto">
          <Field class="gap-2" :data-invalid="Boolean(fieldError)">
            <FieldLabel :for="fieldId">题名</FieldLabel>
            <Input
              :id="fieldId"
              v-model="title"
              class="h-10 px-4"
              :disabled="busy || checkingClose"
              :aria-invalid="Boolean(fieldError)"
              :aria-describedby="fieldError ? `${fieldId}-error` : undefined"
            />
            <FieldError v-if="fieldError" :id="`${fieldId}-error`" role="alert">
              {{ fieldError }}
            </FieldError>
          </Field>
          <Alert v-if="saveError" variant="destructive" role="alert" class="p-4">
            <AlertDescription>{{ saveError }}</AlertDescription>
          </Alert>
        </div>
        <DialogFooter class="shrink-0 gap-2">
          <DialogClose as-child>
            <Button
              type="button"
              variant="outline"
              class="h-10 px-4"
              :disabled="busy || checkingClose"
            >
              取消
            </Button>
          </DialogClose>
          <Button
            type="submit"
            class="h-10 px-4"
            :disabled="busy || checkingClose"
            :aria-busy="busy"
          >
            {{ busy ? '正在保存…' : '保存元数据' }}
          </Button>
        </DialogFooter>
      </form>
    </DialogContent>
  </Dialog>
</template>
```

正式接入须核对 `persist` 的错误分类与可恢复条件；通用安全文案不能遮掉已有可供用户采取行动的结构化错误。若异步保存可能跨组件卸载或库切换，须继续使用项目现有的过期结果隔离。其他弹层沿用独立原生视图抑制 ID，并验证关闭、卸载和嵌套弹层对称释放。

## P4. 表格、任务和状态的组合契约

优先从 [Data Table](https://shadcn-vue.com/docs/components/data-table)、[Dialog](https://shadcn-vue.com/docs/components/dialog)、[Field](https://shadcn-vue.com/docs/components/field)、[Progress](https://shadcn-vue.com/docs/components/progress)等现成范式选取对应结构。下表是项目适配点，不构造第二套数据层。

| 范式 | 组件组合 | 必须保留的输入/输出 |
| --- | --- | --- |
| 全目/结果表 | Table + Checkbox + Button + DropdownMenu + Tooltip | 输入 queryRevision、rows、currentId、selectedIds、分页和列偏好；行定位、勾选、打开、排序和翻页分别发事件；父层提交查询 |
| 表格滚动 | Table 自带的滚动容器，或明确的一层 ScrollArea | 单一横滚所有者，表头与正文同宽；页码栏留在表格内容面，避免嵌套两个横滚条 |
| 文献任务 | Card + Badge + Progress + Tooltip + Button + Dialog | task/session ID、可靠阶段计数、状态和具体范围来自现有 task store；展开详情不启动新任务 |
| 模型选择 | Field + 官方可手填 Combobox 范式 | 草稿值与已保存 ID 分开；空候选可手填；候选与 Dialog 各自处理 Escape |
| 阅读分栏 | 现有 PanelDock/PanelGroup + Resizable + Button + ContextMenu + Tooltip | 稳定面板/标签 ID、固定/预览、查询快照和拖放由原 store 管理；不能简单替换成普通 Tabs |
| 删除 | 现有影响预览 + AlertDialog + 明确危险动作 | 目标快照、预览结果、核对、有效令牌和保留原件政策由原业务提供 |
| 暂未接入 | Empty 或 Alert + 禁用动作 + 可用替代入口 | 文案陈述限制；CLI 已可用不代表 GUI 可用 |

任务进度参考片段（所有值由父组件提供）：

```html
<div class="grid min-w-0 gap-2" aria-label="当前任务进度">
  <div class="flex flex-wrap items-start justify-between gap-2">
    <p class="min-w-0 break-words text-sm leading-6 font-medium">{{ title }}</p>
    <Badge variant="outline" class="h-6 gap-2 px-2 py-0 bg-warning-soft text-warning border-warning">
      部分完成
    </Badge>
  </div>
  <p class="break-words text-xs leading-6 text-muted-foreground">{{ phase }}</p>
  <Progress
    v-if="total !== null && total > 0"
    :model-value="Math.min(100, completed / total * 100)"
    class="h-2"
    :aria-label="`${phase}：${completed} / ${total}`"
  />
  <p v-else role="status" class="text-xs leading-6 text-muted-foreground">
    等待远端结果，暂无法确定总量。
  </p>
  <p class="text-xs leading-6 tabular-nums">{{ detail }}</p>
</div>
```

该片段只演示“部分完成”的展示；真实实现将 Badge 的文字与完整静态 class 映射一并绑定业务状态，不能复制后一直显示该终态。`total` 指当前明确标注的阶段，`detail` 解释 OCR 缺页/已保存结果等事实；不能把下载字节百分比或当前向量分母当整批完成度。未知总量不用 `Progress value=50` 或定时增加数字；已有可靠下载大小可另外显示。

### 连接编辑与任务恢复

[模型编辑器](../../web/src/components/ModelServiceSettings.vue)以弹窗内部的表单为容器，工具栏和底部操作留在滚动区外。候选处于同一焦点区域，先处理候选选择，再处理弹层关闭。不同弹层和选择器通过[实例作用域](../../web/src/components/useSettingsOverlay.ts)独立登记和释放原生视图遮挡。

[入库设置](../../web/src/components/ModernIngestionSettings.vue)按实际卡片宽度排列字段，开关与展开状态独立。[恢复弹窗](../../web/src/components/TaskRecoveryList.vue)先列任务范围和缺失信息，再显示可选参数及费用风险。对应场景见[合成页面检查](../../web/design-e2e/settings.spec.ts)。

## P5. 开发交接与参考场景

新增或迁移页面时，先对应[正式页面标准](design-system.md#page-standard)中的业务面。交接时说明复用的组件、保持的业务语义、实际核对的宽窄状态、[监测结果与截图](../development.md#gui-checks)及未覆盖范围。格式化与合规检查以[规范评审清单](design-system.md#10-每次-gui-修改的评审清单)为准，功能验收继续集中在[当前验收](../acceptance.md)。

| 用于参考的场景 | 至少展示的状态 | 现有接入位置 |
| --- | --- | --- |
| 全目与检索 | 默认、无命中、长题名、跨页勾选、当前行、打开右工作区 | `web/src/views/CatalogueView.vue`、`components/CatalogueTable.vue` |
| 导入 | 选择或拖入、停止检查、自动入队、异常返回、配置阻塞、宽窄容器 | [正式及兼容导入](replacement-plan.md#frontend-cleanup)、[操作回归](../../web/design-e2e/workflows.spec.ts) |
| 模型服务 | 空列表、编辑、可手填候选、保存失败、红/黄/绿、只读旧配置 | `web/src/components/ModelServiceSettings.vue` |
| 任务 | 排队、运行、远端未定、暂停、部分完成、失败、取消、重启恢复、跨页查询与文献直达、阅览任务空闲及停止反馈 | `DocumentTaskList.vue`、`TaskRecoveryList.vue`、[任务进程](../../web/src/components/panels/TaskLogPanel.vue)、[任务历史](../../web/src/views/TaskHistoryView.vue) |
| 引用 | 离线、只读库、查找绑定、书目预览、保留手改字段、Word 待插入和撤回 | [引用弹窗](../../web/src/components/ZoteroCitationDialog.vue)、[模拟回归](../../web/design-e2e/workflows.spec.ts) |
| 阅读 | 侧栏与展开、标题层级、命中、分栏校对、页码预览、草稿保护、标签菜单和选书 | [接入范围](replacement-plan.md#reader-migration)、[阅读器用例](../../web/design-e2e/reader.spec.ts)、[兼容入口](../../web/design-e2e/pages.spec.ts) |
| 资料库 | 未开库、最近记录与失效路径、创建失败、切库取消、待升级与备份失败、窄栏维护说明 | [接入范围](replacement-plan.md#library-migration)、[页面用例](../../web/design-e2e/library.spec.ts) |
| 固定目标 | 只读清单、未接入的功能说明、删除预览、草稿阻断、过期重试及取消 | [目标预览](../../web/src/components/TargetPreviewDialog.vue)、[删除边界](../behavior.md#修改删除及后续能力) |

以上源码用于定位未来可替换的控件，不能据此采纳或迁移完整页面。当前参考页只提供基础控件的外观与局部交互；具体替换范围、顺序和验收边界统一见[组件替换方案](replacement-plan.md)。
