# 开发指南

本页按开发任务组织架构、接口和验证方法；当前源码与交付身份见[项目现状](status.md#当前源码与交付)，版本与构建追溯遵循[版本规范](versioning.md)。实现、自动验证和人工通过分别记录，历史计数不能当作本次结果。

## 按任务查阅

| 开发任务 | 先读与实现入口 |
| --- | --- |
| 配环境、启动或选择待测构建 | [环境与启动](#环境与启动)、[验证方法](#验证方法)、[打包说明](../packaging/README.md) |
| 修改 GUI 页面与基础控件 | [设计规范](gui/design-system.md#page-standard) → [参考范式](gui/patterns.md) → [接入范围](gui/replacement-plan.md) → [强制检查](#gui-checks) |
| 修改导入、队列、历史或恢复 | [任务与维护接口](#作业历史和大文件处理)、[导入调度决策](#导入提速与模型热切换2026-10-22)、[行为约定](behavior.md#导入任务与后台) |
| 修改全文、词次或片段 | [查询读取](#检索结果读取与预览)、[共用表达式](#检索表达式)、[查询语义](behavior.md#全文表达式) |
| 修改阅读、校对、原件或草稿 | [阅读架构](#侧边阅览工作区技术方案)、[阅读契约](behavior.md#多标签阅览与原件) |
| 新增模型或修改连接与凭据 | [模型实现入口](#模型服务目录与协议)、[模型配置](models.md) |
| 修改 Zotero／文书桥接 | [现行桥接与取舍](#zotero-citation-integration)、[加载项源码](../integrations/zotero-bridge/)、[使用方式](usage.md#zotero-batch-import) |
| 修改 CLI 或外部 Agent 接口 | [共享核心与窄接口](#架构与入口)、[CLI 参考](cli.md)、[Agent Skill](../integrations/agent-skill/SKILL.md) |
| 评估时间抽取、混合检索或存储替换 | [LLM 抽取](#llm-literature-extraction)、[RAG 研究](#rag-retrieval-research)；实施顺序与授权见[路线图](roadmap.md) |

具体 QA 问题先在[集中清单](qa.md)查重；登记不等于授权修复。用户操作、业务语义、模型规则不在本页重复定义。

## 环境与启动

当前包要求 CPython `>=3.11,<3.12`，Windows 使用 x64；Node.js `>=24,<25`，npm 以 `web/package.json` 的 `packageManager` 为准。Python 依赖清单和 npm 锁文件是实际版本来源。

```powershell
# 仓库根目录
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e '.[dev]'
Push-Location web
npm ci
Pop-Location
.\.venv\Scripts\python.exe -m gui --dev
```

`--dev` 强制使用当前开发宿主和 Python。普通 `python -m gui` 按 `gui/electron_launcher.py` 的白名单顺序寻找已有构建，不按目录日期选最新版；找不到才走开发宿主。`--library <路径>` 只显式打开已有库，`--demo` 用合成资料。启动不创建或升级库，旧进程也不会因构建自动换版。

Electron 不需要 Qt。旧 Qt 回归按需安装 `.[gui]`，旧本地向量回归按需准备 `.[rag]`／`.[rag-st]`。本地模型服务的暂停边界见[模型配置](models.md)，安装 SDK 不等于恢复服务，不为普通开发下载真实权重。`SK_RUNTIME_DIR` 指定隔离可写运行目录；测试还需隔离 Electron user data，不能复用个人配置。

## 架构与入口

```text
Vue / Pinia → 窄 preload → Electron IPC → 版本化 JSONL → Python sidecar
                                                       ↓
CLI / stdio MCP → 共享应用服务与 src 业务核心 → SQLite / storage
```

<a id="L47"></a>

| 层 | 当前入口与维护职责 |
| --- | --- |
| 安装与开发入口 | `shiliao_kb/{cli,app}.py`、`gui/__main__.py`、`gui/electron_launcher.py`；随包 sidecar 顶层另分派 `--cli`／`--mcp` |
| renderer / Electron | `web/src` 管页面、草稿和会话；`web/electron` 管安全协议、授权、媒体、单实例、托盘和 sidecar；renderer 不直接访问文件系统／数据库 |
| 应用编排 | `gui/electron_sidecar.py` 按串行业务、控制、正文、向量、Zotero 分派；`desktop_service.py`、`document_imports.py`、`task_queue.py` 组织库会话与后台任务 |
| 共用核心 | `src` 管仓储、FTS、导入、模型、阅读、版本、快照与检索；查询已下沉 `src/catalogue_service.py`，旧 `gui/catalogue_service.py` 仅兼容 re-export |
| CLI / Agent | `src/cli_parity.py` 直接复用核心和既有应用服务；`src/mcp_server.py` 提供白名单资料库的只读 stdio 工具；统一错误由 `src/service_errors.py` 映射 |
| 数据结构 | `migrations/*.sql` 递增迁移，当前值见[源码与交付](status.md#当前源码与交付)；普通打开、检查、创建和备份升级分开 |

软件版本、资料库结构和模型配置格式独立编号。配置以 `tomllib` 读取、`tomlkit` 保留注释写入；已应用迁移不改写。

## 接口与维护边界

- GUI 直接调用应用服务，不解析 CLI 输出，也不暴露旧 Qt `Library`。JSONL 协议为 1、单帧 4 MiB；stdout 只传协议，日志／第三方输出走独立通道，失败返回结构化错误。
- sidecar 在 60 秒窗口内最多自动恢复一次；在途请求失败，写请求不重放。generation、请求修订、页面 UUID、正文版本和媒体授权分别拒绝过期操作。
- Windows 顶栏由 [DesktopMenubar](../web/src/components/DesktopMenubar.vue) 与系统控窗区拼成一行。业务菜单使用原有状态和授权接口。编辑、缩放、全屏和关窗经 `windowMenu.run` 交给[宿主白名单](../web/electron/window-menu.ts)，主进程核验发送方，拒绝任意方法名。帮助视图边界按主窗口缩放比例换算。
- 标题栏订阅原生窗口进入和离开全屏事件，再查询当前状态。初始查询结果不得覆盖已收到的切换事件。Windows 全屏时仍可能报告原生控件预留区可见，不能以此决定按钮显隐。
- [滚轮缩放](../web/electron/wheel-zoom.ts)在主界面和内置帮助的隔离环境捕获 Ctrl 滚轮。帮助只加载这份独立预加载脚本，不暴露主程序接口。每个视图只接收自身主框架发来的两个缩放动作，复用主窗口缩放档位。标有 `data-local-wheel-zoom` 的原件视口负责自身缩放。
- Electron 使用 `app://renderer/`、sandbox、contextIsolation，禁止 renderer Node 能力；默认拒绝外部导航、新窗口和权限。测试 CDP 仅在受控测试环境开放。
- SQLite 写入遵守事务、线程门禁和跨进程库锁。HTTP、暂停等待及进度通知在短事务外；恢复先拒绝新请求、排空句柄再使旧引用失效。状态读取不加载模型。
- 新云业务按“来源门禁 → 短库锁”组织登记、逐页正文、向量准备／批次提交／索引发布。提交前重查来源归属、完整正文清单与版本；同源等待不能占满云任务额度。旧 CLI 粗锁兼容路径遇来源冲突应及时 busy 退出，不能倒转锁顺序。
- 任务受理 IO 不持 TaskManager 调度锁；受理预留计入上限，事务成功后才公开。停止期间关闭受理；跨停止代次的在途受理取消落库而不启动 runner。
- 任务控制意图、进度、中断标记在库锁和 `BEGIN IMMEDIATE` 内合并；控制命令有序，锁竞争先回应会话状态并标 `intent_pending`，退出排空持久写入。OCR 通知携带已提交 page_id，按物理范围幂等计数，不累加重试次数；文件字段原子合并，避免解析更新覆盖暂停／取消。逐原件 `ocr_complete` 结束该阶段控制，向量阶段独立运行。
- `import.pending` 返回 generation 绑定的安全摘要；`import.retry(job_id, options)` 校验原件哈希、物理范围、谱系、冻结配置及未知重发决定；`import.dismiss` 只改提醒。重复重试复用同谱系活动任务，缺失范围不退回全库。
- `task.concurrency`／`task.set-concurrency` 接受自动或 1–4 的窄 DTO。Electron 原子保存用户级 `task-settings.v1.json`，每次 sidecar 启动重应用，保存失败回滚内存；不重放任务，不改模型共享额度。
- 凭据不得进入日志、公共 JSON、示例或明文快照。服务连接修订和向量空间身份分开；迁移不悄改旧文件或代选模型。Nuitka standalone 和固定可信 worker 的构建边界见[打包说明](../packaging/README.md)。

### 索引维护与体检

交互开库和普通状态刷新按目录核对登记原件，密集目录只列举一次。数据库大小按 SQLite 逻辑页计算，包括尚未写回主文件的 WAL 页。达到 512 MiB 且缺少 `idx_pages_meta` 时，`counts` 继续返回文献、采用版页数和文件数，`deferredCounts` 列出本次未统计的 `pending_pages` 与 `pending_ocr_pages`，调用方不得将缺省值视为零。需要判断 OCR 范围的续传仍显式读取准确数量。补建后下一次状态刷新恢复这两项统计。

[维护任务](../gui/library_maintenance.py)绑定开库代次。索引预检和校验先返回任务回执，补建和重建使用预检签发的不同令牌。确认写入前排空正文读取，验证数据库与 WAL 身份，经库外门禁串行写入。每次重新分词提交时同步持久化新分词标记，最后在同一事务重建并校验 FTS5。使用说明见[旧库维护](usage.md#large-library-maintenance)。

[深度体检](../src/doctor.py)和普通只读检查共用[一致性来源](../src/library_inspection.py)。能冻结文件时按块复制数据库和已提交的 WAL，存在活跃 WAL 写端时改用 SQLite 在线备份。FTS5 特殊校验命令仅在临时副本执行。副本达到 128 MiB 时，以三个独立连接并行执行 `integrity_check`、`foreign_key_check` 和 FTS5 外部内容比对。之后核对向量长度、作业和原件。登记原件达到 128 件时，最多四个线程按每批 128 件读取摘要，仍按原登记顺序汇总。未降低快检或深检的既有检查项。

[阶段进度](../src/maintenance_progress.py)在任务层沿用 `completed/total` 表示完成的阶段数，`maintenance_detail` 另给当前计量、单位和已用时间。并行阶段按实际完成顺序计数，阶段耗时为相邻完成事件之间的墙钟时间。数据库长查询使用 SQLite 进度回调响应取消，进入不可打断的文件交换阶段后沿用原提交门禁。CLI 体检 JSON 保留全量细节，桌面大清单保留总数及前 50 项。

<a id="upgrade-snapshot"></a>

[升级前快照](../src/backup.py)沿用格式 2 与分盘预检。能冻结独立数据库且没有非空 WAL 时，保持冻结直至数据库成员写完，直接流入 ZIP。其余情况从 SQLite 一致性视图在线备份。压缩级别为 1，PDF、JPEG、ZIP 等按扩展名原样写入。手动备份沿用原压缩策略。[自校验](../src/snapshot_verify.py)读回每个成员并复算摘要。通过摘要的临时数据库达到 128 MiB 时，两个独立的只查询连接可在回读其余成员期间检查完整性和外键。线程退出后再试迁移，全部通过才发布快照。

[升级进度](../src/upgrade_progress.py)复用维护任务事件。`maintenance_detail.eta_seconds` 估计整次剩余秒数，`step_eta_seconds` 估计本步剩余秒数，未知时为 `null`。计量满一秒后按本步平均速率外推，未开始的读写按本次吞吐和各类文件体积估算，扣除预计重叠的校验时间。估计不参与完成判定。[步骤与提交边界](behavior.md#upgrade-job)

[容量估算](../src/capacity.py)按实际卷合并同时存在的中间物。快照按未压缩体积、数据库副本及校验暂存预留，恢复到已有库另计原库预备份。导入把未完成队列中未复制的原件计入，正文和索引增长按输入字节、页数估算。实际压缩率、并行外部写入和 OCR 结果不可预知，运行阶段仍要处理磁盘不足并清理未发布产物。

### 作业历史和大文件处理

[迁移 016](../migrations/016_task_history.sql) 保存作业摘要、恢复链与归档索引；历史分页只读摘要，补处理明细由本次进度和日志生成，归档在写事务重验预览范围，恢复沿用原作业身份。

PDF 预检用锁定 PyMuPDF 直接打开 Unicode 路径，同批同内容复用页数，原生调用仍受锁保护。MinerU 结果按块下载到临时文件，重试从零开始；ZIP 仅读结构化成员，成功／异常／取消均关闭临时文件，单 JSON 成员仍有 64 MiB 上限。不能据此宣称 Range 续传、完全流式解析或无界大结果已支持。

[OCR 用量](../src/ocr_usage.py)将创建尝试、结果状态和缓存复用的最小计数写入现有作业日志。按提交批次汇总，不展示上传地址、密钥或正文。页码估计沿用物理范围与本地文字提取分支。计费边界见[模型配置](models.md#ocr-usage)。

[命令行前台队列](../src/cli_tasks.py)复用桌面调度器。同一用户的 CLI 用运行目录中的独占锁和短期请求文件转交队列查询、暂停、继续和取消。请求绑定会话并限制有效期，不能通过此通道提交新的模型任务。导入确认、删除字段和页内证据另用[短期凭据](../src/cli_previews.py)，核对库身份和被操作对象。

### 正文版本和维护接口

`catalogue.admin` 管本库字段、条目与正文版本，`library.maintenance` 分派维护任务；宿主经选择授权传路径，后台以任务序号回报。[迁移 015](../migrations/015_document_versions.sql) 按版本及页身份保存正文，连接级选择把旧页序读取限定到采用版，历史修订按内容分块压缩。整库操作经规范路径门禁、同盘暂存、验证后发布。具体行为见[库维护](behavior.md#库维护)，不能绕过预览／确认令牌。

条目时间由 `src/item_time.py` 与第 17 号迁移维护，独立于出版年、Zotero 日期及按正文版本隔离的页面年代；CLI、全目与向量过滤共用它，不用一个日期字段表达三种时间。

## 模型服务目录与协议

[服务目录](../src/model_access/services.py)为桌面与 CLI 提供同一预设；[平台目录](../src/model_access/preset_catalog.py)组织类型、协议、品牌与型号。前端平台键只区分品牌，实际保存独立类型、协议、品牌和地址；模板 ID 不作为库级选择。

[云客户端](../src/model_access/cloud_protocols.py)共用凭据、并发、取消和安全错误。[OCR 请求](../src/model_access/ocr_endpoints.py)、[百度](../src/model_access/baidu_cloud_ocr.py)和 [LlamaParse](../src/model_access/llama_parse.py)分别承接同步／异步协议；[向量](../src/model_access/embedding_endpoints.py)核对数量和实测维度；[多模态／重排](../src/model_access/auxiliary_endpoints.py)已有类型与固定测试输入，但不代表业务召回已调用它们。能力、外发与凭据规则只维护在[模型指南](models.md)。

### LLM连接测试

`llm` 复用 schema3 服务／凭据目录，没有新增聊天 RPC 或入库业务 LLM 选择。`CloudLLM` 只承接兼容文本请求，复用 CloudHTTP；同步生成 POST 不标可重放，不沿用旧 CLI 的响应格式降级重发或响应片段回显。`service_test.py` 只发固定合成短消息，不初始化 OCR 恢复库；测试状态不承诺恢复生成请求。旧 CLI 问答仍读库级配置，相关问题在 QA 跟踪，见[LLM 边界](models.md#llm连接配置与测试)。

## 检索表达式

权威 AST 为 [search_expression.py](../src/search_expression.py)，`textnorm.build_match` 委托它生成转义 FTS MATCH；CLI 逐页／聚合／计数和桌面共用。近邻布尔组按有限分支展开并保持同页距离，完整中文／混合原子的 literal_filter 同步用于正向、排除、安全锚点和高亮；英文单词内部及引号不误认运算符。

Vue 提前校验和合成解析共用 [search-expressions.json](../tests/fixtures/search-expressions.json)，不能替代 Python／SQLite。真实召回由 `tests/test_search_expression.py` 验证，迟到响应／草稿／勾选由 `realCatalogue.test.ts` 验证。用户语义与预算见[全文表达式](behavior.md#全文表达式)。

[全文索引维护](../src/fts.py)通过按页分批更新派生列续跑。`ocr_text_seg` 首字符 U+2063 为当前分词标记，`unicode61` 将它识别为分隔符。U+E000 前缀把补充汉字词与位置词分开。`match_parts` 同时生成 MATCH 和字面校验，旧页遇位置条件时按主词流核验。`idx_pages_legacy_seg` 标出待重新分词页，`idx_pages_eligible` 仅收录已完成且非空白的正文。两者及覆盖索引通过[显式维护](cli.md#备份检查与模型管理)补建，不改已应用迁移。

## 检索结果读取与预览

[全目状态排序](../src/catalogue_status.py)在默认采用版范围从 `document_versions` 按版本查页。页数使用版本与页码的唯一索引，OCR 优先用 `idx_pages_meta`，非空已完成页复用 `idx_pages_eligible` 的原谓词。未指定向量空间也要识别整篇空白。分块覆盖从活动跨度定位正文，核对哈希并合并相交区间。显式版本选择和旧连接保留原视图语义。

桌面全目对 `catalogue.query` 显式启用 `sort_progress`。慢路径在文献批次之间返回 `sortPending`，不发布局部列表。`order` 表示 OCR 或向量化的全局顺序，`rows` 表示任意排序下的本页状态。批次按采用版页数再拆分，以 2,048 页为目标，单部文献不拆。每批后检查 1.5 秒时间预算，每个请求保留 20 秒上限。每个稳定提交和向量空间最多缓存两种排序各 20 万个布尔值，以及一份未完成的 ID 列表与请求摘要，不跨批保留读事务。重试验证快照、进度和请求代次，最终重查全局结果。单批或单篇超大正文仍可能超时。[调度器](../gui/electron_sidecar.py)将 `catalogue.admin` 的 `fields` 操作送入读池，查询继续串行，超时通过 `reader.cancel` 取消排队或执行中的查询。编目写入与导出不走重试通道。

| 热路径 | 实现与不可省略的校验 |
| --- | --- |
| SQL 查询 | `gui/catalogue_query.py` 用 materialized CTE 保存全文行的页地址与有效 MATCH rank，在 SQL 求集合、页数和最佳页；正向全文且无外层 OR 才用安全 FTS 锚点，元数据 OR／文献 NOT／等于／前缀／年代保持等价分支，不构建全库 Python 页集合 |
| 状态与片段 | 只补当前结果页／`catalogue.records` 指定 ID，覆盖排序仍核全部匹配对象。512 篇有界状态缓存以持久监视连接提交 token＋空间为键，读快照前后 token 不同不共享；新连接 data_version 不能单独当版本。优先用 ocr_text_norm 定位后只转换短原文，缺归一值走兼容回退 |
| 兼容页预览 | `reader.hit-pages` 在同一只读事务核库 UUID／generation／文献／修订和明确的 1–20 页，不重召回全库；missing 明示。旧 `HitPageList` 每组十页、每批五页，现代入口已改章节／段落导航 |
| 词次与章节 | `src/search_sections.py` 用锁定 markdown-it-py 解析 CommonMark 块／表格行，保留码点与标题路径及源码间隙；次数不用合并高亮范围推导，中文完整词和非中文搜索词流与真实查询一致 |
| 派生统计 | `gui/search_analysis.py` 经可取消 `reader.analysis`／`hit-analysis` 进入读池；前端串行统计，另一读线程保留翻页。摘要最多 8192 项／估计 64 MiB，段落元数据 64 份／32 MiB，不缓存正文；键含 generation、提交 token、查询、UUID／revision／页快照。批量排序总数另按库代次、提交标识、查询和文献 ID 保存，估计上限 48 MiB、16 组。分词小计最多 2,048 份或估计 8 MiB，可见行缺失时重算 |
| 界面提交 | 先用普通页结果，再补词次；次数全排序／同段筛选须完成目标，不能只排可见页。`HitSectionList` 每批 128 项读全部段落，Virtual 仅绘制可见行，逐处位置按需读取且重验 textVersion，同响应按页复用正文摘要 |

超过 512 篇的出版年时间轴按年份和 `count` 汇总，未给 `count` 时一行代表一篇。超过 32,768 篇的同页结果可用 `pendingMask` 表示尚未统计的 ID，按 `ids` 顺序从字节的低位开始计数。排序准备仍给出独立的 `pendingIds`。大批次用 `termTable` 和 `termRefs` 共享词名，每篇只保存非零项。`reader.analysis` 和全目仍执行原有响应字节上限。CLI、MCP 及导出走同步批量统计。

现代 `DockedHitNavigator`／Resizable 保持阅读会话挂载，宽栏独立保存 `readerHitWidth`，窄栏上下排列。段落批读核 offset 前进、去重和同提交快照；隐藏／取消不拼迟到批次。小 Markdown 位置用投影码点和视口内 Range 滚动，避免 scrollIntoView 滚动全部祖先。双击结果复制已应用查询至独立持久标签，无正向命中的元数据／排除分支普通阅读。

跨 IPC 使用 `cloneQuery` 和独立页数组，隔离 Pinia Proxy，单测实际 structuredClone；按需片段原生用例需超过预载及一组（原样本 14 页），不能只测预载两页。无关数据库写入仍会使内存统计失效；全目独立查询会话、持久增量统计读模型、KWIC 和外部全文引擎未实施。`SearchResultList` 是用户撤销的 R2 历史，不再恢复为当前布局。

### 向量查询与外部 Agent

[桌面查询](../gui/vector_service.py)对分块索引启用 `query_preflight`。同一库、提交、向量空间及筛选的完整统计可复用。缓存未命中时先按范围、年代、维度、来源哈希和正文区间查找可用块，查询回包的 `coverage` 可为 `null`，覆盖数字与待补名单由 `vector.status` 提供。进度回包可携带已核实的 `queryBinding`，只含空间和服务公开信息。提交仍复核绑定，编码期间库有提交则在排名快照内重验。日志只记录准备、编码、排名各阶段耗时和完成状态。

[排名与展开](../src/vector_search.py)先由采用版限定块集，按首个跨度的页 ID 直查主表，同时校验版本和文献。圈定时先限制块集再读向量。兼容无辅助索引的库和旧版页表。用[查询回归](../tests/test_vector_query_plans.py)对比增加无关页前后的 SQLite 虚拟机指令量，并核对代表片段、旧版排除和来源失效回查。

`src/vector_search.py` 保留当前块／旧页索引分流、过滤后召回、正文版本及空间校验。覆盖摘要以库 UUID、db_epoch、索引类型、空间、过滤与范围为键，32 项 LRU 返回深拷贝。`get_chunk_context` 本地扩读去重相邻重叠，遇范围、版本、空隙或失效边界停止。真实模型效果与 ALL-spans 取舍另见[研究决策](#rag-retrieval-research)。

**片段排名。** [检索核心](../src/vector_search.py)保留文献榜的每篇 4 个候选和失效回查。[片段检索](../src/vector_retrieval.py)在文献聚合前分流。向量先评分，再分批核验候选的正文位置。首批读取 100 个候选键，不足 50 组时继续补位，直到凑足或耗尽。折叠规则与计数见[向量检索模式](behavior.md#向量检索模式)。

**桌面片段切换与预览。** [向量状态](../web/src/stores/vectorSearch.ts)按已提交查询的文献或重叠组读取 `vector.passages`。文献榜的最佳片段可能再次出现在首批中，翻批偏移按实际返回条数递增，界面序号按去重后的条数计算。桌面行内扩读复用[阅读器页面缓存](../web/src/readerData.ts)，按 [来源区间与正文版本](../web/src/domain/vectorPreview.ts)截取采用版正文，独立于邻块接口 `get_chunk_context`。极长来源页仍需分批读完该页，界面展示的字数不代表底层读取量。

**索引空间。** [迁移 018](../migrations/018_vector_spaces.sql)登记有已知绑定的空间。原始切块的 `space-v3` 标识不变，结构化配方另计策略版本和可选辅助模型身份。[按结构细分](../src/structured_chunks.py)核对正文与版面，复用原有块、页跨度和向量表。试算仅本地执行。细分任务受理与[选择现用空间](../src/vector_spaces.py)分离，切换不改入库开关。旧版缺失绑定的空间不通过猜测重建配置。

**本机加速。** [矩阵副本](../src/vector_acceleration.py)保存连续单精度原向量、原文位置键和同分排序序列。先试算磁盘，写临时文件、回读校验，再核对库身份和持久代次并原子发布。首次读取核对完整摘要，后续按文件身份、修改时间、长度与摘要复用校验结论。未发生变更时，覆盖统计可从同一发布代次取全库向量数。页面完整覆盖仍需核实原文和所有有效跨度。

**两种矩阵读取。** 快速路径对已验证的单位向量直接点积，稳定选择前 256 个位置，按需排序余项。精确路径重新核实各批原向量的范数，完整稳定排序。两者都按实际文献筛选遍历有效行，独立计算增量，取消及返回前释放文件映射。SQLite 原表路径独立保留，按批排序轻量键后归并。缺失矩阵、校验失败及跨页年代约束使用原表。

按空间合并最多 1,024 个不同变更块，先排除副本中对应旧行，再从同一 SQLite 快照读取有效新增和更新向量。采用版切换、变更超限、记录缺失或无法确认归属时转回原表。快照不依赖副本，恢复后按当前库重新校验。独立复制、归档及恢复清理只识别约定的派生文件，保留其他资料。

**全文与向量。** 混合路径在采用版按 FTS5 BM25 取候选页，复核每个关键词的原文位置，只为包含该位置的有效块计票。首批向量候选和全文候选上限分别从 100 开始。用倒数排名融合，常数取 60，每路每段只计一次。无法映射到向量块时提供带原始页范围的全文证据。未另建片段级全文表。CLI 问答仍保留自己的检索和引用逻辑。

**候选重排。** [辅助服务](../src/vector_ai.py)在释放排名读快照后才调用。相同原文范围去重，按已授权的窗口重排，再折叠、补位并回查版本。拒绝不完整、重复或越界的返回序号。失败不混用两套分数。重排服务和向量服务的绑定、用途及发送范围分别确认。

桌面请求的 `rankBy` 对应 Python `rank_by`。结果以 `hitId` 区分同篇多行，展开文献和展开组分别使用 `docId` 和 `groupId`。会话按已提交的排名方式验证缓存请求，按组展开复核代表及该批成员的原文版本。CLI 和只读工具的[输出与展开约定](cli.md#vector-ranking)独立于问答检索。回归见[片段榜](../tests/test_vector_passage_ranking.py)与[CLI、MCP 对照](../tests/test_vector_passage_cli_mcp.py)。

`src/mcp_server.py` 用标准库 stdio JSON-RPC，独立协议 fd 避免子进程承接输入管道或 jieba／OpenCC 污染 stdout。单个工作线程按序执行工具，读帧线程可同时处理取消、ping 和工具发现。最多另排队 16 项。EOF 等待已接收请求，断管触发协同取消。独立服务仍只有十个只读工具，每次使用只读票据、`mode=ro` 和 `query_only`，拒绝隐式升级。契约见[CLI／MCP](cli.md)和 [Skill](../integrations/agent-skill/SKILL.md)。

两个[全文工具](cli.md#newspaper-search)在 stdio 连接内按需复用一个[只读子进程](../src/mcp_search.py)。超时或取消时回收该进程，下次搜索重新启动。每次打开独立事务，在该事务中核对插件绑定的库 UUID。直接调用 Python `call_tool` 时通过 SQLite 进度回调和 Python 检查点协同中止。向量会话和写入操作不进入检索进程。[MCP 查询](../src/mcp_catalogue.py)在分页之前做期号排序，在分段之前检查候选量。桌面仍用原有全年时间轴和统计预算。

[Codex 入口](../src/codex_plugin.py)根据[本地模板](../integrations/codex)生成 Codex 原生清单，绑定安装时的执行程序、工作目录和运行目录，复制五个技能与图标。源码使用当前解释器，便携版由同一个后端分派 `--codex-plugin serve` 和 `--cli`，只从[随包资源](../packaging/README.md)读取模板。库配置留在缓存外。[插件服务](../src/plugin_server.py)为每个别名保留独立研究会话。新增操作按[授权表](cli.md#codex-plugin)生成工具并在执行端复查。预览令牌只在进程内引用已冻结的操作。编目、导入、导出和备份由[受限命令调用](../src/plugin_operations.py)复用 `sk`，参数列表由服务构造。模型与高风险维护在进程内复用[处理快照](../src/plugin_processing.py)和[维护计划](../src/plugin_maintenance.py)。已进入提交的 CLI 子进程等待实际回执，不能通过中止进程模拟回滚。

[CLI 机器输出](../src/cli_json.py)在释放业务锁后统一发出结果，保留部分失败的统计。增加子命令时同时检查文本、JSON、参数错误和退出码。不要把私有路径、配置或原始错误回显给插件。

MCP 每次调用在新的只读快照中计算覆盖，不用不同连接的 `data_version` 作为共同缓存键。编码后按当前服务绑定重验筛选，排名和读取文献同属一次快照。会话翻片段时复核已排名文献的修订、标签、年代及活跃向量身份，调用核心扩读接口并附带定位链接。向量索引按文献和来源取页，按新块涉及的页反查需替换的旧块。

**逐篇变更跟踪。** [迁移 019](../migrations/019_vector_coverage.sql)在库内建立文献修订表。相关页、采用版、页年代、来源文件角色、活动块及其跨度和向量变化时，触发器在原事务中更新随机标记。回滚同时撤销标记变化，删除文献级联删除标记。向量本身和已有快速索引均无须重建。

**桌面统计缓存。** [本机缓存](../src/vector_coverage_cache.py)位于运行目录的 `cache/vector-coverage/`，按格式版本、库 UUID 和数据库文件身份隔离。每个文件至多保留 32 组统计，分别存放全库向量计数和[当前筛选适用的逐篇数据](behavior.md#向量检索模式)。校验绑定文献 ID、修订、统计类别和数值。缓存不含正文、向量、查询文字、凭据或原件路径。缓存文件不随资料库备份，缺失时可从采用版重新建立。

**增量读取。** `vector.status` 在只读快照中重新确定范围、核对修订，缺少有效计数时才读取对应的文献。按采用版页数分批，目标 2,048 页，单篇不拆，约 1.25 秒后在组间交回进度。每批完成即保存逐篇统计，续读核对库、数据修订、空间和范围。后端最多保留两个临时游标，不跨请求保留正文、向量或读事务。完整汇总按文献 ID 合并待补名单后应用数量上限。未变化时仍需读取修订和计数，首次核对、缓存失效、缺少索引或单篇特别长时仍可能等待。核对证据见 [CORE-VECTOR-014](qa.md#core-vector-014)。

入库和补处理共用 [文本块计划](../src/chunk_index.py)。相同清单按块检查已存数据，清单改变时从目标页反查原件和版本内可复用的精确输入。准备和发布均核对完整清单，中间写入仅在同一专用连接的 `PRAGMA data_version` 未改变时复用校验。其他连接一旦提交即重新核对。工作线程只执行[有界向量请求](../src/chunk_batches.py)，SQLite 写入由文献任务线程串行提交。首批、重试和覆盖规则见[模型说明](models.md#调用分片续传与文本块)。

`src/location_uri.py` 共用 `shiliao:loc/` 与既有 edition 定位编码；`sk open --locate` 与桌面定位弹窗复用验证，经 second-instance 唤醒，不把可复用数字 ID 当持久出处。

随包 `--cli`／`--mcp` 在 GUI stdout 重定向和 PDF 初始化前分派；`gui/pdf_runtime.py` 的一次性懒加载钩子让启动、纯文本及 MCP 文本路径不提前加载 MuPDF DLL。该运行时与分发验证见[阶段 6](status.md#stage6-windows-distribution)及[打包说明](../packaging/README.md)，不能用源码冒烟代替清空本机 Python 环境后的随包测试。

## 侧边阅览工作区技术方案

现代桌面采用领域阅读会话和共享基础控件；旧宿主／演示保留兼容路径。依赖实际版本以 [package-lock](../web/package-lock.json) 为准，资源许可见[第三方声明](../THIRD_PARTY_NOTICES.md)。

| 层 | 实现与边界 |
| --- | --- |
| 布局 | `panels/DockviewWorkspace.vue`：Dockview 独占分组／几何，Pinia 管每标签业务，不维护双布局树。采用 MIT 基础／Vue 包，未用 Enterprise pinned tabs |
| 正式正文 | `readerData.ts`／TanStack Query 共享不可变快照和请求；草稿、选区、撤销按标签隔离 |
| 原件 | PDF.js＋Panzoom，本地 worker／CMaps／字体／解码器随包；媒体不走 JSONL 二进制载荷 |
| 校对与 Markdown | CodeMirror 6 管权威源码和实例历史；unified／remark／rehype 净化与文字投影；长预览由 Worker 语义块索引＋TanStack Virtual 窗口化 |
| 阅读服务 | `src/reader.py`、`gui/reader_service.py` 与 `reader_drafts.py`；只接业务目标和白名单操作，不开放 SQL／磁盘路径 |

### 工作区恢复与资源生命周期

- `dockviewState.ts` 仅序列化标签身份、导航、位置与草稿 ID，不存正文、标记、撤销栈或草稿内容。v1 一次性转 v2 时保留原字节和 before-dockview 备份；坏 v2 保留并尝试 v1，不能覆盖唯一恢复源。
- 收起不销毁工作区；`renderer: always` 保持 DOM，按可见性暂停／释放重媒体。关闭、替换、切库及正常退出等待布局和草稿落盘，失败保留窗口／标签。浮动组、独立弹窗不属首期。
- 帮助原生视图和所有 Dialog／Popover／菜单沿用独立原因 ID 的对称抑制；Portal／高 z-index 不能替代宿主几何与可见性控制。

### 读页、取消与缓存

`reader.page` 读目标页＋轻摘要，不逐页全库 metadata／coverage／inspect_library；旧 catalogue.page 保留旧统计契约。正文在两个专用读线程各持连接、短事务、取消标记与 SQLite progress handler；控制取消不排在同步业务队尾，切库／退出取消旧 generation 并等连接释放，不把 DesktopService 全部并行化。

前端最多两个实际读请求，同页按消费者共享，最后一个离开才取消后端；超时也发取消。分块核目标、textVersion、总长与偏移前进，不能只靠丢迟到响应控制后台。默认 Query `networkMode=always`、`retry=false`、stale 30 秒、gc 5 分钟，关闭焦点／重连自动重取；64 MiB／100 页缓存，当前页优先，空闲预读相邻各一页。正式变更按页失效，可见时 data_version 识别 CLI 写入；脏正文只提示，不覆盖。刷新合并为单次在途，布局 500ms 防抖、最长 2 秒，只保留最新待写快照。

本地 PDF 用公开 PDFDataRangeTransport：HEAD 核长度／ETag，首取 16 KiB，后续按需分段并核范围、版本及实际字节；拒绝整份 200、截断和版本混拼，切换／关闭取消读取。平坦页树可能读分散元数据，不保证首屏只一段。宿主同 generation 复用不可变原件授权，文件变更／切库失效；组件关闭释放 canvas、worker 和渲染引用。

### 正式数据、草稿与来源

第 12 号迁移建立库／文献／页面持久身份、来源页、正式标记、上一正文与幂等回执；第 15 号迁移扩展正文版本。新页 PagePlan 固定 file_id／文献页／物理页。已有唯一映射优先，旧 OCR 连续完整单一扫描来源须核真实页数和摘要才能只读恢复对照；`source-map` 手工修正仍核同文献、原件哈希和物理范围，不按同号页猜配。编号标签、文献扫描页与原件页分开。

编号输入按当前页隔离；读取不制造修改，保存按钮唯一提交，切页丢弃该行未保存编号而不改正文草稿。批量 GUI 显式 `overwrite=false`，预览新增／替换／保留／冲突及首尾样例，令牌绑定目标、范围和原值，最多 4096 页；同标签不重复写，标签／卷期／书签显示及回执同事务提交。

正式保存带 page UUID、expectedTextVersion、commit_id；短事务原子提交正文、corrected、FTS、向量失效、上一版本及标记。冲突返回当前版本并保留草稿，回执避免丢响应后重写。正式“上一版本”只保留一个，不等于完整正文版本历史；恢复也是新保存。

自动草稿在用户 runtime 的 `reader/reader-drafts.v1.sqlite3`，按库 UUID＋实际路径＋页面 UUID＋draft_id 隔离，seq 拒迟到写，关闭 tombstone 防旧 autosave 重建；分块暂存不覆盖完整草稿，正式提交只清相应序号。runtime 写失败不把临时回退称已保存。完整快照含正式数据和标记，不含本机草稿；迁库不自动合并另一实际路径草稿。

接口以 `web/electron/reader-contracts.ts` 和 reader_service 白名单为准：identity／page／sources／alignment／map／changes、草稿与 commit／previous／restore、目录／书签／编号／标记、citation／resolve。目录与书签按 kind 分，修改按 ID；导入 PDF 目录明确选 file_id 后映射。删除签名纳入阅读变化，并检查未打开的持久草稿。

### 文本标记、命中与出处

正式标记保留原文 Unicode 码点范围、正文版本、exact／前后文、类型／备注及 resolved／needs_review／orphaned；DOM／编辑器 UTF-16 只在边界转换，不用归一文本或 HTML 偏移。相同范围／类型去重；删除携带正式快照，保存时同事务复核，外部备注或颜色变化拒旧意图。

Markdown 的 node.position 不是线性文字映射；实体、转义、代码空白与跨节点选区按净化渲染投影处理，语法符号／生成 UI 不当原文。CodeMirror 事务和撤销映射标记，无法唯一恢复时保留待核对状态，不猜相似句。内嵌图片只说明，未授权联网加载。命中高亮、用户选择和人工标记分别保存；脏正文标记随草稿，正式提交原子发布。

ReaderLocation 带持久身份、来源与选择器；citation 复用引用核心，支持本地链接、粘贴回跳和历史。纯扫描只保证已映射页回跳，不提供 OCR 字框叠加、扫描字级同步或 PDF 批注；正文变更使旧词框 stale。外部定位用前述已接入的 CLI／桌面通道，不推断有任意网页浏览能力。

### 长 Markdown 展示研究（2026-11-05）

已采用“全文语法索引＋语义块窗口”，保留引用定义、脚注、代码围栏与全局源码坐标。达到 64 Ki UTF-16 单元时优先源码；预览总源上限 5 Mi 单元，另受行数／复杂度保护，超大单块提供源码跳转，其他块继续。目录按可见状态提取，视图关闭释放 Worker／缓存，多页文本在可见会话复用读取与分页索引。

研究取舍：全量 DOM＋[content-visibility](https://drafts.csswg.org/css-contain/#using-cv-auto)只减布局绘制，不减全文 DOM／解析；[Markstream Vue](https://github.com/Simon-He95/markstream-vue/blob/main/docs/guide/performance.md)保留作节点窗口参考，未替换现有投影。依据 [CommonMark 全文解析](https://spec.commonmark.org/0.31.2/#appendix-a-parsing-strategy)、[CodeMirror 视口](https://codemirror.net/docs/guide/#viewport)和 [TanStack Virtual](https://tanstack.com/virtual/latest/docs/api/virtualizer)。

### 剩余验证与性能目标

继续用 10 万／100 万／500 万 UTF-16 合成无标题正文，叠加超长段落、表格、嵌套、文末引用与脚注，测首屏、暖读、持续滚动长任务、挂载量、选区端点、屏外命中、改宽锚点、关闭回收。文本目标原定暖读 50ms、未缓存 100ms、叠加负载 200ms；必须声明机器、构建、样本、冷暖和是否 p95，不能用 JSONL 往返代替绘制。

历史 16 KiB 归档包在 4KB 合成正文测得未缓存／缓存／负载 p95 为 33.4／16.5／27.7ms；200 页约 14.7MB PDF 首屏约 22.9% 字节及 40 轮媒体关闭采样，只证明该样本范围，不能推成任意文件或 native／GPU 总内存上限。具体历史测试、单次媒体值和未覆盖项保存在[阅读里程碑](archive/web2.md#侧边阅览工作区2026-10-25)；真实系统 DPI、供应商、长期负载和人工验收另列。

<a id="zotero-citation-integration"></a>

## Zotero 书目关联与 Word／WPS 桥接

当前为已接入的加载项路线，原 2026-11-10“仅候选、尚未连接”描述已失效。2026-11-22 用户将书目读写与文书预填统一到随包 Zotero 加载项，分书目关联／文书桥接分别交付。操作、兼容版本与安装见[使用指南](usage.md#zotero-batch-import)，用户语义见[Zotero 约定](behavior.md#zotero-batch)，问题与人工状态见 [CITE-ZOTERO-001](qa.md#cite-zotero-001)。

| 入口 | 维护职责 |
| --- | --- |
| `src/zotero_bridge.py` | loopback 客户端、字段映射、冲突／未决新建核实、稳定关系；HTTP／授权等待不占库锁 |
| 第 13 号迁移 | 文献 UUID 唯一关联与新建前预分配 key／请求日志；不用数字 ID／可变引用键／绝对路径作持久身份 |
| `gui/zotero_service.py`／独立 Zotero 执行池 | 白名单 IPC、取消和请求隔离；全目引用用 `ZoteroCitationDialog` |
| `integrations/zotero-bridge/src/bridge.js` | Zotero 内读写及 Word 预填，按实际白名单与写开关限能；`build_xpi.py` 排除原型脚本确定性构建 |
| `ZoteroBatchImportDialog` | 勾选快照，20 条展示分页，预览／写入每组最多 10 部；只送令牌、请求编号与 selected_ids，不回传整批字段 |

### 关联流程与稳定身份

绑定只存关系，不改任一侧字段；创建／更新先预览目标库、类型、字段与差异。以 libraryUuid／documentUuid、Zotero 实例、库类型／标识、itemKey、实际 URI、字段快照和受管理字段核对，实例变化、删除／合并、移库或权限变化先待核实。`users/0` 只是别名，不构造持久 URI。同题名不同版本不合并，多记录绑定一书由用户明确选择。

字段按 Zotero 类型 schema 校验：title／publisher／place／ISBN 直接映射；自由文本责任者先确认 creators，不按逗号猜姓／名，机构单字段；原作、出版、重印与形成日期区分；档案馆／全宗／档号按类型字段或受管理 Extra 段保留。保留完整外部快照，只改可靠且用户选定字段；结构化作者／卷期／DOI 等缺项不静默丢弃。BibTeX 可变键不是关系主键，CSL JSON 由 `src/cite.py` 生成。

### 接口、原型结论与恢复

- 加载项在既有 loopback 服务注册 `/shiliao/v1/*`，启动随机 token、退出清理；无／旧 token 401，带 Origin 请求拒绝。Python 显式绕过系统代理；401 仅重读令牌一次，继续核目标实例。
- 原型确认：Zotero 预设置新 Item key 时须初始化其新对象数据；本地 item.version 可能仍为 0 而 dateModified 已变，因此在同一 Zotero 事务按字段快照比对，409 保留外部手改值。创建前持久 key／请求，响应不明先查 key，不盲目重复创建；解除关联不撤销已完成外部写入。
- 只读群组拒写；未验证 Zotero 版本可读／查找，但拒写和预填并保留待处理请求。加载项换令牌后不放弃实例验证。用户既有 Zotero 同步可能上传新书目，不能把 loopback 等同永不外发。
- Alpha22 分类能力由 `collectionsEnabled` 声明，`zotero.collections` 返回分类键及逐级名称；预览令牌绑定分类／路径／库，提交复核分类和父级。新建在同事务设分类，已有绑定只追加成员，独立端点避免旧加载项忽略字段；未决核实同时核书目与分类。
- 原型在隔离 Zotero 9.0.5／10.0.8、Word 16.0.20625 上有各 33 项记录和后续 sidecar 8 项记录；它们是当时自动证据，后续白名单／XPI 以实际源码为准，不冒充当前重新验证。

### Word／WPS 桥接与未实施边界

Word 经官方 Zotero 文书引擎，仅为新建引文一次领取交接，状态为 claimed → prefilled → dialog_loaded → accepted → inserted 或 canceled；不改已有域、addNote／addAnnotations。一个请求一个活动事务，文档切换或结果不明须核实，不自动重放；书目成功但插入失败分别保留结果。自动测试核对过可编辑 CSL_CITATION、取消无残留脚注／域、刷新／参考文献／重开，不能用“打开对话框”代替条目预填通过。

桥接只传书目身份，不自动传阅读器选区、摘录或定位页码，不生成引用笔记；页码／样式由文书对话框处理。WPS 尚待具体版本和加载项的独立联调，可参考 [WPS-Zotero](https://github.com/tankwyn/WPS-Zotero)／[Zotero-WPSJS](https://gitee.com/wangrui5015/Zotero-WPSJS)，不由 Word 成绩推定支持。GUI 批量可读引用／正文导出、系统级出处协议注册不属此桥接已完成范围。

原先以 [Zotero 本地 API](https://www.zotero.org/support/dev/web_api/v3/local_api)读取、Zotero 10 临时写授权＋Server-ID 的候选已被加载项替代，不再要求开该 API；Web API／Better BibTeX 不是必要依赖。[HTTP Citing Protocol](https://www.zotero.org/support/dev/client_coding/http_integration_protocol)是完整文档事务，单次 HTTP 不能视为任意文书插入成功。保留[类型字段](https://www.zotero.org/support/dev/web_api/v3/types_and_fields)和[标准导入](https://www.zotero.org/support/kb/importing_standardized_formats)作互通参考，文件导入后仍须查找绑定。

<a id="gui-checks"></a>

## GUI 强制检查与监测

### 工作流程

在 `web` 目录按下表执行。使用锁定的 Node.js、npm 和项目依赖，浏览器检查另用本机 Edge 及 `127.0.0.1:4174`。全部使用隔离合成资料，不连接个人库。检查随开发和打包触发，无需后台常驻服务。

| 命令 | 执行内容和退出条件 |
| --- | --- |
| `npm run design:check` | 扫描当前文件系统，含未提交和新增文件。新增命中或待收紧的旧记录均返回非零。无变化时通过并列出存量 |
| `npm run design:strict` | 同一静态扫描，任何匹配都返回非零。用于盘点和复核，包括需要判断的领域样式 |
| `npm run design:prune` | 仅在没有新增命中时移除消失的指纹。改后核对基线差异，重跑检查。没有创建或扩大豁免的命令 |
| `npm run design:test` | 检查解析、指纹、基线收紧和本地报告，不启动业务应用 |
| `npm run design:verify` | GUI 改动交接前运行。检查器自测 → Web 构建及增量检查 → Edge 合成页面回归与截图。新增或超出已登记范围的失败会中止交付 |
| `npm run design:verify:strict` | 重新构建并按页面目标直接判定，已登记的渲染偏差仍失败。只覆盖有断言的场景，静态全量盘点单独执行 |

[`npm test`、`npm run typecheck`](../web/package.json) 先行静态检查。[Web](../web/vite.config.ts) 与 [Electron 渲染器](../web/vite.renderer.config.ts) 生产构建共用 [Vite 检查插件](../web/designGuard.ts)，打包脚本 `electron:build` 和 `electron:package` 还会在 Forge 前运行 `design:verify`。开发预览、测试监听和隔离控件库可继续运行，不能据此报验。直接调用底层工具不会自动执行所有 npm 脚本。未配置远程 CI、分支保护或 Git 钩子。

两种生产构建共用[渲染器分包配置](../web/rendererChunks.ts)。保留工作区恢复所需的分栏代码。文献管理、设置和引用按入口加载，PDF、编辑器及 Markdown 随阅读器加载。修改分包时复查[导航场景](../web/design-e2e/pages.spec.ts)的首屏和切页资源请求，并核对真实打开阅读器及引用的场景。比较脚本体积要合计首屏实际请求，按单文件大小无法判断首屏开销。

### 覆盖范围和边界

[静态规则](../web/scripts/design/rules.mjs)解析 `web/src` 下的 Vue 模板、CSS、TypeScript 字符串与部分绑定。排除测试、声明文件、独立参考页和引入的 PDF.js 文字层样式。基础库内部可用原生控件，主题文件的变量声明可定义颜色。报告中的匹配是检查线索，需按[规范](gui/design-system.md)判断实际影响。

[全目与阅览工作区回归](../web/design-e2e/workspace.spec.ts)包含页长读取失败与重试、键盘焦点避让表头、分隔条调宽和取消、长命中行、短窗口正文往返及布局恢复。额外的极小视口模拟放大后的内容面积，不能代替 Electron 应用缩放和 Windows 物理 DPI 核对。

| 报告规则 | 识别范围 |
| --- | --- |
| `native`、`wrapper`、`icon` | 业务模板里的原生按钮、输入、选择、表格、弹层等，常见平行基础组件命名，显式图标按钮的名称和 TooltipTrigger 祖先 |
| `color`、`space`、`size` | 常见颜色字面量与非语义色阶类，固定 px、rem 和常用间距类，Button、Input、SelectTrigger 的显式高度或尺寸类 |
| `global`、`duplicate`、`important` | 全局控件选择器、穿透规则、同一 CSS 块与条件范围内的重复选择器、强制优先级 |
| `heading`、`layout` | `views` 的静态 h1 数量（欢迎与任务历史除外）、使用窗口断点换列的常见网格写法 |

无法静态证明动态拼接、运行时级联、组件别名、条件分支可见性或业务流程正确。浏览器检查使用[配置矩阵](../web/design.playwright.config.ts)、[页面场景](../web/design-e2e/pages.spec.ts)、[就绪服务及向量片段夹具](../web/design-e2e/vector.spec.ts)、[直接导入与停止检查](../web/design-e2e/import.spec.ts)、[模型服务、入库与任务恢复](../web/design-e2e/settings.spec.ts)、[阅读与校对](../web/design-e2e/reader.spec.ts)、[固定标签与任务进程](../web/design-e2e/panels.spec.ts)、[资料库与删除预览](../web/design-e2e/library.spec.ts)及[导入、历史与引用](../web/design-e2e/workflows.spec.ts)。现代阅览与业务回归使用同一个[内存资料库](../web/e2e/reader-fixture.ts)，演示入口另测标签菜单、浮窗和选书。当前静态基线为空，全目检索与向量筛选已移除历史页面容许值，两种浏览器模式均直接核对目标。检查实际尺寸、计算颜色、输入内容及滚动边界，保留截图供复核。截图没有自动判断视觉好坏。未覆盖的页面、弹层、异常状态、宿主遮挡和系统缩放，按[评审清单](gui/design-system.md#10-每次-gui-修改的评审清单)及[验收](acceptance.md)单独核对。

### 报告和基线管理

1. **实施者**先检查同一业务面已有组件和 QA，再修改。提交前打开仓库根目录 `.tmp/gui-design/index.html`，按文件、规则或状态筛选并展开页面实测。检查失败先看新增条目。无新增也要查看所改业务面的截图、存量和未覆盖状态。
2. **复核者**核对 [静态基线](../web/design-baseline.json) 的差异。首次盘点按相对文件、规则、规范化证据指纹及出现次数记录，行号不参与。新增不能与同类删除抵销，移除旧条目须同步收紧。禁止整库重录、扩大排除目录或用放宽断言代替修复。指纹不是用户批准的例外。规则误判须补最小反例并修正规则。
3. **页面偏差**限定在具体 QA、场景和已测条件。仅增量模式容纳已有偏差且输出明细。修复时同步删除对应条件或缩小范围，再跑严格模式及该业务回归。新增页面或高风险状态由本次开发者补场景。明确的产品例外须在[设计规范](gui/design-system.md)记录范围和依据，不能推广到相邻页面。
4. **交接与跟踪**按[QA 规则](qa.md#登记与维护规则)查重并记录影响、复现、处理和复验状态。交接说明列出检查命令、增量结果、严格检查差距、证据与未验范围。对未覆盖状态附合成截图或给出具体限制。关闭人工项目仍需用户确认及日期。

本地输出另含 `latest.json`、最近 50 次静态摘要 `history.json`、浏览器摘要 `browser.json` 与 `browser-strict.json`，两个浏览器报告目录分别为 `browser/`、`browser-strict/`。同模式新运行会替换上次截图，选跑只代表所选场景。扫描源码摘要变化时旧浏览器结论不再显示为当前证据。摘要只覆盖扫描文件，不代替构建身份。需要归档的合成证据在下一次运行前按[版本规范](versioning.md)保留。本机报告、个人数据和真实配置不入库。

## 验证方法

按任务选择受影响检查。纯 Markdown 整理可检查链接、锚点、示例与差异。改动桌面内置帮助时，另按[界面检查要求](#gui-checks)检查实际显示。新增 QA 按[登记规则](qa.md#登记与维护规则)记录证据、处理和复验状态。

```powershell
# 根目录：隔离合成业务回归
.\.venv\Scripts\python.exe -m pytest -q
# 相关专项可定向运行，例如：
.\.venv\Scripts\python.exe -m pytest -q tests/test_stage3_agent_cli.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_cli_json_complete.py tests/test_mcp_cancellation.py tests/test_codex_plugin.py tests/test_plugin_catalogue.py tests/test_plugin_maintenance.py tests/test_plugin_processing.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_codex_locator.py tests/test_portable_codex.py tests/test_stage6_distribution.py tests/test_pack_portable_xz.py

Push-Location web
npm run test
npm run typecheck
npm run e2e
# GUI 修改还须执行下项，并人工复核所改业务面的截图
npm run design:verify
# 自动执行设计检查／构建，再跑打包 Electron
npm run electron:test
Pop-Location
```

`web/src` 用 Vitest，`web/e2e` 测浏览器业务，`web/design-e2e` 测规范和截图，`web/electron-e2e` 测实际宿主／loopback CDP。已有匹配构建时可在 `web` 运行 `npx playwright test --config electron.playwright.config.ts web2.spec.ts -g 'legacy profiles migrate'`，以 `SK_ELECTRON_EXECUTABLE` 指定目标 EXE；它不改普通启动器选包。

Vitest 最多使用 3 个工作进程，保留每文件独立环境和原超时。执行桌面测试前移除进程环境中的 `ELECTRON_RUN_AS_NODE`，验证打包后端时同时移除 `SK_PYTHON` 和 `SK_ELECTRON_TEST_APP`。测试默认隔离合成库，不使用个人凭据／真实服务或下载模型。真实模型／供应商／Zotero／Word／WPS 测试另准备授权环境并注明范围。选择器测试授权不等于人工操作系统选择器，视口仿真不等于物理 DPI，旧 `gui.smoke` 不等于现代 Electron 验证。

### 大库压力测试

**扫描件与混合 PDF。** [benchmark_ocr.py](../scripts/benchmark_ocr.py)仅生成隔离合成库，启动真实 Python 桌面后端进程与回环模拟服务，禁止指定现有库或远端目标。以短标识核对上传分片，模拟端生成固定正文。脚本检查直接 OCR、先本地登记再补 OCR、失败分片重试、单本中断重开、清单回执、重放、原件独立性、页序、正文与索引。输出逐行 JSON，可选 `psutil` 记录后端进程峰值。两条常规路径各使用指定篇数的新库，分开计时。机器负载、文档大小和服务延迟会改变用时。

```powershell
.\.venv\Scripts\python.exe scripts/benchmark_ocr.py --documents 20 --pages 10 --thick-pages 240 --workers 2
.\.venv\Scripts\python.exe scripts/benchmark_ocr.py --documents 10000 --pages 10 --thick-pages 5000 --workers 4
```

**独立图像的大文件。** 默认样本复用小图，适合验证页数与调度。下列模式按页嵌入可复现的高熵灰度图，分别测两个入口。只允许在 `direct`、`deferred` 下更改分片页数和图像大小。预留生成 PDF、库内副本与处理窗口所需的内存、磁盘。建议先从 1 册 63 页测试。核对 `estimated_fragments`、`posts`、`peak_upload_bytes`、`total_upload_bytes` 与端到端耗时，实际接收字节数须与本机记录相符。均匀尺寸用例要求片数与试算相等，混合密度的继续拆分另由[单元测试](../tests/test_large_pdf_ocr.py)验证。

```powershell
.\.venv\Scripts\python.exe scripts/benchmark_ocr.py --case direct --documents 4 --pages 601 --scan-kib 256 --request-pages 60
.\.venv\Scripts\python.exe scripts/benchmark_ocr.py --case deferred --documents 4 --pages 601 --scan-kib 256 --request-pages 60
```

**逐件档案与补录。** [档案压测](../scripts/benchmark_archives.py)在项目 `.tmp` 下创建隔离合成库，先给同题档案按四段档号建目，再按档号填入带页标的全文。每步依次只读预检、按摘要分批提交、原样重跑。核对题录、条目时间、原件、采用页、修订、来源、页标、外键、全文命中及题录噪声，并按提交编号分页核对两次操作的文献 UUID、动作、页数与清单覆盖。输出各步耗时，安装 psutil 的 Windows 环境还记录进程峰值工作集。结束后清理本次临时目录。操作契约见[档案 Agent 接口](cli.md#archive-agent)。

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_archive_import.py tests/test_archive_agent.py tests/test_archive_records.py tests/test_archive_status.py tests/test_mcp_compact.py
.\.venv\Scripts\python.exe scripts/benchmark_archives.py --documents 10000 --pages 3
```

**文本、排序与维护。**

在仓库根目录使用 [benchmark_scale.py](../scripts/benchmark_scale.py)。脚本只在项目 `.tmp` 下建立一次性工作目录，创建合成 ZIP、库和运行配置，不接收现有资料库路径。输出逐行 JSON。小样本先核对环境，再按可用空间选择规模。

```powershell
.\.venv\Scripts\python.exe scripts/benchmark_scale.py --documents 60 --workers 1 --maintenance
.\.venv\Scripts\python.exe scripts/benchmark_scale.py --documents 25000 --workers 4 --sorts --maintenance
```

每篇 16 页，混入整篇及单页空白。脚本核对去重、采用版和页关联表计数、非空向量覆盖分母，通过 sidecar 查询高频词并按出版年筛选，逐篇核对词次和全局升降序。`--sorts` 新启后端，先查 OCR 降序，再核对所有内置排序的两个方向、完整 ID 顺序和首页 100 条，分别记录批次数、累计和最长单次耗时。`--maintenance` 另做快检、深检、快照、独立校验和新目录恢复，需要额外磁盘空间。为区分 IO 竞争，比较耗时时单独运行。该脚本不测试页面渲染、外部服务或向量编码质量。[容量及其他样本](qa.md#test-search-003)

## 导入提速与模型热切换（2026-10-22）

### 当前落地与后续边界

正式入口用 `directImport.ts`／`DocumentImportWorkbench` 自动检查并逐文献受理；[受理服务](../gui/admission.py)在同库事务保存 N 篇独立 jobs、组装清单、冻结参数、回执与最近设置。提交编号绑定请求内容，响应丢失可查回执，分发失败仍可恢复；内部 gui-submission 不执行且不显示为普通历史。问题页和就绪子集按修订分页核验，不半批悄悄运行。

大清单按[操作上限](behavior.md#来源检查与受理)核对。超过 128 篇时，正式桌面传递预检时的来源 ID，分派 `admission.start`，按任务号读取状态。一次确认使用一个提交编号，按 128 篇一段核对补处理、分发已保存的任务与恢复，收据亦分段读取。按 `submission_position` 保存原顺序。数据库提交前失败整批回滚，提交后分发中断仍可按恢复链逐项核对。补缺任务用 `missing_targets` 固定页面 UUID、原件 ID 和物理页，替换任务另存目标签名。整批清单和一次事务仍消耗与篇数相关的内存及写入时间。

`import.review/files/submit/submission`、`task.documents`、补处理 `catalogue.submit-process` 共用有限分页及持久受理；`TaskManager.start_durable_batch` 在有限内存窗口运行任务，等待清单可超 64 篇。一个文献任务包含原件／工作单元，同次提交是关联组，不是一篇一个 OS 进程。旧批次身份不只改 UI 就宣称可独立控制。

[待 OCR 核对](../gui/ocr_preview.py)按 512 个结果 ID 一次读取页状态，核对同一库代次和变化标识。`catalogue.preview-ocr` 在本地只读任务中按 64 篇一段试算，按文献范围、模型修订和资料库变化标识核验本机会话令牌。试算不写作业。实际提交仅给有处理目标的文献建任务。`task.failures` 按最新待处理作业分页读取历史记录。

`catalogue.preview-embed` 仅本地读取，前端每批传 64 个文献 ID，后端上限 128。所有批次须匹配库代次、修订和向量空间。正式受理重新核对来源、服务修订和范围。入库试算另用预检阶段统计的正文页长。队列汇总在状态切换时更新活动和等待计数，单块进度读取不再遍历整个队列。

`task.batches` 分页读摘要与队列，`task.batch` 固定 generation、提交编号、动作和预览 jobs，重验恢复链；队列锁内控制、锁外持久写入。恢复逐篇核快照、原件、页面和远端诊断，开库／读批次不重放。PDF 文字层由现有 `src/ocr/pdf.py` 逐页检查，经正常页面写入保存；不是任意非空文字层都替代 OCR。细节见[任务批次](behavior.md#task-batches)和[文字层条件](models.md#pdf-text)。

[滚动分片](../src/model_access/fragment_window.py)按当前并发准备 1–4 片，每个解析器把已准备的 PDF 上传文件控制在 256 MiB 内。写入下一个分片前按供应商单片上限和 32 MiB 余量检查临时盘。超限拆分时的单个试写文件、各并行文献、下载、原件、解压和本机渲染另占空间，以上数值不能视为进程峰值。分片用完即清理，成功响应以请求编号和有限缓存按页读取。源页定位使用已确认的物理页映射，合卷只读取当前原件，最后统一汇总文献状态。`idx_parse_source_history` 通过[可补建的性能索引](../src/db.py)提供，引入时沿用结构 17，在结构 18 中继续使用。单页失败与服务暂停分开，见[调度规则](models.md#调度与网络重试)。

`CloudTransport` 复用线程隔离 Session，API／签名资源分池并随客户端关闭；代理／CA 变化或故障淘汰池。持续连接／TLS／认证错误停止该原件后续向量批次，保留成功块，OCR 未知提交不重发。当前下载仍有大小／600 秒预算；TOML 通过保存／刷新加载，没有外部文件监听。

### 完整场景设计与后续优化

以下是保留的决策摘要，不是整批实施授权。继续复用现有云协议；新增通用适配器／插件系统、协议工作进程热更新建议已作废。“热切换”只涉及支持服务的配置和明确剩余工作，不替换运行中代码。

| 场景 | 必须保留的决策 | 尚不能视为已实现的优化 |
| --- | --- | --- |
| 多文件／混合类型 | 按确认组装决定文献和正文来源；同名不等于重复；文字稿与扫描件不重复拼正文，单件格式错不阻塞无关文献。文献、原件、物理页和工作单元独立追踪 | 持久预检扫描清单、公平轮转与等待优先级；多帧等格式须实测，不能把首帧当全部 |
| 大文件 | 峰值预算覆盖副本／分片／结果／解压，预留可写空间；片页集合冻结，乱序按页身份入库，向量须等依赖页或明确缺口 | 跨文献统一的临时空间预算、复制游标、连续段增量向量和稳定块 ID／局部发布；不因每个 OCR 分片机械重切全部块 |
| 网络／服务故障 | 未发送可有限退避，未知 OCR 创建先核实，已得远端 ID 查原任务；认证／证书／参数错不无限重试，不关 TLS、不自动换模型；健康检查不自动发计费模型测试 | 无占用轮询计时器、持久重试时间与服务级公平限流；下载 Range 仅可在能力、ETag／范围都一致时续接，200／416／资源变更重取 |
| 暂停／取消／退出 | 立即显示控制意图，仅到边界报已暂停；已提交短事务完整收尾，取消后不自动扩展向量／发布；成功成果保留，重启显式恢复，不承诺远端停费 | 等待释放本地槽／连接、等价请求引用计数与消费者独立取消；不能用 UI 响应及时证明后台资源已释放 |
| 补 OCR／向量／重做 | 补 OCR 不覆盖有效校对，补向量不隐式 OCR；重做明确确认并保留失败页旧正文。空间变化即使同维也隔离；补处理不外发未选邻页，执行前核版本和原范围 | 与现有等价目标的跨任务结果共用；稳定连续段增量切块；剩余未提交单元换配置需保留谱系，不改已提交远端请求归属 |

状态把用户控制、等待原因、阶段完成分开；取消／用户暂停优先于网络恢复。进度按范围内成功／失败／待处理计数，不按尝试次数累加；仅原件、正文就绪、向量发布分别表达。正文变更失效依赖跨页块，但补向量范围不扩大。

连接复用研究曾在本机 HTTP/1.1 的 24 请求观察到旧 CloudHTTP 24 条 TCP、Session 1 条，仅证明连接数，不是真实云端提速。依据 [Requests Session](https://requests.readthedocs.io/en/latest/user/advanced/#session-objects)及 HTTP 的[非幂等重试](https://www.rfc-editor.org/rfc/rfc9110.html#section-9.2.2)、[If-Range](https://www.rfc-editor.org/rfc/rfc9110.html#section-13.1.5)和[部分响应](https://www.rfc-editor.org/rfc/rfc9110.html#section-15.3.7)，机制不保证恰好一次计费。

后续评估先保范围／幂等／版本与独立任务，再测公平调度／资源预算，最后考虑连续段增量和断点下载。组合注入：超 64 文献、混合损坏／重复大文件、各网络阶段断联、429／签名失效、暂停时改正文／模型、200／206／416、崩溃／磁盘满。度量首份可检索时间、吞吐、各阶段排队、内存／临时磁盘、请求／重试量、取消收尾和重复处理，不只看最终有文本。

<a id="llm-literature-extraction"></a>

## LLM 文献时间与元数据抽取研究（2026-11-10）

本节保留原研究范围。Alpha25 已提供[页内证据 CLI](cli.md#page-evidence)，可返回同页多条时间候选，并将所选证据保存为阅读备注。已有条目时间和页级年代索引保持独立。以下整库抽取、自动关联和语义质量评测仍属候选研究。实现问题见 [CORE-TIME-001](qa.md#core-time-001)、[002](qa.md#core-time-002)、[003](qa.md#core-time-003)及 [CORE-META-001](qa.md#core-meta-001)。

### 推荐路线与候选数据

采用“正式正文 → 有界页段／逻辑块 → 廉价模型单遍抽取原文证据 → 本地纪年校验 → 待确认候选”。首轮保留全正文单遍基线，宽松规则预筛须先证明召回；已有正则命中也可能缺角色／其他日期，不直接跳过整页。元数据独立文献级作业，只读题名／版权／刊记／抬头等有效位置，不引入向量／Agent／微调前置。

| 候选要点 | 不可省略的约束 |
| --- | --- |
| 时间输出 | unit_id、原文表达、短 evidence、absolute／relative／range、角色、历法及 anchor_ref；无证据返回空。附稳定页身份、正文／上下文版本、码点范围、模型／提示词／规则版本及审核状态 |
| 原文定位 | 重复短语结合上下文唯一消歧，不取第一次冒充；模型页号／ID 不扩大范围。正文或锚点变更候选失效，机器分数不等于确认概率 |
| 点和区间 | 1936 与 1938 是两条时间点，1936—1938 才是一条区间；旧 page_times 最早至最晚仅粗筛，不能声称中间年存在证据。精确页段过滤需新数据／查询契约 |
| 历法与精度 | 相对时间必须有唯一文内锚点，不用今天或出版年；年／月不补成某日，年号换年不把原阴历月日拼公历。无可靠转换保原文待核对；旧页面时间 1800–2100 限制与新条目时间能力分开 |
| 元数据证据 | 图书看版权／刊记，档案看抬头落款，论文可核 DOI；每字段留候选、来源页／原文或 URL、方式。作者与提及人物、原作／重印／形成日分开，无证据用 null，不补编造值 |
| 写入保护 | 默认只补缺失，非空冲突留候选；空串不清旧值。经 repo.apply_meta 核旧值／文献版本提交；现有单一 meta_source 不足逐字段证据与保护，需另设计候选记录 |

来源选择保留：[LangExtract](https://github.com/google/langextract)适合原文对齐／分块参考，无 char_interval 或定位不唯一的事实不入库，定位成功也不保证历法／角色正确；[HeidelTime](https://github.com/HeidelTime/heideltime)作规则／TIMEX3 基线，[ChineseTimeNLP](https://github.com/Kelab/ChineseTimeNLP)须替换“当前时间／未来偏向”默认，[GROBID](https://github.com/grobidOrg/grobid)限现代论文结构参考。外部题录可复用 Open Library／Google Books，另评 [Crossref](https://www.crossref.org/documentation/retrieve-metadata/rest-api/)，命中后仍核版本，不自动覆盖。

### 成本、速度和调度

以下仅保存 2026-11-10 原研究价格快照和来源，不是现价或质量排名，重新选型须另行核实：

| 候选 | 每百万输入／输出 token 的原记录 | 条件与来源 |
| --- | --- | --- |
| qwen3.7-flash | ¥0.20／¥0.80 | 北京 ≤32K；[型号页](https://help.aliyun.com/zh/model-studio/qwen3-7-flash) |
| qwen-flash | ¥0.15／¥1.50 | 北京 ≤128K；[型号页](https://help.aliyun.com/zh/model-studio/qwen-flash) |
| deepseek-flash | $0.15／$0.60 非高峰，$0.30／$1.20 高峰 | 当时 V4.1-Flash-1017；[价格](https://api-docs.deepseek.com/quick_start/pricing/) |
| gemini-3.1-flash-lite | $0.25／$1.50 | 标准文本、输出含思考；[价格](https://ai.google.dev/gemini-api/docs/pricing) |

原建议 Qwen3.7-Flash 与 Qwen-Flash 先对照，另两型作供应商对照，未测史料质量。费用按实际输入／输出 token 分别乘单价，含提示词结构开销、不含 OCR／重试／优惠：假设万页各 1000 入＋200 出，首型 ¥3.60、次型 ¥4.50；仅处理 30% 则首型 ¥1.08。千篇元数据各 6000 入＋600 出约 ¥1.68，均为算术示例。

首测每批 4K–8K 输入、2／4 并发，输出截断拆小而不截正文，遵守共享额度；按能力关闭思考并用 [JSON Schema](https://help.aliyun.com/zh/model-studio/qwen-structured-output)，合法 JSON 仍需事实校验。[Batch File](https://help.aliyun.com/zh/model-studio/batch-inference)原记录适用型为实时价 50%，有异步排队，不能把本地组批当折扣或承诺更快。

缓存以正文／锚点、服务／模型修订、提示词／Schema／规则版本定位；成功不重复发，响应未知不自动重放。总时长约批数×实测延迟÷实际并发再加排队校验；假设 5 页／批、10 秒／批、并发 4，万页约 83 分钟／30% 页约 25 分钟，不是 SLA。CloudLLM 现仅最小连接测试，业务 Schema／用量回执／作业绑定仍需接口，不能顺手扩大测试请求。

### 建议的验证和实施顺序

先建 300–500 页、30–50 篇隔离样本，按文献分开发／保留集，人工标证据、角色、归一值及未知。比较正则、宽筛＋低价模型、全正文单遍和两型／2–4 并发，分别算精确率、召回、弃答与覆盖；传统历法／相对时间单列，留空不当准确。候选目标证据精确率 ≥98%、召回 ≥95%、有证据元数据准确率 ≥98% 尚未测得；同步记录误覆盖、token／费用、每千页耗时、P50／P95 和重试。先质量评估，再候选持久化／快照／差异受控写入，最后 GUI；新明细查询须迁移和契约验证。

<a id="rag-retrieval-research"></a>

## RAG 检索技术研究（候选）

Alpha25 的 [CLI 问答](cli.md#ai-检索和向量问答)已实现可选全文与向量排名融合、证据过滤、输入总字符预算和回答引用编号检查。[问答实现](../src/rag.py)保留实际入选证据与引用状态。以下为研究背景，模型校准、重排和真实史料效果仍待验证。

原研究日期 2026-11-10。以下为当时的设计候选与比较参数。现行片段榜已接入[混合召回和可选重排](behavior.md#向量检索模式)，索引采用可重建矩阵副本。真实模型质量仍待专门验证。问题见 [CORE-RAG-001](qa.md#core-rag-001)，后续见[路线图](roadmap.md#passage-retrieval)。

### 现有基础与推荐方向

全文 FTS5／BM25、当前跨页块／旧页向量、可选 ai-search 关键词规划及旧库级 ask 分别存在；MCP 已能输出定位证据，`get_chunk_context` 已本地去重扩读。首轮继续复用 Python 核心和当前存储，先提供可核验检索证据，再由调用方决定生成答案，不把问答 LLM 配置或连接测试当检索业务绑定。

```text
问题＋明确范围 → 全文 BM25 / 向量块各自过滤召回
  → 对齐证据粒度 → RRF＋重叠去重 → 可选重排
  → 预算内补邻文并重核版本 → 原文／跨度／页码证据包
```

### 关键实现选择

- 普通精确表达式不改；语义／混合单独模式，可扩展旧称／纪年但保留原问题，模型别名标建议。文献、年代、confirmed、排除范围不被扩展放宽，两路先过滤再 Top-K。
- 全文页榜与向量块榜不能直接相加；将实际命中原文范围映到相交块，同块每路取最佳名次，无向量正文仍保全文证据。跨页当前 ALL-spans 与 ANY-span 的取舍须单独决定，不因调研改产品语义。
- 初试等权 `sum(1/(60+rank))`，rank 从 1、同分稳定身份排序；[SQLite BM25](https://www.sqlite.org/fts5.html#the_bm25_function)越小越好，余弦方向相反，原始分数不相加，RRF 不是概率。可先全文／向量各 40，去重最多 80，可选重排 20–40，最终 6–10 段并受总预算，均为待测参数。
- 重排仅改善已召回顺序，不能补两路都漏掉的材料。实际接入与外发条件见[模型配置](models.md#retrieval-services)。[BGE](https://github.com/FlagOpen/FlagEmbedding/blob/master/research/llm_reranker/README.md) 和 [Qwen3](https://github.com/QwenLM/Qwen3-Embedding) 仅作研究参考。
- 证据包留库／文献／页身份、原书标签、原文跨度／坐标、正文版本、空间及策略身份；邻段重叠去重且重核范围，不能拼不同版本。正文过期可重试／标 stale；部分向量保有效全文分支。低相关阈值由负例校准，引用编号合法与论断有证据分开评估。

### GitHub方案与存储选择

| 参考 | 保留的取舍 |
| --- | --- |
| [LlamaIndex Fusion](https://github.com/run-llama/llama_index/blob/fe107aab65e46d1d07c80663182691970417bbd9/llama-index-core/llama_index/core/retrievers/fusion_retriever.py)／[AutoMerging](https://github.com/run-llama/llama_index/blob/main/llama-index-core/llama_index/core/retrievers/auto_merging_retriever.py) | 借鉴 RRF／父上下文，不移交原文、页码、事务与失效管理；可只实现小接口 |
| [RAGFlow](https://github.com/infiniflow/ragflow) | 可作外部效果对照，完整服务栈与重复入库不直接并入便携桌面 |
| [LightRAG](https://github.com/HKUDS/LightRAG) | 图关系适合后续人物／机构探索，须另测同名、OCR 噪声、抽取成本及原文证据，不作前置 |
| [sqlite-vec](https://github.com/asg017/sqlite-vec)／[vec0](https://alexgarcia.xyz/sqlite-vec/features/vec0.html) | 原生扫描式 KNN，不等于 ANN；另验 DLL 打包、关系过滤、迁移、快照和版本兼容 |
| [LanceDB](https://docs.lancedb.com/search/hybrid-search) | 独立索引候选，须解决 SQLite 事务同步、失效与恢复，全文能力不自动等价既有中文表达式 |

[离线评测脚本](../scripts/eval_vector_retrieval.py)保留原 84 题文献级比较。带 `--compare-acceleration` 时比较已建矩阵上的两种片段排名。独立原表对照由下列验收入口提供。相关问题见[性能复核](qa.md#core-vector-021)与[跨版续报](qa.md#core-vector-022)。

### 片段检索联合验收

- [质量评测](../scripts/eval_passage_quality.py)按原文范围评价 108 道题，分别报告全文、合成向量、混合、模拟重排和折叠前后的指标。题集开发与保留按文献隔离。
- [生成隔离库](../scripts/seed_vector_acceptance.py)只在不存在的目录中生成本机合成资料及独立服务目录。在仓库根目录用 `python scripts/seed_vector_acceptance.py .tmp/vector-acceptance --docs 10000` 创建 1 万篇、10 万页、100 万个 1,024 维向量及本地矩阵。不要复用个人资料目录。合成文档含同分、跨页与重叠片段。
- [内核计时](../scripts/bench_vector_engine.py)使用 `python scripts/bench_vector_engine.py .tmp/vector-acceptance --reference --profile` 分别测预检、向量读取和排序、载入出处及题录。每一档的首次查询增加不使用矩阵的 SQLite 对照，比较折叠前 50 个候选及折叠结果。与桌面首屏计时分列。
- [Electron 计时](../web/scripts/bench-vector-screen.mjs)以 `SK_ELECTRON_EXECUTABLE` 指定独立解压的程序，清除 `SK_PYTHON`、`SK_ELECTRON_TEST_APP` 和 `ELECTRON_RUN_AS_NODE`。在仓库根目录运行 `node web/scripts/bench-vector-screen.mjs --fixture .tmp/vector-acceptance --queries 100 --rounds 3`。每档按轮次乱序，成对提交同一问题。仅使用本机固定向量服务。点击到达前 20 行可定位并完成两帧绘制为止，另扣编码等待得到本地耗时。计时结束后读取原查询前 50 条核对，禁止把缓存读取当新查询。启动、首次核对、预热、失败、回退独立报告。

### 效果与成本如何验证

保留 80–120 个带人工相关页／段标注的问题作调参／保留集，覆盖专名、旧称繁体、现代问法、纪年、跨页、多文献、正文更新、部分覆盖、无答案和严格过滤。比较全文／向量／RRF／重排的 Recall@50、nDCG@10、MRR、重复率、无证据判断与定位准确率；越界、过期、错空间单列。模拟向量只测编排，真实语义另测授权模型。

同时记录冷暖 p50／p95、内存、块数／维度、扫描与网络耗时／次数、外发类别和预算。每次改变一个主要因素；先确认质量，再评估重排、结构切块或存储迁移，没有史料模型优胜或性能承诺。

## 便携包启动和内存对照

在 Windows 上准备两份独立解压的便携包。开发虚拟环境另需 `psutil`（本次使用 7.2.2），前端使用已安装的 Playwright。在仓库根目录运行，输出目录必须尚不存在。

```powershell
node web/scripts/bench-desktop-startup.mjs --exe <基准版EXE> --compare-exe <待测版EXE> --rounds 6 --docs 1000 --output .tmp/startup-comparison
```

[启动脚本](../web/scripts/bench-desktop-startup.mjs)每轮交替两个版本的先后顺序，各用独立配置启动欢迎页和全目。第一轮使用新配置，后续复用相应配置，每次都重启进程。未清空系统文件缓存。计时从启动 EXE 前到后端连接、新建按钮或首行可用、字体就绪并完成两帧绘制。全目使用[脚本新建](../web/scripts/desktop_probe.py)的合成库，每篇一页，再输入“铁路”核对首次全文命中。就绪和命中后各等 5 秒采集内存。

`runs.jsonl` 逐次追加，`results.json` 汇总构建、轮次和分进程数据。耗时单位毫秒，内存单位字节。优先报告应用整棵进程树的独占驻留内存（USS）。另列私有提交量和可能重复计算共享页的工作集之和。启动阶段约每 100 毫秒采样一次，采样峰值可能遗漏短暂变化。测量包含本机测试连接开销，不含外部观测进程。

## 文档与历史

同一规则只维护一个权威位置；功能更新同步主题、现状与验收，具体 QA 集中登记，历史决策与证据进入[对应摘要](archive/README.md)。旧 Qt 线程／轮询、固定目标导出、配置回读回滚及字体探针见[早期设计](archive/design-qt.md)，不当现代 Electron 组件规范。纯文档整理不递增版本；提交与构建追溯仍按版本规范执行。
