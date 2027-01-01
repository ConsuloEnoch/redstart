# 项目现状

[使用指南](usage.md) · [已知问题](qa.md) · [人工验收](acceptance.md) · [后续安排](roadmap.md) · [历次交付](archive/README.md)

## 当前源码与交付

**公开源码**　公开仓库最初从开发提交 `13857e8` 导出。自 0.7.0 Alpha 3 起，公开标签直接指向实际构建源码，早期版本仍沿用原项目编号。本仓库使用 `main` 分支，未上传历史构建或本机配置。插件也可单独获取 [Codex 版](https://github.com/ConsuloEnoch/redstart-codex) 和 [Zotero 版](https://github.com/ConsuloEnoch/redstart-zotero)。

**当前 Windows x64 便携试用包为水渠 [0.7.0 Alpha 4](https://github.com/ConsuloEnoch/redstart/releases/download/v0.7.0-alpha.4/Redstart-0.7.0a4-win32-x64-g8cfab959-20270101214313.zip)，随附 [Codex 插件 0.4.0](cli.md#codex-plugin)。** 版本源为 `0.7.0a4`。只需下载一个 ZIP，签名已通过 GitHub 在线验证。应用本身未做 Windows 代码签名。安装后请保留完整目录，重启 Codex 并在新会话使用，原接库配置继续生效。

[大库检索与报刊查期](cli.md#newspaper-search)支持限时检索、分页保护、可选繁简同查、按期号定位相邻记录、精确出版日筛选及空白正文计数。[本地 CSV 校订](cli.md#publication-dates)按明确映射写入，不自动推算日期。插件读取配置时忽略不认识的权限名，已有授权不扩大。[复验与限制](qa.md#cli-agent-003)

**[本次更新](../CHANGELOG.md#v0-7-0a4)**　发布页只提供一份 Windows ZIP，SHA-256 列在发布说明中。桌面功能与 Alpha 3 一致。

**[Alpha 3 桌面更新](../CHANGELOG.md#v0-7-0a3)**　全目与阅读工作区已修正全选期间改选、词次重试、校对保存、分页和小窗放大时的问题。新增窄栏检索、键盘调宽和长命中页导航，矮窗口可在正文与命中列表间切换。见[使用方法](usage.md#catalogue-workspace)、[问题与复验](qa.md#workspace-retest)及[待人工核对](acceptance.md#workspace-review)。

[档案 Agent 接口](cli.md#archive-agent)和[逐件档案建目及补正文](cli.md#archive-import)已随包提供。写入需显式授予 `archive`。Windows 插件已修复首次预检 Excel 总目可能一直等待的问题。独立 MCP 仍只有十个只读工具。[档案验证](qa.md#cli-agent-001) · [源码交互助手](../scripts/archive_batch.py)

[发布说明与在线验签](https://github.com/ConsuloEnoch/redstart/releases/tag/v0.7.0-alpha.4) · [构建记录与测试范围](archive/web2.md#desktop-070a4) · [从源码构建](../packaging/README.md)

资料库结构仍为 19，模型配置格式为 3。换版无需重建索引，回退前请核对[原程序与旧版快照](usage.md#1-建库与打开)。当前版本的[人工验收](acceptance.md#workspace-review)和[正式发行条件](../RELEASE-CHECKLIST.md)尚待完成。

**Alpha39 精简了 Windows 便携包。** ZIP 和 tar.xz 的程序文件相同，保留完整中文字体和全文检索词典。从 Alpha38 升级无需重建索引。[使用说明](usage.md#1-建库与打开) · [体积与启动对照](archive/web2.md#desktop-alpha39) · [人工复验待确认](acceptance.md#alpha39-便携包)

**Alpha38 在全屏时保留三个窗口按钮。** 右上角的悬停提示避开窗口按钮，关于水渠使用独立弹窗，通知不再占据页面底部。[问题与验证](qa.md#gui-design-019) · [待人工确认](acceptance.md#window-controls)

**Alpha37 支持 Ctrl 加滚轮缩放。** Windows 主窗口和内置帮助共用缩放档位，PDF 和图片原件保留局部缩放。[使用方法](usage.md#1-建库与打开) · [检查范围](qa.md#gui-design-018)

**Alpha36 已合并 Windows 标题栏和菜单。** 北红尾鸲图标与五个中文菜单同排，选库按钮移到侧栏首行，收放开关在图标和“文件”之间。见[操作](usage.md#1-建库与打开)和[验证范围](qa.md#gui-design-015)。

**Alpha35 已更名为水渠（Redstart）。** 侧栏使用两字标题，选库菜单区分常用操作、当前库与失效记录。Windows 程序和托盘保留北红尾鸲图标。启动程序改为 `Redstart.exe`，沿用原配置、资料库和定位链接。[改动与验证](qa.md#gui-design-014) · [待人工确认](acceptance.md#redstart)

**Alpha34 已纳入陶橙与灰蓝主题。** 导航、全目、阅读器、导入、库管理、设置、弹窗和内部帮助已共用[主题规范](gui/design-system.md#3-颜色与主题)。从 Alpha33 换到 Alpha34 无需再次升级资料库。[验证范围](qa.md#gui-design-013) · [待人工复验](acceptance.md#desktop-theme)

**Alpha33 已更换桌面图标。** Windows 程序、主窗口、系统托盘和主导航统一使用橙底北红尾鸲。已交付的 Alpha32 保持原图标。[构建说明](../packaging/README.md#windows-图标) · [验证范围](qa.md#gui-design-012)

**Alpha33 使用结构 19。** [迁移 019](../migrations/019_vector_coverage.sql)按篇跟踪影响向量覆盖的变化，桌面端重启后可[复用统计](usage.md#vector-coverage)。旧库须[确认备份并升级](usage.md#1-建库与打开)。Alpha32 无法直接打开结构 19 的库。[待人工复验](acceptance.md#vector-coverage)

**Alpha32 已重构[向量检索页面](usage.md#vector-reading)。** 片段检索参数默认折叠，按文献可左右切换同篇命中。两种排名都能同时展开多条原文，在各自来源页内向前、向后多读。沿用现有排名、资料库结构及模型配置。[验证边界](qa.md#gui-vector-013) · [待人工复验](acceptance.md#structured-search)

**Alpha32 沿用结构 18。** [片段检索](usage.md#structured-search)可建立和切换结构细分空间。桌面、CLI 和只读 MCP 支持快速或精确查找、混合召回与可选重排。快速方式使用本地连续向量矩阵，仍逐条计算相似度。多空间登记与快速索引修订来自[迁移 018](../migrations/018_vector_spaces.sql)。模型配置仍为格式 3。

**升级前保留完整快照。** 结构 17 的现用块向量可继续使用。细分需另行编码，不能恢复服务绑定的历史空间不会自动激活。下列 Alpha29 及更早的便携包不能打开结构 18。需要回退时，用旧版在新目录恢复升级前的完整快照。[验证范围](qa.md#core-vector-020) · [待人工复验](acceptance.md#structured-search) · [后续安排](roadmap.md#passage-retrieval)

**百万级暖态首屏达到目标。** [Alpha30 独立候选包自动复验](archive/web2.md#vector-acceptance-v7)在 16 GB 内存级别、SSD、100 万条 1,024 维合成向量上测得快速 P95 为 0.97 秒，精确 P95 为 3.13 秒。需要已构建且可用的矩阵。首次完整覆盖核对和文件校验另计。混合检索的[跨版续报问题](qa.md#core-vector-022)仍待处理。真实模型与用户验收未确认。

**[Alpha31 合并验收候选](archive/web2.md#ocr-vector-alpha31)**（`0.5.0a31`，`10748b56`）合入[大文件 OCR](#ocr-large-files) 与 Alpha30 片段检索，沿用结构 18 和模型格式 3。上面的百万级数据来自 Alpha30 独立候选 `80d8337f`。两个候选均与下列已交付版本分开记录。

当前试用包对应公开标签 `v0.7.0-alpha.4`，历史标签保留原指向。本地集成分支为 `codex/windows-distribution`，公开主分支为 `main`。可在包内 `build-info.json` 核对程序版本、提交和结构。

| 包 | 对应源码 | 支持的资料库 | 用途 |
| --- | --- | --- | --- |
| [0.7.0 Alpha 4 便携版](archive/web2.md#desktop-070a4)，2027-01-01 | `v0.7.0-alpha.4` 指向 `8cfab959` | **19** | 单 ZIP 下载与在线验签。应用无 Windows 代码签名 |
| [0.7.0 Alpha 3 便携版](archive/web2.md#desktop-070a3)，2026-12-30 | `v0.7.0-alpha.3` 指向 `385eaa65` | **19** | 全目、校对与阅读工作区。ZIP 附 Sigstore 签名，应用未签名 |
| [0.7.0 Alpha 2 便携版](archive/web2.md#desktop-070a2)，2026-12-30 | `v0.7.0-alpha.2` 指向 `9cfdc413` | **19** | 报刊检索与日期校订、Codex 插件 0.4.0、Zotero 桥接 0.1.2。应用未签名 |
| [0.6.1 便携试用版](archive/web2.md#desktop-061)，2026-12-28 | `09fb6c2a92783732547f5cc77c54f4c8dee1d443` | **19** | 新版图文说明、Codex 插件 0.2.1 与 Zotero 桥接 0.1.2。已核验两种归档，未签名 |
| [0.7.0 Alpha 1 便携版](archive/web2.md#desktop-070a1)，2026-12-28 | `v0.7.0-alpha.1` 指向 `678bcf5f9d286772f1be2fb98ce612e5c9bae41a` | **19** | 随包 Codex 插件 0.2.0、CLI 和 MCP 接口更新，已核对两种归档。应用未签名 |
| [0.6.0 本地验证包](archive/web2.md#desktop-060)，2026-12-28 | `144578d33b87587d200c2428c31f6525699b5bfb` | **19** | 版本汇总。ZIP 与 tar.xz 内容一致，未签名，未创建正式发行标签 |
| [Alpha39 便携版](archive/web2.md#desktop-alpha39)，2026-12-28 | `v0.5.0-alpha.39` 指向 `931d98fc569d1aeb62e0fbfd7c6cdb91f84ecfd2` | **19** | 上一份试用包。精简分词数据，提供两种压缩格式。已复验独立解压包，应用未签名 |
| [Alpha38 便携版](archive/web2.md#desktop-alpha38)，2026-12-28 | `v0.5.0-alpha.38` 指向 `81a0fc1c56fe9d9a31394e1e987e26c901e4c4dd` | **19** | 上一份结构 19 试用包。全屏窗口按钮、顶栏提示和关于弹窗。已复验独立解压包，应用未签名 |
| [Alpha37 便携版](archive/web2.md#desktop-alpha37)，2026-12-28 | `v0.5.0-alpha.37` 指向 `4dc857f893513d8e6dd078720738cf3fbec6387f` | **19** | 历史版本。Ctrl 加滚轮缩放界面，原件保留局部缩放。已复验独立解压包，应用未签名 |
| [Alpha36 便携版](archive/web2.md#desktop-alpha36)，2026-12-28 | `v0.5.0-alpha.36` 指向 `044c601968ce858cc4f7ffe2b61e6624eb18aad3` | **19** | 历史版本。单行中文菜单、顶栏分栏开关和置顶选库。已复验独立解压包，应用未签名 |
| [Alpha35 便携版](archive/web2.md#desktop-alpha35)，2026-12-28 | `v0.5.0-alpha.35` 指向 `e41c1d9414f9722cef3576b982a1fc5c1249f956` | **19** | 历史版本。水渠字标与选库菜单，启动文件 `Redstart.exe`。已复验独立解压包，应用未签名 |
| [Alpha34 便携版](archive/web2.md#desktop-alpha34)，2026-12-28 | `v0.5.0-alpha.34` 指向 `6ec1316e4e6cefe358654865b81c8540a6da3ce8` | **19** | 历史版本。统一工作台与内置帮助配色，保留图标和增量核对。已复验独立解压包，应用未签名 |
| [Alpha33 便携版](archive/web2.md#desktop-alpha33)，2026-12-28 | `v0.5.0-alpha.33` 指向 `08d5184436ef0275acfc258cec203b53321bd08c` | **19** | 结构 19 首个试用包。桌面图标和跨重启增量核对，已复验独立解压包，应用未签名 |
| [Alpha32 便携版](archive/web2.md#desktop-alpha32)，2026-12-28 | `v0.5.0-alpha.32` 指向 `1f0776d7aebc445b7bf2b761f69469f24deda9f8` | **18** | 上一份结构 18 试用包。向量检索页面、同篇切换、行内扩读与升级进度。已复验独立解压包，应用未签名 |
| [Alpha29 便携版](archive/web2.md#desktop-alpha29)，2026-12-27 | `v0.5.0-alpha.29` 指向 `ea343c48fe76287f7a2472df21c5c50ac02ae91d` | **17** | 上一份结构 17 试用包。大批量导入和补 OCR，已复验独立解压包。应用未签名 |
| [Alpha28 便携版](archive/web2.md#desktop-alpha28)，2026-12-27 | `v0.5.0-alpha.28` 指向 `19e2ebd56b329c492615648c0746826c81a710ba` | **17** | 修复大库向量查询超时，明确打包 PDF 运行库。通过维护版 Python 检查，应用未签名 |
| [Alpha27 便携版](archive/web2.md#desktop-alpha27)，2026-12-27 | `v0.5.0-alpha.27` 指向 `afda0769593dddc75e5d32c59d73adcda73cdb51` | **17** | 优化入库向量化、补向量和大库核对。保留原标签和 ZIP |
| [Alpha26 便携版](archive/web2.md#desktop-alpha26)，2026-12-26 | `v0.5.0-alpha.26` 指向 `8d38b82382472ee01ecb66abd9a14a8572c634af` | **17** | 修复大库全目排序与重启恢复，支持分批读取、停止和重试 |
| [Alpha25 便携版](archive/web2.md#desktop-alpha25)，2026-12-26 | `v0.5.0-alpha.25` 指向 `de98cd0c3f7db3c4a11d3305508199c1834f1f64` | **17** | 库管理可补建、重建和校验索引，深检有进度。保留原标签和 ZIP |
| [Alpha24 便携版](archive/web2.md#desktop-alpha24)，2026-12-26 | `v0.5.0-alpha.24` 指向 `498fb6bde65f01e51ff347797653dd6124287156` | **17** | 旧试用包，包含大库维护和检索修复 |
| [阶段 6 便携试用构建](archive/web2.md#stage6-package)，2026-12-25 | `ac4edbd042c186e51e8e0e72cde49534ab4b1ab6` | **17** | 旧试用包，显示 `0.5.0a23`。新增条目时间、只读 MCP、CLI 命令组和新的库管理与设置页。未签名，发行验证未完成 |
| [Alpha23 标签包](archive/web2.md#desktop-alpha23)，2026-12-24 | `v0.5.0-alpha.23` 指向 `ade909d2` | **16** | 保留原身份，无法打开结构 17 的库 |

**升级旧库**　先确认目录，在“库管理”选择“确认备份并升级”。保留升级前的完整快照。需要回退时，使用兼容版本和相应快照在新目录恢复，切勿手改结构号。[建库与升级](usage.md#1-建库与打开) · [恢复说明](usage.md#7-备份恢复与删除)

**Alpha32 已加快升级前备份**，桌面可看[分步进度与剩余时间](usage.md#upgrade-progress)。快照可能稍大，预计时间受原件类型、磁盘和补建索引影响。Alpha31 候选包尚不包含这项改动。见[合成对照与验证边界](qa.md#gui-lib-010)。

**定位 0.6.0 构建**　本机归档位于 `packaging/out/artifacts/`，文件名为 `Redstart-0.6.0-win32-x64-g144578d3-20261228200236` 加 `.zip` 或 `.tar.xz`。从托盘退出旧程序，完整解压到独立目录后启动其中的 `Redstart.exe`。请保留整个程序目录。[构建与校验](../packaging/README.md) · [摘要与解压包复验](archive/web2.md#desktop-060)

<a id="ocr-large-files"></a>

### Alpha32 · 大文件 OCR

Paddle 直接导入和补 OCR 共用[多页分片大小目标和恢复前查单](models.md#large-pdf-ocr)。新结果可从版面补入部分脚注与出处，任务用量显示已测分片大小和需复核页。既有资料可用 [ocr-audit](cli.md#ocr-audit) 离线查疑点。已完成作业的中断前身与作业时间口径见[任务核对](qa.md#core-task-010)。大文件 OCR 功能本身不增加库结构或服务配置版本。测试范围与限制见[大文件复核](qa.md#core-ocr-007)，[用户复验待确认](acceptance.md#large-pdf-ocr)。

### Alpha29 大批量导入和补 OCR

- [待 OCR 筛选和用量试算](usage.md#batch-ocr)支持按当前结果和指定篇数补缺。文献管理可核对批次完成比例与失败明细。未使用真实供应商验证费用、识别准确率或吞吐。
- [源码万篇压测](qa.md#ocr-scale-retest)两条路径各完成 10 万页合成资料，另核对单本 5,000 页中断续传和失败片重试。[回归与适用边界](qa.md#开发源码实施复核) · [人工验收](acceptance.md#alpha29-大批量-ocr)待确认。
- 正式桌面导入和全目补 OCR 支持[大清单分段处理](behavior.md#来源检查与受理)，以一个提交编号跨段控制。补缺自动跳过已齐全的文献。未改库结构。
- [滚动 OCR](models.md#调度与网络重试)按需准备分片，隔离单页超限和服务故障。旧库可以在库管理[补建请求历史索引](usage.md#large-library-maintenance)，不会自动改库。
- [OCR 恢复](models.md#任务中断与恢复)共用目标范围校验，保护已校页。全目可重试仍符合条件的失败替换，未决请求须先核实。详见 [QA](qa.md#ocr-scale)。[Alpha29 实包复验](archive/web2.md#desktop-alpha29)使用隔离合成资料。

### Alpha28 大库向量查询

本地排名与展开按来源页取页码。桌面在核实有效向量后允许边统计边查，待补名单仍要求完整统计。无须重建原有向量。定位时延后处理[翻页期间的外部刷新](qa.md#test-reader-003)。具体见 [QA](qa.md#core-vector-018) 与[人工复验](acceptance.md#alpha28-大库向量查询)。极大向量集、慢磁盘或网络仍可能超过原有时限。

### Alpha27 入库与补向量

- [导入工作台和全目补处理](usage.md#vector-ingestion)提供本地试算，补处理可按原件选页。大库分批核对待补篇目。沿用当前检索索引时保留其输入预算。补处理不自动启用日常入库向量化。
- [向量任务](models.md#文本切块与覆盖)可复用有效块，按服务能力并发处理。命令行可[只处理本次新增的批量文本](cli.md#bulk-text)或[试算和恢复既有文献的补向量任务](cli.md#embed-preview)。
- 未知的扫描页正文不进入预估。没有自动为既有资料库补向量，单篇大文献、缺少辅助索引或频繁写入仍可能影响核对耗时。自动证据见 [QA 清单](qa.md#core-vector-017)，[人工复验](acceptance.md#alpha27-入库和补向量)待确认。

### Alpha26 全目排序

- 修复[大库恢复排序时的超时](qa.md#gui-search-020)。全目按已采用正文核对页数、OCR 和向量完成状态，著录字段可独立加载。启动时恢复上次成功保存的内置排序、方向和每页条数。
- 缺索引或需要核验大量分块正文时仍可能等待。可查看[排序进度和恢复操作](usage.md#catalogue-sort)。无需升级结构，不会自动改动资料库。人工复验待确认。

### Alpha25 维护与编目

- 库管理可直接[检查和维护索引](usage.md#large-library-maintenance)。[旧库开库](qa.md#core-lib-006)不再因缺少页状态索引读取全部正文。深检按阶段反馈，使用一致性副本验证大库。并行对照、适用范围和计时见[压力测试](qa.md#test-search-003)。
- 全目检索栏可收起。检索结果字号和行距与阅读偏好分开设置。文献管理可选[OCR 用量试算](models.md#ocr-usage)，并按题名搜索任务。试算不能代替账单。
- [批量编目](usage.md#catalogue-tables)支持表格比对、档案层级与多来源对应。新增[证据预览](cli.md#page-evidence)，选定候选后才补空并写入备注。向量检索增加著录条件。前台 CLI 可以分次提交导入并控制当前命令行队列。
- 以上更新保留结构 17，自动测试和用户验收分开记录。可在[QA 清单](qa.md#问题总览)查看各条状态。

### Alpha24 大库维护更新

Alpha24 已修复[大库审计](qa.md#scale-audit)涉及的原件独立保存、编目回滚、旧分词重建、检索统计和向量接口问题。已使用同盘目录批量导入的库先[检查硬链接和索引](usage.md#large-library-maintenance)。打开旧库只提示维护，不自动改写数据或补建索引。自动验证范围见[修复后压力测试和回归](qa.md#scale-retest)，用户人工验收待确认。

## 当前能力

| 工作 | 当前可用 | 操作与边界 |
| --- | --- | --- |
| 导入与任务 | 选择或拖入即检查，默认按篇自动入队。目录可按文件、直接子目录或整个目录分篇。PDF 可本机提取可靠文字层。随包 CLI 新增 `import preflight/plan/submit/bulk/meta-batch`，支持[目录／ZIP 文本并发入库和批量编目](cli.md#bulk-text) | [批次控制、失败重试与恢复](usage.md#桌面操作)。未确认的远端提交需先核实；大语料批量导入使用[随包命令行](cli.md#入口与外部-agent) |
| 整理与检索 | 手工建目、自定义字段、正文版本、全文与字段检索、向量检索、条目时间。支持独立片段排名及[检索空间与快速索引](usage.md#structured-search) | [查询与筛选](behavior.md#查询选择与状态)。区分出版年、条目时间、页面记载年代。当前源码结构 **19** |
| 阅读与校对 | 多标签、分栏、原件对照、命中定位、校对草稿、上一版本、目录、书签、页码和标记 | [阅读与原件](usage.md#3-检索阅读与原件)。单页原书页码需显式保存 |
| 引用与文书 | 单页引用和出处、书目导出、Zotero 关联及批量导入分类、Word 引文交接 | [引用与导出](usage.md#5-引用与导出)。Zotero 需配套桥接插件，WPS 适配另行安排 |
| 库维护 | 分阶段体检、索引补建和重建、快照、恢复、目录 CSV、迁移、独立复制、加密归档删除与还原 | [库维护](behavior.md#库维护)。删除文献与归档删除整个库是不同操作 |
| 模型 | OCR、文本向量、可选辅助切分和重排。多模态向量仍限连接与合成测试 | [模型配置与正文外发](models.md#retrieval-services)。本地模型和 Ollama 暂停。CLI 问答另用库级配置 |
| 自动化 | [独立 CLI 与只读 MCP](cli.md#入口与外部-agent)共用业务核心。[水渠插件](cli.md#codex-plugin)支持研究、编目和标注、导入导出、模型处理和库维护。另含[档案 Agent 接口](cli.md#archive-agent) | 默认不授予写入和模型外发权限。插件只封装选定操作 |

## 开发进度与验证边界

以下为 Alpha23 标签包之后、已纳入 Alpha24 的六阶段工作。提交代表实现进度。各次测试的环境和覆盖范围见[阶段证据](archive/web2.md#development-stages)，按功能核对的剩余事项见[更新计划](roadmap.md#当前优先级)。

| 阶段 | 已提交的变化 | 尚待确认 |
| --- | --- | --- |
| <a id="stage1-vector-fixes"></a>1 · 向量检索 | `008ba38` 修正筛选、覆盖和定位，加入本地上下文扩读及 84 题离线评测 | 真实模型检索质量、跨页年代策略 |
| <a id="stage2-item-time"></a>2 · 条目时间 | `5c7d25d` 新增[迁移 017](../migrations/017_document_times.sql)，每条文献可保存一个时间或区间 | 真实资料上的跨版本时间一致性和人工确认 |
| <a id="stage3-agent-cli"></a>3 · Agent 与 CLI | `83ccd0d`、`52d6058` 提供 10 个只读 MCP 工具、11 个 CLI 命令组和桌面出处定位 | 外部客户端联调与人工核验实际出处 |
| <a id="stage4-field-testing"></a>4 · 研究流程 | `5e83a5c` 跑通隔离合成基准，修正 PDF 文字层、删除前草稿检查和库操作预检 | 真实业务、云服务及文书联调 |
| <a id="stage5-ui-overhaul"></a>5 · 界面 | `8b4703b` 重整库管理与设置。`ac4edbd` 收起快照列表并移除重复 CLI 说明 | 用户桌面复验与物理系统缩放 |
| <a id="stage6-windows-distribution"></a>6 · 分发 | `e46430a` 加入运行库、许可、SBOM、包内容检查及便携构建流程 | 干净 Windows 10/11、应用签名和分发验收 |

## GUI 规范与落地状态

[GUI 规范入口](gui/README.md)列出正式页面标准、组件用法和接入范围。[开发检查](development.md#gui-checks)区分增量结果与正式达标。页面复验与剩余问题见 [QA 清单](qa.md)。

## 待完成与待验收

- 2026-10-06 的[合成工作台确认](archive/electron-web1.md)和 2026-11-10 的[普通检索验收](acceptance.md#检索更新验收2026-11-10)各有明确范围。其他功能按[当前验收](acceptance.md)逐项记录。
- 桌面逐页年代编辑、文献标签管理、批量纯文本引用和正文 Markdown 导出仍按[后续安排](roadmap.md#暂缓和另行安排的工作)处理。条目时间、单页引用和目录导出已可用。

## 下一步

按[后续核对清单](roadmap.md)复验端到端研究流程、桌面操作及便携包，记录未覆盖环境。安装和正式 Beta 条件统一见[发布门禁](../RELEASE-CHECKLIST.md)。
