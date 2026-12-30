# GUI 组件接入范围与替换边界

本页维护“哪些业务入口已接入、兼容路径保留什么、哪些建议尚未实施”。视觉与代码标准唯一见[设计规范](design-system.md)，组合代码与运行示例见[参考范式](patterns.md)，业务语义见[行为约定](../behavior.md)，模型／凭据见[模型配置](../models.md)。组件接入、自动验证和人工通过分别记录；当前交付身份见[项目现状](../status.md#当前源码与交付)。

## 先判断范围

| 类别 | 当前判断 |
| --- | --- |
| 已按业务入口实施 | 全目／筛选、模型设置／任务恢复、欢迎／库维护、阅读／校对、导入／任务历史、Zotero 表单及公共样式已分次接入；以下按入口记录，不再把原生控件盘点当当前待办 |
| 原四批建议 | 2026-10-22 的按钮、输入、浮层、表格四批没有按原分组整批施工，其大部分目标已由后续业务接入覆盖；保留的是接口映射和检视依据，不是授权重跑迁移的清单 |
| 仍未采纳或未实施 | 早期全目／导入整页试作、SearchResultList 的 R2 分组、全库统一图标语义替换、仅为展示组件而改变字段类型／居中编辑器改侧边 Sheet，均不能视为已批准产品方案 |
| 不属于控件替换 | 查询语义、任务范围、草稿与保存、模型能力、资料库格式和原件协议由原核心维护；本页不新增第二套 store、表单框架或通用插件系统 |

任务起点、具体页面和验收条件应先查[QA](../qa.md)、[更新计划](../roadmap.md)与原业务组件。规范存在不等于新增整页改版授权；现存兼容路径也不构成继续新增旧控件的理由。

## 已按业务入口实施

### Alpha25 的业务接入

索引预检与写入确认复用 Card、AlertDialog、Checkbox 和 Progress。编目比对、档案浏览和 OCR 用量分别使用独立业务组件，复用已有 Select、Collapsible、Dialog 和字段控件。它们分别管理多表映射、来源关系和分片计量，不新增通用组件层。任务搜索默认折叠，跨页反馈复用 Sonner。检索栏收展只影响布局，字号与行距沿用工作区偏好。来源、版本及本地调整见[组件记录](../../web/src/components/ui/README.md)。

### 阶段 5 库管理与设置页重做（2026-12-25）

阶段 5 在既有组件接入上重排库管理／设置业务任务，未更改后端或 IPC。库管理改为三个持久挂载页签，设置改为四页签；新增设置列表筛选、双列编辑、字段错误和脏关闭保护。具体范围并入下述[设置](#settings-migration)与[库管理](#library-migration)，源码／自动证据／未验边界见[阶段 5](../status.md#stage5-ui-overhaul)。此前 12-14 “未新增桌面维护能力”仅描述当次控件改动，不能再当当前库管理功能限制。

<a id="catalogue-migration"></a>

### 全目、筛选与主框架

当前源码已接入[紧凑检索、命中页码和调宽](patterns.md#检索面板与筛选)。操作目标、当前行和页码仍归原工作台，未增加平行分页或选择状态。验证见[工作区复验](../qa.md#workspace-retest)。

- `CatalogueView.vue`、`CatalogueTable.vue`、`CatalogueFilters.vue`、`AppSidebar.vue` 已复用 Tabs、Table、Button、Tooltip、Dialog、ContextMenu、Select、Input、Checkbox；模式、查询、时间轴、结果、批量动作与分页按[正式页面标准](design-system.md#page-standard)组织。
- 表格只有一个横滚所有者，保留列 ID／宽度、排序／分页、20/50/100、当前行／勾选／范围／阅览分离、跨页选择、拖放与命中快照；出版时间轴仍由原统计与领域刷选控制。向量模式复用筛选和结果表，保留服务／外发提示、覆盖与过期状态。
- `styles.css`／侧栏共用唯一主题，旧 `--muted` 前景兼容及局部基础重置保留；移除旧选择器前已适配依赖方。布局时约束栏宽，不改写用户偏好。后续加入条目时间和出处定位沿用本体系，不另建整页框架。

<a id="settings-migration"></a>

### 设置、模型服务与任务恢复

| 入口 | 现行接入与保留边界 |
| --- | --- |
| `SettingsView.vue`／`ModelServiceSettings.vue` | “模型服务／阅读与界面／任务与并发／外部集成”页签；服务搜索／类型筛选／新增，行内连接状态、角色、直连、维度；窄容器卡片重排。编辑器按平台／网络／凭据分区，可手填候选、固定操作区、字段级错误，新建／编辑均有未保存关闭确认 |
| 服务预设／直连 | 共用平台下拉、Input／Select／Checkbox／Field／Button。平台专用提示、App ID 与直连选择留在原表单；换平台／主机的移除密钥选择内联显示。保存、连接结果、凭据及仅测试角色含义不重定义 |
| `IngestionSettings.vue`／`ModernIngestionSettings.vue` | 共用参数变更，正式设置开关与默认折叠、兼容入口默认展开分别保留；目录策略在选来源前可设。不是第二套业务配置 |
| `DocumentTaskList.vue`／`TaskConcurrencyControl.vue`／`TaskRecoveryList.vue`／`TaskHistoryView.vue` | Select、RadioGroup、Checkbox 与既有恢复说明；固定 job／原范围／原快照或当前参数／未知重发选择。历史与明细分页和滚动各自独立 |
| 阅读偏好／外部集成 | 实时正文 Sans/Serif 语义与现有字号范围不变，字号预览与恢复默认 18px、跨库并发、手动 Zotero 状态检查和 CLI/MCP 说明复用现有服务；不由控件新增业务能力 |

`ModelSettingsDialog.vue` 是旧 profile 隔离测试／兼容组件，采用公共控件不等于生产设置页仍使用它。所有浮层沿用[实例作用域遮挡管理](../../web/src/components/useSettingsOverlay.ts)，服务候选 Escape／焦点与表单关闭分别处理。

<a id="library-migration"></a>

### 欢迎、库管理与删除预览

- `LibraryWelcome.vue`／`LibraryDialogs.vue`：独立建库／打开 Card、Button，最近记录 Skeleton／Empty／Alert／Tooltip，建库 Dialog＋Field、切库 AlertDialog；原生选择器与库状态继续管路径授权、活动任务及无效路径门禁。
- `LibraryView.vue`／`LibraryMaintenance.vue`：顶部保留库身份、统计和升级；“体检与备份／编目与导出／迁移与归档”三个持久挂载页签，不卸载运行任务或报告。维护提示可关闭，报告区分错误／警告／未检查，快照默认收起并可展开／刷新，显示文献与页计数。
- 维护弹窗按步骤展示源路径、恢复模式、目标路径、双侧影响；高风险迁移／归档删除／原地替换强制核对，执行有进度、中性取消提示，预备份失败可切新目录。桌面维护可用时不展示重复 CLI 说明。
- `CatalogueTools.vue`／`EditionWorkspace.vue` 的题录、字段与版本编辑复用公共表单和未保存保护。`TargetPreviewDialog.vue` 只读演示用 Dialog，真实删除用 AlertDialog／Checkbox，共用 `TargetPreviewList`，标题／核对／取消不随清单滚走；令牌、草稿阻断与原件政策仍由后端决定。

<a id="reader-migration"></a>

### 阅读、校对与工作区

当前源码的单面切换由 [App](../../web/src/App.vue) 和 [PanelDock](../../web/src/components/panels/PanelDock.vue) 负责。[阅读会话](../../web/src/components/reader/ReaderSessionPanel.vue)按栏内空间安排翻页、正文操作及命中列表。保留原有 Dockview 实例、草稿和原件映射，未替换分栏内核。

`ReaderSessionPanel.vue`／`ReaderNavigation.vue` 复用 Resizable、Tabs、章节树与分组工具栏；编号预览用 Table，普通编辑／版本核对用 Dialog，移除备注标记／放弃草稿用 AlertDialog。正文、Markdown、CodeMirror 的动态样式限定阅读容器，搜索与个人标记颜色分开。

`DockviewWorkspace.vue` 独占现代分栏几何，Pinia 保留会话；`PanelGroup`／`HitNavigator` 等兼容路径使用公共菜单、按钮和进度，不改旧布局恢复及浮窗状态。Dialog、菜单、拖放须继续对称抑制原生 Help 视图。PDF.js／CodeMirror／unified／Panzoom 是领域内核，不以普通 Tabs／Resizable 整体替换，架构见[阅读方案](../development.md#侧边阅览工作区技术方案)。

<a id="frontend-cleanup"></a>
<a id="L13"></a>

### 导入、文献任务、历史与引用

| 范围 | 接入与保留 |
| --- | --- |
| 正式导入 `DocumentImportWorkbench`／`directImport.ts` | 选择／拖放后自动检查并逐篇入队，异常用 Dialog；正式入口已撤下旧紧凑预检表、摘要提交、题名／元数据预填及原件排序。目录拆篇、设置摘要、状态筛选、诊断和覆盖校对确认保留 |
| 兼容导入 `LegacyImportWorkbench`／`LegacyTaskProgressList` | 保留旧宿主、按批选择／手动预检与夹具路径，通过 `useImportDraft` 共用设置和提交参数；不恢复为现代入口 |
| 文献与批次任务 | Badge／Progress／Button／Tooltip，工具栏并发／刷新／状态；`TaskBatchDialog` 固定批次及 jobs 后控制。逐行错误与恢复诊断、队列范围、可靠分母按既有任务服务 |
| 历史与任务面板 | `TaskHistoryView` 保留跨页筛选、当前／归档和文献直达；`TaskLogPanel` 共用中文状态，空闲不显示进度条；固定标签按各自数据属性保留操作区 |
| 元数据／处理／原件 | `CatalogueActionDialog` 复用固定操作区与原目标；只改视图不改变 `ids`、epoch、generation 或已确认范围 |
| Zotero 引用／批量 | `ZoteroCitationDialog`／`ZoteroBatchImportDialog` 用 Dialog、Field、Select、Checkbox、Collapsible、Progress 等；标题／确认固定，预览分页滚动。分类用 Popover＋Command 逐级搜索，状态区分待导入／仅加分类／已在分类／待核对 |
| 全局收口 | `styles.css` 已去除无业务入口的旧全局按钮／面板／弹窗选择器，保留主题、滚动、阅读内核。静态基线按实际消失指纹收紧至空；不能拿历史旧类表重新制造存量 |

正式导入／Portal 使用 `.import-modern`，参考页 `.gui-theme`，其 `import-ui.css` 导入 Tailwind theme／utilities 而不全局启用 Preflight；兼容旧页面 `--muted` 的前景含义。原生视图抑制对称登记／释放。此处保留接入范围，交互唯一见[导入与任务](../behavior.md#导入任务与后台)和[Zotero](../behavior.md#zotero-batch)。

## 单独授权的早期接入记录

### 单独授权的导入流程

2026-10-22 起正式逐文献入口单独接入组件；2026-12-23 按用户反馈改为当前自动检查／入队。旧“目录入口暂关”“紧凑预检表等待确认”等只属当时修订，已由上述现行入口覆盖，不作为当前产品约束。

### 单独授权的 QA 修复

2026-10-24 的授权仅改元数据 Dialog、正文／文本原件切换 Button＋Tooltip、维护 CLI 说明 Collapsible 和预检控件。晚间曾压低行高、固定右操作并暂关目录／归组。组件来源和版本没有另装一套；后续导入与库管理已改变这些界面，不能从旧修复反推今日未实施。日期／验证边界见[历史摘要](../archive/web2.md)。

### 单独授权的侧边阅览

2026-10-24～26 已实现独立现代阅读工作区，并补本地 PDF 分段、授权地址复用与媒体释放；不代表当时全目／设置也迁移。原归档 EXE、40 轮大媒体自动采样不等于长期总内存／物理 DPI／人工或发行通过，证据见[阅读里程碑](../archive/web2.md#侧边阅览工作区2026-10-25)。

### 单独授权的检索结果与停靠导航

2026-11-09 的 S1＋R2＋W1 后撤销 R2，`SearchResultList` 已移除，恢复 `CatalogueTable` 并保留按需片段与停靠导航。11-10 H2 增词次排序、章节／段落连续命中、匹配范围和独立搜索颜色；该领域紧凑例外不扩展到其他页面。后续全目整治已单独覆盖整页，不再沿用“当时未迁全目”判断现状。细节见[查询读取](../development.md#检索结果读取与预览)和[业务语义](../behavior.md#词次与段落范围)。

## 先看替换效果

[运行方式](patterns.md#运行可交互示例)统一维护在 patterns。入口 `web/gui-reference.html`，可看[替换效果](http://127.0.0.1:5180/gui-reference.html#replacement)与[方案概览](http://127.0.0.1:5180/gui-reference.html#plan)。预览使用真实 shadcn、Tailwind 和唯一 theme.css，只有合成内存资料，不接正式 store／sidecar／云端，不承担业务验收。

| 示例源码（web/src/reference） | 观察内容 |
| --- | --- |
| `ReplacementPreview.vue`／`ComponentExample.vue` | 控件组合、主次动作、尺寸、忙碌、禁用和主题，不规定全页布局 |
| `IconControlsExample.vue` | Lucide 目录及名称／Tooltip；全库图标语义统一仍未执行 |
| `FormControlsExample.vue` | Field、自由输入候选、Checkbox／Switch／RadioGroup、Slider／Toggle 的值与焦点 |
| `FeedbackControlsExample.vue` | 菜单、Dialog／AlertDialog、Popover、Sheet、Tooltip、反馈及确定／未知进度 |
| `DataControlsExample.vue` | Table、分页、列菜单、普通 Tabs、ScrollArea、Empty 和简单分栏 |
| `ReferenceApp.vue`／`ReferenceSidebar.vue` | 只切示例分组，不替代生产导航或 Dockview |

示例小表 3／6 条分页、Slider 示例范围不替代生产 20／50／100 和现有阅读偏好。早期 `gui-reference-*.jpg` 整页布局未采纳，`control-*.jpg` 也只证明当时控件效果，最新样式以运行源码为准。

## 盘点依据与替换边界

原始盘点含 styles.css 中 `.primary/.surface/.pagination`、原生控件及自制弹窗。它说明当时入口，不是当前剩余量；实际源码、监测和上述接入范围优先。基础实现唯一在 [components/ui](../../web/src/components/ui/)，版本／来源／variant 调整见其 [README](../../web/src/components/ui/README.md)，不另包 BaseButton 或表单框架。

下列四批保留为历史映射。没有自动替换开关，也不授权按旧表再施工；未来具体改动仍须明确业务范围。

### 第一批建议：低风险基础控件（历史映射）

Button／Tooltip／Badge／Card／Separator 已用于多业务入口。继续保留 submit/button 类型、disabled／忙碌、防重复、原点击处理及批量 `open(kind)/action(kind)`。Status 的 tone／label 仍由 OCR、向量、模型各自解释；不能把已保存画成已测试。图标具体要求只在[规范](design-system.md#21-控件图标)维护。

### 第二批建议：输入与选择（历史映射）

| 契约 | 替换时不得改变 |
| --- | --- |
| 查询 | `store.draft`／applied、row.id、字段／关系／运算符、applyDraft 与 validationField；编辑不自动提交 |
| 入库 | `IngestionConfig`、disabled／scope、整对象 update:modelValue／manage；服务 ID、页范围 null、维度／切块及 max_input_tokens:null |
| 模型编辑 | 原 draft／id、类型→平台→型号联动、changeProtocol／region／Workspace／base URL；自由手填不强选首候选，Escape 先关候选 |
| 凭据／目标 | apiKey 留空保留、明确移除、取消清秘密；测试绑定已存修订、draftDirty、readOnly／paused／blocked，元数据固定 ids／epoch |
| 并发／字号 | selected、preferences.save、失败回读和 changed 事件；Slider 数组只在控件边界映回标量，保存既有 14–28 范围，不随示例改变 |

Select 空值／null、数值 0／非法输入在边界适配，不用占位字符串覆盖服务 ID；indeterminate 仅用于选择，不写业务布尔。Checkbox／Switch／RadioGroup／Toggle 按已有语义使用，不为展示控件增写入功能。

### 第三批建议：菜单、浮层与反馈（历史映射）

列菜单保留 checked／title 强制显示、顺序／宽度／重置和 close；库菜单调原 choose／openRecent。ContextMenu 保留文献／tab／group 目标及固定／dirty 保护。Dialog 保留 open／close／snapshot、busy/readOnly、请求失效和失败输入；AlertDialog 不能替代后端影响预览／令牌。重试保留 job、原范围、原快照／当前参数及未知新尝试选择。

重要错误持续可见、字段就地反馈、短成功可用 Sonner；Progress 只使用可靠分母，未知不定。原生视图抑制按独立原因 ID 在关闭／卸载／嵌套场景对称释放，浏览器示例不验证 Electron 遮挡。普通编辑改 Sheet 和可拖浮窗改 Popover 均未授权为通用替换。

### 第四批建议：数据与容器（历史映射）

保留表格 expand／openHit／context、getScroll／setScroll、当前行／勾选／scope、Shift、跨页／全结果、后端总数排序分页、列 ID／宽度与拖放快照。兼容导入 plan.id／unit.id／selected 题名映射、偏移、PathGrant、估时票据和 generation 不串；历史 job／明细页偏移各自独立。普通 Tabs 改子页不停止后台任务，Collapsible 只展开，不提交表单。空态区分无库／空库／无命中／无任务／未接入；滚动单一所有者。

侧栏保留 active／host／collapsed、navigate／technical／toggle 及原库门禁，open/collapsed 受控映射；领域工作区宽度／限制／持久化不交给演示 Sidebar 或简单 Resizable。

## 保留领域实现的部分

| 领域 | 控件只能替换外壳的原因 |
| --- | --- |
| PublicationTimeline／domain/timeline | 全量分布、未知年份、SVG 概览、双端刷选／键盘与草稿关系不是普通 Slider |
| Dockview＋Pinia；旧 PanelGroup／PanelNodeView 兼容 | 稳定标签、独立副本、查询快照、固定／预览、dirty、五向拖放和恢复不由普通 Tabs 负责 |
| 现代停靠命中导航／旧 HitNavigator | 每标签完整命中、非循环跳转、窗口位置／收展／恢复属于业务会话，不是普通 Popover |
| PDF.js／原件资源；兼容 SourcePanel／HelpPanel | 受限资源、generation、物理页／版本、Range、原生视图几何／可见性／释放不由 UI 库代替 |

## 实施与验证的记录方式

1. 选择具体业务入口，核 props/emits/store／IPC 目标和 QA；复用现有基础组件／主题／范式。旧 CSS 须检查全部使用方后删，不连带删除兼容规则。
2. 按[正式页面标准](design-system.md#page-standard)核宽窄、焦点、空态／错误／忙碌、未保存、滚动与原生遮挡；不从控件示例推真实数据／宿主通过。
3. GUI 修改执行[设计检查与截图](../development.md#gui-checks)，增量结果与正式标准分开。不得扩大基线、排除范围或放宽断言消报错；具体问题集中登记 QA。
4. 实现／自动验证／人工验收在[现状](../status.md)及[验收](../acceptance.md)分别记录。纯本页文档整理不运行 GUI，不新增按轮次报告，不自动授权路线图或其他页面迁移。
