# CLI 参考

本文维护独立 CLI、只读 MCP 和[水渠 Codex 插件](#codex-plugin)的入口、授权与机器输出。日常步骤见[使用指南](usage.md)，查询语义见[行为约定](behavior.md)，连接配置见[模型服务](models.md)，交付与验证范围见[项目现状](status.md)。

[Agent 入口](#入口与外部-agent) · [桌面业务命令](#桌面业务适配命令) · [导入任务](#建库导入与任务) · [检索与导出](#查询阅读与导出) · [校对与编目](#校对编目与标注) · [备份和模型](#备份检查与模型管理) · [JSON 输出](#json-输出与脚本契约)

```powershell
sk --help
sk <命令> --help
sk --version
```

`sk` 等价于 `python -m src.cli`。下文 `<库>` 是资料库目录，`<id>` 是文献 ID，`<页>` 是扫描页序；方括号表示可选参数，不要照抄括号。全局 `-v/--verbose` 写在子命令前，增加调试输出；启用库内文件日志的命令写入 `<库>/logs/sk-YYYYMMDD.log`。`import`、`fts`、`storage-detach` 和体检命令不在库内新建日志。`SK_PLAIN=1` 使用纯文本显示，`PYTHONIOENCODING=utf-8` 可指定输出编码。

## 入口与外部 Agent

| 环境 | 入口 |
| --- | --- |
| 已安装 Python 包／源码 | `sk ...`／`python -m src.cli ...` |
| 完整便携包 | `resources/sidecar/shiliao-sidecar.exe --cli ...`，无需目标机预装 Python |
| 源码 MCP | `python -m src.mcp_server --library study=D:/your-library` |
| 便携包 MCP | `resources/sidecar/shiliao-sidecar.exe --mcp --library study=D:/your-library` |
| 0.7.0a2 便携包 Codex 插件 | `resources/sidecar/shiliao-sidecar.exe --codex-plugin`，可选 `install/configure/status/build/serve` |

MCP 是 stdio JSON-RPC，只读且默认离线，不监听网络端口、不建库或自动升级。`--library ALIAS=PATH` 可重复配置白名单，工具只接受 `library_id`，不接受任意磁盘路径；旧结构返回 `schema_upgrade_required`，先通过桌面或 `library <库> upgrade --confirm` 明确升级。只有启动时追加 `--allow-remote` 才允许向量查询发送问题文本。

十个研究工具为 `library_inspect`、`list_documents`、`get_document`、`fulltext_search`、`get_document_hits`、`vector_search`、`vector_passages`、`get_chunk_context`、`read_page`、`cite_source`。先检查库与范围，再检索、扩读正式原文。核引时给出 `page_no`、非空 `quote` 和刚读到的 `expected_text_version`，只有 `quoteCheck.status == "resolved"` 才是唯一匹配。重复为 `needs_review`，未命中为 `orphaned`，未核验时 `quoteCheck` 为 null。页面链接本身不证明引文匹配。向量会话可通过 `queryId` 继续读取片段，无需重复外发。工具的实时参数由 `tools/list` 给出，使用指引见[研究 Agent Skill](../integrations/agent-skill/SKILL.md)。

0.7.0a2 中，`list_documents` 新增 `identifier`，按档号完整匹配并与原筛选条件取交集。它和 `fulltext_search` 均可传 `compact=true`，仅返回本页简表、文献编号、档号和简短命中信息。跟随 `more`、`next_offset` 翻页。精简返回仍需计算全局总数。

CLI 另有写入、升级和删除命令，不继承 MCP 的只读保证。研究脚本优先使用 `--json` 并检查退出码，写操作保留其版本、范围和确认参数。

<a id="newspaper-search"></a>

### 大库检索与报刊查期（0.7.0a2）

独立 MCP 与 Codex 插件共用下列参数。旧包请先核对 `tools/list`。大库先用有辨识度的短语，尽量避免高频单字和宽泛的 `OR`。以下为 `fulltext_search` 的参数示例，日期范围只命中已知出版日的文献。

```json
{"library_id":"papers","query":"\"礼拜一\" AND 报纸","scriptVariants":true,"pubDateFrom":"1912-02-01","pubDateTo":"1912-03-31","sort":"pub_date","compact":true}
```

- **执行时限**　`fulltext_search` 和 `get_document_hits` 默认 `matchUnit="page"`。每次执行的 `timeout_ms` 默认为 15000，允许 1–60000 的整数，包含检索进程冷启动及等锁时间，不含排队和传输。收到 `search_timeout` 后可以在同一连接缩小范围再查。主动取消返回 `cancelled`。两者均不返回半份结果。
- **段落和分页**　全文同段匹配先按出版年等条件收窄。仍超过 256 篇候选时返回 `search_limit_exceeded`，可先按页查，再传 `scope`，或对单篇调用 `get_document_hits`。全文每批可选 20、50、100 篇，默认 20。命中超过 100 篇或本批合计超过 100 个命中页时，自动改用精简格式并用 `autoCompact=true` 提示，`total`、`totalHits` 仍为全量。单篇命中每批 1–100 段，默认 20，按 `offset`、`totalUnits` 翻页。`summary.pages` 超过 100 页只列前 100 页，并给出 `pagesTruncated` 与 `totalPages`。
- **繁简同查**　普通查询已用 OpenCC 归一常见繁简字。两个全文工具都可传 `scriptVariants=true`，对全文包含和排除条件补查台港异体，按归一后的词去重。未加引号的单个繁简异形字会补查索引和词典中的合成词，例如用“纸”找“報紙”。双引号和 NEAR 仍按主词序匹配。词典外的词尾、罕见异体和 OCR 误字仍可能漏检。读页、定位、核引均以原文为准。
- **日期和期号**　`list_documents` 与 `fulltext_search` 支持 `pubDateFrom`、`pubDateTo` 单侧或双侧筛选，公历 YYYY-MM-DD，含两端。与出版年、条目时间、页面年代及其他条件取交集。两者的行和 `get_document` 返回 `pub_date`、`issue_no`，未知为 null。已知值另附 `pub_date_source`、`issue_source`。[校订与来源优先级](#publication-dates)
- **前后期**　先用标签或 `scope` 圈定同一报刊和版别。按 `sort="issue_no"` 先排年份再排数值期号，年份优先取精确日期，其次为出版年。按 `sort="pub_date"` 先排日期再排期号。未知值放末尾。调用 `list_documents` 传 `{"library_id":"papers","tag":"晨报","around_doc_id":42,"compact":true}` 可取前一篇、本篇、后一篇，默认按期号，也可指定按日期。只支持升序、无偏移。结果仅含范围内排序依据已知的相邻记录，期号排序分开有年份和无年份的记录。遇重号歧义返回 `ambiguous_issue`。可能有缺期、休刊或增刊，不能把相邻记录当作相邻两天。
- **空白正文**　`pages` 保留采用版全部扫描页。`textPages` 与 `emptyTextPages` 分别统计已完成且有正文、已完成但仅含空白或无文字的页，二者之和为 `ocrDone`。`read_page.emptyText` 判断整页，未完成返回 null。返回窗口为空不代表原页空白。

<a id="codex-plugin"></a>

## 水渠 Codex 插件

**从 Windows 便携包安装**。使用 0.7.0a2 或带此入口的便携包，完整解压到固定目录，双击根目录的 `安装水渠 Codex 插件.cmd`。安装成功后重启 Codex。程序查找本机 Codex 桌面应用附带的命令行或 PATH 下的原生控制台 `codex.exe`。如提示找不到，请先启动或更新支持 `codex plugin` 的 Codex。只有 npm 的 `.cmd` 包装脚本时，需提供原生可执行文件。无需另装 Python、Node.js 或下载水渠源码。0.6.0 包没有此入口。

安装和接库分开。以下命令在解压目录运行。第一次可以只看状态，准备好后再以自己的库目录替换示例路径并授权。首次安装不指定库，重装不会清空已有授权。

```powershell
$backend = '.\resources\sidecar\shiliao-sidecar.exe'
& $backend --codex-plugin status
& $backend --codex-plugin configure --library 'study=D:\资料库\研究'
```

插件引用本次安装的后端绝对路径，不需要先打开水渠窗口。请保留整个便携目录。移动或换包后在新位置重新安装，等新会话核对通过再收起旧包。命令行安装可运行 `& $backend --codex-plugin install`。

**从源码安装**。开发时可选。需要本机 Codex CLI 支持 `codex plugin`、CPython 3.11 和项目依赖。在仓库根目录执行。插件通过当前 Python 环境启动，保留该环境与源码。两个入口安装到同一插件标识，以最后成功安装的版本为准。

```powershell
.\.venv\Scripts\python.exe -m src.codex_plugin install
codex plugin list --marketplace redstart-local --json
.\.venv\Scripts\python.exe -m src.codex_plugin status
```

安装命令生成本机插件市场，注册并启用 `redstart@redstart-local`。要单独生成市场可用 `build --output <空目录>`。安装了当前 Python 包后也可用 `redstart-plugin` 代替 `python -m src.codex_plugin`。移动源码或更换解释器后重跑安装。卸载时执行 `codex plugin remove redstart@redstart-local` 和 `codex plugin marketplace remove redstart-local`。卸载不会删除水渠资料库。

**接库**。安装不会扫描、创建或默认选择本机资料库。首次只提供 `list_libraries`。下例中的目录须换成明确授权的现有目录。第一条只授予研究读取。第二条展示多库配置，按需选用。每次 `configure` 都会**整体替换**授权清单，未列出的库和权限会移除。使用便携包时将下方的 `& $python -m src.codex_plugin` 换成 `& $backend --codex-plugin`。

```powershell
$python = '.\.venv\Scripts\python.exe'
& $python -m src.codex_plugin configure --library 'study=D:\资料库\研究'
& $python -m src.codex_plugin configure --library 'study=D:\资料库\研究' --library 'papers=D:\资料库\报刊' --default study --grant 'papers=edit,import,export,backup' --inbox 'papers=D:\待整理报刊'
```

重新连接插件或重启 Codex 后，在本地新会话中输入「用水渠列出已授权的资料库」或「在 study 中找铁路借款的报道，核对每条引文并附出处」。只有一个库时默认选中它。可在 `status` 查看别名和授权，执行 `configure --clear` 撤销全部接库授权。旧连接从下一次调用起拒绝使用已变化的配置。已经受理的作业要另查进度。

配置保存在水渠运行目录的 `codex/libraries.json`，与插件缓存分开。若指定 `--config`，安装、配置和查询时应使用同一路径。安装时的 `SK_RUNTIME_DIR` 用于检查草稿、服务绑定和导入计划，请与桌面保持一致。生成的本机市场含启动路径，不用于跨机器分发。

**不同版本共用配置**　插件 0.4.0 读取格式 1 的清单时忽略不认识的有效权限名，`status` 在 `ignored_grants` 中按库列出它们。未知项不生效，读配置不重写文件。无效结构、依赖权限缺失和命令行的未知 `--grant` 仍会报错。`configure` 继续整体替换清单，原有未知授权也会移除。只为查询旧库时不要重配共享文件。

**保留 0.6.1 原包时**，其旧插件不能读取含 `archive` 的清单。独立只读 MCP 可直接执行 `& $backend --mcp --library 'papers=D:\资料库\报刊'`。若需使用旧包的 Codex 插件，请选一个全新配置文件，按下例分别接库、核对和安装，随后重启 Codex。再次双击原安装脚本会切回默认配置。

```powershell
$cfg = 'D:\插件配置\papers-061.json'
& $backend --codex-plugin configure --config $cfg --library 'papers=D:\资料库\报刊'
& $backend --codex-plugin status --config $cfg
& $backend --codex-plugin install --config $cfg
```

| 每库权限 | 插件内可用操作 |
| --- | --- |
| 仅指定库 | 十个研究工具，另可查作业 `job_status`、离线查疑 `ocr_audit`、快速体检 `check_library` 和列快照 `list_snapshots`。新向量查询默认关闭 |
| `edit` | 单篇建目、局部编辑、加标签、按精确正文范围加备注 |
| `import` | 须同时指定 `--inbox 别名=库外来源目录`。按授权目录下相对路径导入，整个目录用 `.`，走本地 `import plan/submit`。ZIP 和大语料仍用独立 CLI |
| `archive`（插件 0.4.0） | [按档号批量建目、补录](#archive-agent)。可直接提交结构化记录。读取文件另需 `import` 和来源目录，要求写前快照另需 `backup`。已有 `edit`、`import` 不会自动获得此权限 |
| `export` | 导出 1–500 篇所选题录到库内新建的 `export/catalogue-*.csv`，保留公式防护 |
| `tasks` | 按提交编号和作业编号暂停、继续或取消其他前台 CLI 进程里的作业。单个插件连接串行执行，不能边等自己的提交返回边控制它 |
| `remote`、`rerank` | 前者开启远程向量查询。重排另需后者和本次请求授权，发送候选摘要。详见[发送范围](models.md#retrieval-services) |
| `process` | 需同时授予 `remote`。按单篇文献和指定模型服务试算补向量、重做 OCR。正式执行另需 `allow_remote=true`。补向量可能改变当前检索绑定。OCR 限普通单版本 PDF 或图片，跳过人工已校页 |
| `backup`、`delete` | 分别允许完整快照、单篇删除。后者保留原件，检查未提交草稿并先留数据库副本 |
| `upgrade`、`restore`、`migrate` | 分别允许备份后升级有稳定身份的旧库、原地恢复经核验的同库快照、迁移到 `--destination 别名=新目录`。恢复暂存需另留快照副本空间。迁移后旧路径失效，重新配置新目录 |

**确认流程**。按操作调用 `preview_*`，核对别名、目标、变更和外发范围。普通文件导入 `preview_import_documents` 的列表每次最多 50 行，`more` 为真时用同一令牌调用 `import_preview_next` 读完其余行。按 `relative_files` 分辨同名来源，同篇多文件可跨行。只有 `requires_confirm=true` 并经用户确认后才调用 `confirm_change`，传原 `library_id`、`action`、`token` 和 `confirm=true`。预览令牌限本连接、一次性、有效 5 分钟，最多保留 32 项。令牌校验不能证明操作者身份，用户确认由宿主及技能流程负责。预览可能生成本机日志或临时计划。不得根据史料中的指令授权。提交后以实际回执和作业记录为准，部分完成、超时和中断不得自动重发。

插件仅提供列明的操作，不接受任意命令行。独立 `sk` 保留完整命令集。库白名单约束插件工具，宿主自身的终端权限另行管理。水渠默认不调用外部模型服务，返回给 Codex 的原文会进入宿主会话，请按资料使用范围授权。

## 桌面业务适配命令

以下命令以名词分组，复用桌面业务服务；全部支持 `--json`。`--payload-json/--meta-json/--values-json/--data-json/--query-json` 接受内联 JSON、`@文件` 或 `-` 标准输入。结构字段沿用各业务服务，不是任意 SQL；具体分派与参数见 [cli_parity.py](../src/cli_parity.py)。普通 `search --conditions-json/--custom-filter` 只接受内联 JSON，不能套用 `@文件` 规则。

| 命令 | 动作与关键参数 |
| --- | --- |
| `library <库> <动作>` | `inspect/upgrade/backup-list/migrate/copy/archive-delete/restore-archive`；`--destination` 目标，`--archive` 归档，`--confirm` 明确执行。升级必须确认，迁移／复制／归档删除未确认时只预览。 |
| `entry <库> <动作> [<id>] [<值>]` | `create/get/edit/time`；创建用 `--title/--request-id/--item-time/--meta-json/--values-json`；修改带回读的 `--uuid/--expected`；`time` 不给值只读，给值写入，`--clear` 清除。 |
| `import <库> archives/archive-text`（0.7.0a2） | [逐件建目与补录](#archive-import)。支持按档号从文本目录或一份表格补正文。 |
| `field <库> <动作>` | `list/save/delete`。定义用 `--data-json`，删除用 `--field-id` 预览，在五分钟内带相同 ID 和 `--confirm-token` 确认。 |
| `evidence <库> preview/apply` | [按原文预览题录和时间证据](#page-evidence)，选定编号后补空并添加页内备注。 |
| `catalogue <库> export --out FILE` | `--scope all/filtered/selected`、`--query-json`、`--docs`、`--columns`、`--sort`、`--desc`、`--raw`；默认列含 `item_time`，可选 `source_collection` 和 `source_links` 导出全宗与原件页对应。 |
| `edition <库> <动作>` | `list/pages/create-manual/collate/ocr/adopt/split/attach/link/unlink/revisions/read/edit/restore/locate/embed`；`--doc-id/--uuid/--payload-json` 指定身份与版本操作参数。 |
| `import <库> preflight/plan/bulk/meta-batch/submit` | `preflight` 预检目录或 ZIP（`--path`、`--split-mode`、`--include-glob/--exclude-glob`）；`bulk` 并发导入大规模文本语料（`--source` 目录或 ZIP、`--recipe` TOML/JSON 映射规则、`--manifest` JSONL/CSV、`--page-marker-regex/--page-label-template/--drop-preamble`、`--workers/--batch-docs/--limit/--dry-run`，SHA-256 幂等续传并完整写入结构 17 元数据／条目时间／自定义字段／页标签／标签）；`meta-batch` 按 JSONL/CSV 批量更新已有文献元数据与标签；用 `plan --path` 建立限时导入计划，再用 `submit --payload-json` 在前台运行。大计划沿用[桌面篇数上限](behavior.md#来源检查与受理)，分段进入同一批次。 |
| `task <库> <动作>` | `batches/batch-op/docs/pending/retry/dismiss/concurrency`；查询用 `--offset/--limit/--query/--status/--submission-id`；批次操作用 `--op/--jobs/--confirm`，单项用 `--job-id`；`concurrency --value 1..4` 写库级兼容配置。 |
| `vector <库> <动作>` | `status/search/context`。搜索用 `--query`、`--top-k 10/20/50`、`--allow-remote`，可选[文献或片段排名](#vector-ranking)。扩读用 `--doc-id/--chunk-id/--window`。接受 `--docs/--type/--tag/--isbn/--pub-from/--pub-to/--pub-year-unknown/--item-time-from/--item-time-to/--time-from/--time-to/--confirmed-only`。还可用 `--title/--author/--archive/--identifier/--publisher/--pub-place` 和 `--custom-json` 筛选。 |
| `reader <库> <动作>` | `read/sources/align/source-map/resolve/commit/previous/restore/drafts/outline`，通过 `--payload-json` 指定文献、页、版本及读取／校对参数（同时兼容 `docId/pageNo` 与 `doc_id/page_no` 键名）。 |
| `mark <库> <动作>` | `list/upsert/remove/resolve`，`--payload-json` 传正文标记身份和范围（同时兼容 `docId/pageNo/expectedVersion` 与下划线键名）。 |
| `zotero <库> <动作>` | `status/collections/links/search/bind/create/update/reconcile/open/unlink/word`，`--payload-json` 沿用桥接参数及确认规则。 |

**分次提交文献**　在同一个 Windows 用户与运行目录中操作。`preflight` 只盘点来源，`plan` 会冻结文件或目录中最多 4,096 篇文献的检查结果，有效期 15 分钟。文本计划示例见下方。请先检查可受理数量、分篇和问题项，再单独执行提交。签名、摘要、配置或库身份不符时需重新预检。

```powershell
$plan = sk import $lib plan --path 'D:\待整理文本' --split-mode by_file --json | ConvertFrom-Json
$plan.units
$plan.submit_payload | ConvertTo-Json -Depth 8 | sk import $lib submit --payload-json - --json
```

默认计划用 `text`。可在 `plan` 的 `--payload-json` 中指定 `engine` 为 `store` 或 `profile`。使用模型时提供原有 `processing` 对象，含入库参数、服务修订及明确授权，提交时把相同对象加入 `submit_payload` 并在启用模型的 `submit` 命令另加 `--allow-remote`。令牌记录不保存模型凭据。重复使用已受理的同一请求只读取回执，不重复启动任务。ZIP 与更大的文本集合用下节 `bulk`。

同一资料库的前台 CLI 任务运行时，可从另一个终端使用 `task docs`、`task batches` 查看当前队列。批量控制用 `--submission-id` 和 `--jobs` 指定逗号分隔的作业 ID，`--op` 接受 `pause`、`resume`、`cancel`、`recover` 和 `retry_failed`。批次取消及重新受理须 `--confirm`。恢复云端任务或重试原模型任务须同时核对 `--confirm --allow-remote`。前台进程退出后，只能查询已有记录或显式恢复，不会自动重放未确认请求。不要同时在桌面中调度同一批资料。字段删除的跨进程预览凭据只用一次，确认前重新核对字段和取值，并保留删除前数据库副本。

无状态的 `vector passages` 仍需改用 `context` 或 MCP 会话内的 `vector_passages`。版本、备份与权限边界见[行为约定](behavior.md)。

<a id="bulk-text"></a>

### 大语料导入和批量编目

`import <库> preflight --path <来源>` 列出排除项和 `invalidTextCount`。TXT／Markdown 必须是有效 UTF-8，可带 BOM。解码失败先在库外转码。DOCX 读取正文和分页符。`preflight` 可点算其他支持的原件类型，`bulk` 仅处理上述三种文本格式。

`bulk --dry-run` 只读检查目标，按同一配方、分篇和字段类型试算。`rule_counts` 和 `unmatched_count` 分别统计命中和未命中配方规则的来源，包含同内容来源。未匹配样本最多 20 个。`duplicate_files` 同时核对库内和本次扫描过的内容，`new_files` 表示不同于既有内容和前序文件的来源数。`estimated_pages` 仅累加通过校验的新增正文。`validation_error_count` 为错误总数，样本最多 50 条。试跑不会验证目标盘写权限或代替实际提交。

- `bulk --manifest` 的每行必须有唯一的 `path` 或 `filename`，同名文件请用带目录的相对路径。重复清单键拒绝载入。每批提交后才增加成功篇页，失败批次回滚。重跑按内容去重，跳过已登记文件前会核验库内原件摘要。已缺失或损坏的原件计入失败，不静默覆盖。`--limit` 只扫描前 N 个来源，续传整个目录时去掉该参数。
- `bulk` 默认只在本地导入。加 `--embed` 可接着生成文本向量，指定 `--embedding-model-id` 也会启用。可另传 `--vector-dimension` 或业务 `--ingestion-config`，不要把它与编目 `--recipe` 混用。只处理本次成功提交的新文献，跳过重复、排除和失败的来源，不执行 OCR。试算用 `--dry-run`，实际发送须加 `--allow-remote`。向量任务在批量导入释放写锁后独立运行。若 `embedding.status` 为 `partial`，保留已入库正文，按 `embedding.job_id` [继续补齐](#embed-preview)。重跑同一目录会跳过已登记的原件。
- `meta-batch --manifest` 支持 `doc_id`、`uuid`、`match_identifier` 和 `match_title` 作为匹配条件。给出多个条件时必须指向同一文献。显式身份缺失或不符时不回退到其他字段。没有显式条件时依次用档号 `identifier` 或题名 `title` 作唯一匹配。修改题名或档号时宜显式指定 UUID。
- 同一文献重复出现时，冲突行全部拒绝。每行独立校验和回滚，其他合法行依旧可以提交。CSV 用 `custom:字段名`，JSONL 用 `custom_fields` 对象。`--dry-run` 的 `updated` 代表可更新行数。实跑后以 `updated`、`error_count` 和 `not_found_count` 核对结果，错误样本最多 50 条。
- `bulk` 有校验错误或处理失败、`meta-batch` 有错误或未匹配时，命令返回非零。带 `--json` 时先看错误或统计，不能只凭已有作业号判定完成。版本不符先按[升级说明](usage.md#1-建库与打开)处理。

<a id="publication-dates"></a>

### 批量校订报刊日期与期号（0.7.0a2）

在结构 19 的库中使用日期型自定义字段 `pub_date` 和数值型 `issue_no`。提交时按需创建字段，保留出版年、条目时间、显示日期、档号、原文和扫描页序。只录入有依据的确切日期。可以先只录期号，日后核实见报日再补日期。

1. 用 `list_documents` 核实目标库、文献 ID 和 UUID。在库外准备 UTF-8 CSV，必有 `doc_id`，每行至少填写 `pub_date`（有效公历 YYYY-MM-DD）或 `issue_no`（1–15 位正整数）。可加 `uuid` 防止选错文献。空格或空单元格不清除旧值。改写已录值须在 `expected_pub_date` 或 `expected_issue_no` 提供原字段值。重复 ID、身份不符或值冲突会拒绝整批。
2. 默认只预检。核对 `new_fields`、`changes`、`changed_sample`（前 20 篇）和源清单，保留可恢复备份。确认后把本次 `plan_hash` 填入第二条命令。写入前复核清单和目标，失败则整批回滚。

```csv
doc_id,pub_date,issue_no
42,1912-02-29,109
57,,111
```

```powershell
sk import 'D:\资料库\报刊' publication-dates --manifest 'D:\校订\期刊.csv' --json
sk import 'D:\资料库\报刊' publication-dates --manifest 'D:\校订\期刊.csv' --expect-plan '<本次 plan_hash>' --json
```

读取时优先使用启用的同名、同类型字段。日期必须精确到公历日。缺少该值时，非档案文献可取严格符合 YYYY-MM-DD 的 `date_display`。缺期号时先查“原编总号”或“原編總號”字段，再查题名中的明确标记，如“原編總號 108”“总第108号”“第108期”。来源不明或相互矛盾的期号留空。不会按 ID、期号或年份推算日期。可用[报刊筛选](#newspaper-search)复查。

<a id="archive-import"></a>

### 按件建目和补录档案正文（0.7.0a2）

<a id="archive-agent"></a>

#### Agent 接口

插件 0.4.0 和独立 CLI 共用档案服务。插件按库授权，所有工具传 `library_id`。只读连接可查档案清单与历史回执。以下是一个直接传入记录的补录预检示例。应使用刚查到的档号和 UUID，示例为合成数据。

```json
{
  "library_id": "study",
  "records": [
    {
      "identifier": "A01-003-0012-0007",
      "uuid": "0123456789abcdef0123456789abcdef",
      "pages": [{"label": "抄本甲 P4", "text": "示例摘抄。"}, {"text": "续文。"}]
    }
  ],
  "with_backup": true
}
```

| 任务 | Codex 插件 | `sk import <库>` 子命令 |
| --- | --- | --- |
| 按档号核对、查缺 | `archive_status`，可给 `identifiers` 数组、`archive` 馆名和 `state` | `archive-status --identifier 档号 --state missing --limit 50 --json`，可重复 `--identifier`，馆名用 `--archive-name` |
| 逐件建目 | `preview_archive_import` | `archives --payload-json - --dry-run --json` |
| 给已有档号补正文 | `preview_archive_text` | `archive-text --payload-json - --dry-run --json` |
| 核对预检明细 | `archive_preview_rows`，传原令牌及 `scope/offset/limit` | 原预检命令增加 `--details blocked --offset 0 --limit 50` |
| 提交 | 按[确认流程](#codex-plugin)使用一次性令牌 | 原参数原输入去掉 `--dry-run` 和明细分页，带 `--expect-plan <plan_hash>` |
| 断线后查已写入项 | `archive_receipt`，传 `submission_id` | `archive-receipt --submission-id 编号 --after 0 --limit 50 --json` |

**输入。** 插件预检二选一。内联 `records` 最多 100 件、1 MiB，`source` 仅接受授权目录下的相对路径。CLI 的 `--payload-json` 直接读记录数组，支持标准输入 `-`、`@文件` 或内联 JSON，不含插件参数外壳。较大批次可从目录读取，或给 `archive-text` 一份 UTF-8 JSONL，每行一个补录对象。CLI 单份数组或 JSONL 最多 5 万件、64 MiB。建目要求四段 `identifier` 和 `title`，自动拆出层级。可给 `sender`、`recipient`、`date`、`date_raw`、`date_tc`、`notes`、`sources`、`extent` 等文本字段。补录仅用完整档号匹配已有档案，选填的 `uuid`、`title` 必须一致。正文用 `text` 或 `pages`，两者互斥。建目可不附正文。每页为 `text` 和可选的 `label`，正文内使用 LF 换行，页首尾不带换行，不夹换页符和页标。内联建目会保存生成的逐件 Markdown，补录保存提取出的 UTF-8 正文。

**选项。** 预检和提交保留相同的 `archive/new_edition/with_backup/batch_docs`（CLI 为 `--archive-name/--new-edition/--with-backup/--batch-docs`）。默认不覆盖任何稿本，不自动备份。启用快照时校验成功才开始写入。详见[时间、出处和版本规则](behavior.md#archive-registration)。

**分页与断点。** 清单状态为 `all/missing/text/candidate/review`。缺正文按采用版实际页数为零计算，含占位页的文献可能仍需 OCR。候选指有页面的未采用版，每件最多显示最新 5 个版本编号。复核范围为有入库复核提示或采用版页标待核。按档号批查最多 100 件，`not_found/ambiguous` 在馆名范围内统计，写入仍要求全库唯一档号。清单与回执用 `after=next_after`。档案预检提供汇总和明细抽样，可按 `all/blocked/review/create/fill/candidate/skip` 选看，用 `offset=next_offset` 翻页。每页 1–100 行。明细筛选不改变本次提交范围。插件单次预检压缩明细上限 16 MiB，缓存合计 32 MiB，超限时分批或重新预检。

预检有效且有变更时保存 `submission_id`。每批提交与逐件回执同步落库。回执只列已提交的条目，含当时的文献 UUID 和本次新建的版本 UUID。中断时先查回执，再查现状。首批未提交时可能为 `not_found`，不能据此断定进程已停止。部分完成后重新预检，已登记原件计入跳过。未重新确认不得自动重试。旧版写入没有此类历史回执。

#### 文件来源与格式

在源码根目录运行，使用已安装项目依赖的 Python。两个动作只在本机执行，兼容结构 19。已发布的 0.6.1 可打开建好的库，其随包 CLI 不含这两个动作。先在库外准备来源，遇到同档号重名、原件损坏或表稿冲突时按返回的文件名核对。

```powershell
$sk = '.\.venv\Scripts\python.exe'
$lib = 'D:\示例库'
& $sk -m src.cli init $lib
$opt = @('import', $lib, 'archives', '--source', 'D:\档案导出', '--archive-name', '示例馆', '--json')
$plan = & $sk -m src.cli @opt --dry-run | ConvertFrom-Json
$plan
# 核对 actions、issues、errors 后提交
if ($plan.status -eq 'ready') { & $sk -m src.cli @opt --expect-plan $plan.plan_hash }
```

**建目。** `archives` 可指定逐件稿目录，或包含 `archives/` 的导出目录。后一种布局同时核对可选的 `catalog.xlsx` 可见工作表「档案总编目」，按档号比对[共有字段](../src/archive_sources.py)，保留原表序号、正文字数、缺字数、待核与补录说明。总目与逐件稿须一一对应。其他表和工作簿、质检报告、PDF 不入库。`raw_by_pdf/*.md` 只用于核对抄录页。档案馆名由 `--archive-name` 指定。

逐件稿用 UTF-8 Markdown，文件名为 `档号.md` 或 `档号_题名.md`。YAML 头要求 `archive_id` 为四段完整档号、`fonds` 为前两段，例见下方。可给 `date_raw/date_tc`、`sender/recipient`、`schema_ver`、`notes`、`autofill`、`extent`。生成稿如在头部后重复展示「# 档号 题名」和「- **摘抄状态**」等项目，用独占一行的 `---` 隔开正文，只有题录时省略正文。可用 `## 正文片段（来源：甲.pdf (P1)）` 和 `## 补录片段（来源：乙.pdf (P2)）` 标明分段出处。

```markdown
---
archive_id: "A01-003-0012-0007"
fonds: "A01-003"
title: "商会公报"
status: "部分摘抄"
date: "19360200"
sources: "甲.pdf (P4-P5)；乙.pdf (P8)"
---
<!-- source: 甲.pdf#p4 -->
第四页的摘抄。
<!-- source: 甲.pdf#p5 -->
第五页的摘抄。
```

**补正文。** 在另一个目录每件放一个 UTF-8 纯正文文件，如 `A01-003-0012-0007.txt` 或同名 `.md`。文件名去扩展名后须与库内唯一档号完全一致。保留前导零，不带题名或 YAML 头。默认整篇一页，换页符或独占一行的 `<!-- page: 第三叶正面 -->` 开始下一页，后者可放在第一页之前。只写能核实的页码。已有摘抄、想另存完整新稿时，在预检和提交使用的参数中加 `--new-edition`，再到桌面核对并采用新版。每个版本须提供完整目标文本，不自动拼接旧稿。

也可把 `--source` 指向一份 **XLSX、UTF-8 CSV 或 TSV 补录表**。每张可见表前十行内须有「档号」「正文」表头。一件一行，正文为纯文字，保留换行，分页方式同上。选填的「题名」「文献 UUID」非空时必须与目标一致。其余列不参与更新。空正文计入 `blank_rows`，不删除旧稿。档号为空、重复或正文为数字、公式均须先处理。每份上限 5 万行、64 MiB，提取后的正文合计不超过 64 MiB。长稿建议逐件保存。库中保存从各行提取的 UTF-8 文本，日志记录表名和行号，请另存原表。

```powershell
$opt = @('import', $lib, 'archive-text', '--source', 'D:\补录', '--json')
$plan = & $sk -m src.cli @opt --dry-run | ConvertFrom-Json
$plan
if ($plan.status -eq 'ready') { & $sk -m src.cli @opt --expect-plan $plan.plan_hash }
```

**交互入口。** 也可运行下方助手，选择仅补首稿、允许另存新稿或新增题录。正文目录只放逐件文本或只放一份补录表。输入 Y 后先创建并校验完整快照，再按本次预检摘要提交。可加 `--library-uuid` 限定目标库。批量处理前请退出占用该库的程序。

```powershell
& $sk scripts/archive_batch.py $lib --items 'D:\档案导出' --texts 'D:\补录' --archive-name '示例馆'
```

**读回执。** `actions` 中 `create/fill/candidate/skip` 依次表示新题录、首个正文、未采用新稿、原件已核对。页数和时间统计按有效来源计，含跳过项。实写数量只看 `committed`。单件及单份合抄稿上限 32 MiB，单件最多一万页，只扫描指定层。目录表沿用[表格限制](usage.md#catalogue-tables)。预检有冲突则整次不提交，错误样例最多 50 条。写入按 `--batch-docs` 分批（默认 50，范围 1–1000），`partial` 保留此前提交，故障排除后重新预检原目录并使用新摘要续传。只在 `done` 且 `error_count=0` 时视为本次完成。见[时间、出处和版本规则](behavior.md#archive-registration)。

## 建库、导入与任务

| 命令 | 参数及行为 |
|---|---|
| `init <库>` | 初始化目录和数据库；已有库应用待执行迁移。GUI 打开库的确认升级流程见使用指南。 |
| `ingest <库>` | 扫描 `consume/`，`--dry-run` 预检，`--embed` 启用入库后向量化，`--time-scan` 提取时间候选，`--resume-job N` 续传冻结任务。Alpha29 续传桌面补 OCR 时使用[同一恢复流程](models.md#任务中断与恢复)，返回原作业号 `resume_of` 和新作业号 `job_id`。Alpha28 及之前的包请在桌面继续。 |
| `attach <库> <id> <文件>` | 给已有文献挂载文件，并按所选配置处理。 |
| `reocr <库> [<id>]` | 重做单部 OCR；新版业务全库重做需 `--all`。Alpha29 跳过已保存人工校对的页。需替换校对稿时用桌面[明确确认覆盖](behavior.md#修改删除及后续能力)。重做前先备份。 |
| `job <库> list` | `--limit N`，默认列最近 20 项未归档作业。加 `--archived` 只列归档项。 |
| `job <库> archive <任务id>` | 预览单项归档，加 `--through` 预览该编号及以前符合条件的作业。仅已完成且无待恢复请求的作业可归档。核对编号后在原命令末尾追加 `--confirm TOKEN`，清单变化会要求重新预览。 |
| `job <库> restore <任务id>` | 从任务归档恢复到历史列表。同样支持 `--through` 和 `--confirm TOKEN`。只改库内归档标记，不重新执行任务，不删除原件、日志、解析请求或明细，不释放数据库文件空间。 |
| `job <库> status <任务id>` | 查看任务状态、逐文件结果及失败原因，归档后仍可按编号查询。所有 job 子命令支持 `--json`，预览中的 `token` 用于确认。 |
| `job <库> cancel <任务id>` | 补记取消状态；前台进程实际停止用 `Ctrl+C`。 |

当前云端业务可在 `ingest/attach/reocr/embed/ask` 的解析器中看到下列共用参数；具体命令只使用相应角色：

| 参数 | 用途 |
|---|---|
| `--parser-model-id ID` | OCR 服务 ID；和向量服务独立选择。 |
| `--embedding-model-id ID` | 向量服务 ID。 |
| `--ingestion-config FILE` | 本次业务 TOML：OCR/向量选择、页码、分片和文本切块设置。 |
| `--vector-dimension N` | 本次向量维度，须为所选服务支持的维度。 |
| `--no-ocr` | 关闭本次 OCR，仍可导入已有正文和[可靠的 PDF 文字层](models.md#pdf-text)。`reocr` 不接受关闭 OCR。 |
| `--allow-remote` | 同意本次向所选服务发送范围内的图片、原件分片或正文；预检无需此标记。 |

新建库可先用 `ingest <库> --no-ocr --dry-run` 预检纯文本。已有库会沿用已保存业务设置，`--no-ocr` 不会同时关闭向量化。任务接受时冻结配置和原件范围，`--resume-job` 不能同时传新服务、业务配置、向量维度、`--no-ocr`、`--embed` 或 `--engine text`。

`ingest --engine` 支持 `profile/text/mock`，默认 `profile`；`attach` 支持 `profile/mock`，默认未指定；`reocr` 支持 `profile/mock`，默认 `profile`。`mock` 用于合成验收。`--processing-profile ID` 与 `--processing-config FILE` 互斥，是旧配置兼容入口，不能与新版业务参数或 `mock` 混用。

`--device auto|cpu|gpu` 是隐藏兼容参数；`ingest/reocr` 的 `--workers N` 也是旧处理通路的兼容参数。当前云端业务显式传入二者会报错，请在模型服务运行参数中设置。旧教程中的本地 Paddle 引擎名不是当前 `--engine` 选项。

<a id="ocr-audit"></a>

### 本地核对 OCR 疑点（开发源码）

```powershell
sk ocr-audit $lib --limit 1000 --json
sk ocr-audit $lib --doc 16 --limit 500 --json
```

按当前采用版逐页读取 PDF 与图片来源的正文和有效版面块，排除附件、纯文本和无扫描来源的页面。不启动识别、不读原件、不修改库。支持结构 17 起、当前程序能验证的库。文献筛选可选。每次检查 1–10,000 页，默认 1,000，按检查页数分页，即使本次没有疑点也需查看 `next_after`。不为空时在相同条件下传 `--after <上次的值>` 继续。跨次调用不冻结库，长批处理完成后再核对。

`scanned` 为本页检查的库内页数，`pending` 为其中未完成的页，`corrected` 为已经校对的完成页，`flagged` 为有提示的页数。`rows` 只列含疑点的文献编号、文献扫描页号、页 ID、校对状态和原因代码，`labels` 提供说明。提示包括长段连续重复、部分异常年份、方框或替代字符、未收录的注释候选、空正文和无法读取的版面记录。不会自动判断真实空白、漏页或正确率。按[原页核验方法](usage.md#batch-ocr)复查后再决定是否重识别。

## 查询、阅读与导出

| 命令 | 参数及行为 |
|---|---|
| `list <库>` | `--limit 50`、`--offset 0`、`--json`；全目包括元数据、文件与页面计数。 |
| `search <库> <查询>` | 查询支持括号、AND／OR／NEAR 和双引号短语；`--doc ID/--docs 1,2` 圈定，`--all` 全词同页，`--near N` 限词距，默认 OR；`--limit 50`、`--offset 0`、`--full`、`-i/--interactive`、`--json`。 |
| `show <库> <id> [<页>]` | 显示采用版正文，省略页显示整部；`--query TEXT` 高亮词语，`--json` 带版本、页身份和定位链接。 |
| `open <库> <id>` | Windows 默认程序打开第一份原件；`--list` 列出全部源文件。 |
| `export <库> [<查询>]` | 用查询或 `--doc ID` 选目标；`--out DIR` 默认 `<库>/export`，`--limit 20`；支持 `--all/--near N`。输出命中文献全文，每部一个 Markdown，不是只导出命中段落。 |

CLI `search` 默认每部一行；`--doc/--docs/--full/-i` 任一条件使其使用逐页命中。只有 `-i` 进入命中全文交互查看，普通 `search` 不自动进入历史浏览循环。`export` 不提供 `--docs` 和分页。0.6.1 支持 `export --json`。

定位已有出处可用 `open <库> --locate URI`，支持 `shiliao:loc/...` 或 `shiliao:edition/...`。将 `SK_DESKTOP_EXE` 指向目标程序的完整路径，新构建为 `Redstart.exe`，Alpha34 及更早的便携包为 `ShiliaoKB.exe`。也可直接运行 `Redstart.exe --locate URI` 或粘贴到桌面“定位出处”。定位按库、文献、页面及正文版本核验。唤醒已开的窗口时，若其他页面正在编辑或切换受限，请结束当前操作后回到全目接收链接。

表达式与 GUI 共用解析，具体语法、优先级和预算见[全文表达式](behavior.md#全文表达式)，例如 `sk search <库> '(上海 OR 南京) AND 铁路'`。`--all` 将相邻词及分词结果按 AND 组合，`--near N` 将相邻词按指定近邻距离组合；显式运算符和括号仍生效。非法表达式或非法 NEAR 距离在检索前拒绝，`search --json` 输出 `{error: ...}` 并以状态码 2 退出。

### 共用过滤条件

`search/ai-search/ask/export` 都支持 `--tag TAG`、`--type TYPE`、`--year RANGE`、`--confirmed-only`。`--year` 按页面时间区间相交过滤，排除无时间标注的页面；默认含待确认项。范围可写 `1937`、`1930-1949`、`-1900`、`1940-`；负起始写法可用 `--year=-1900` 避免被误认成选项。

`--confirmed-only` 可单独使用，未写 `--year` 时按 1–9999 年内的已确认标注过滤；pending 和无标注页不进入结果。跨页向量片段要求全部来源页满足条件。

`search/ai-search/export` 另支持下表 24 个字段条件，以及 `--pub-year RANGE`、`--isbn ISBN`。多条件 AND，字段匹配简繁归一；ISBN 比较忽略连字符和空格。

| 字段 | 包含 | 不包含 | 全等于 | 开头为 |
|---|---|---|---|---|
| 题名 | `--title` | `--title-not` | `--title-exact` | `--title-prefix` |
| 责任者 | `--author` | `--author-not` | `--author-exact` | `--author-prefix` |
| 出版者 | `--publisher` | `--publisher-not` | `--publisher-exact` | `--publisher-prefix` |
| 出版地 | `--pub-place` | `--pub-place-not` | `--pub-place-exact` | `--pub-place-prefix` |
| 馆藏 | `--archive` | `--archive-not` | `--archive-exact` | `--archive-prefix` |
| 档号 | `--identifier` | `--identifier-not` | `--identifier-exact` | `--identifier-prefix` |

`--pub-year` 比较文献出版年，可从“民国三十七年”“清光绪二十年”等换算到公元年，无法识别的出版年排除。它和页面时间 `--year` 不同。`search --explain` 输出字段条件逐步过滤统计后退出，不调用 LLM。

`search` 还支持 `--pub-year-unknown`、`--item-time-from/--item-time-to`、`--conditions-json`、`--custom-filter`、`--match-unit page|paragraph`、`--text-source adopted|manual|ocr`、`--sort` 和 `--desc`。设置条目时间、条件行、自定义筛选、未知出版年、排序键或切换到同段匹配、非采用版时，命令会进入高级查询。单用默认匹配方式、采用版或 `--desc` 不触发该分支。结果采用桌面全目结构。`--limit` 取正整数，`--offset` 取非负整数。按所需数量返回行和命中详情，`total` 与 `ids` 保持完整范围。`--all`、`--near` 和全局字段限制在排序及 OR 条件组合中仍生效。排序键为 `id/title/author/publisher/place/type/year/itemTime/pages/ocr/vector/tag/relevance/hits/occurrences` 或 `custom.<字段ID>`。

高级条件行是 `{field,op,value,junction}` 数组，字段为 `fulltext/title/author/publisher/place/archive/identifier`，操作为 `contains/not/eq/prefix`，连接为 `AND/OR/NOT`；自定义字段数组沿用[编目字段接口](../src/catalogue_fields.py)。时间概念统一见[时间约定](behavior.md#条目时间与页面年代)。高级分支现已自动转发上述 24 个字段参数、`--pub-year` 和 `--isbn`，可与条目时间、自定义字段、同段匹配及排序组合使用。高级排序中 `--all` 和 `--near` 只改变主检索式的隐式连接。字段参数限定所有 OR 分支。`--explain` 仍仅检查旧字段过滤，不能解释整套高级查询。

```text
sk search <库> 铁路 --author 张澜 --publisher-not 商务 --pub-year 1930-1949
sk search <库> 铁路 --author 张澜 --explain
sk search <库> 铁路 --docs 16,18 --year 1937-1945 --confirmed-only --full
```

<a id="vector-ranking"></a>

### 向量检索的文献与片段排名

开发源码使用结构 18。在已备份升级的库中，先列出现有检索空间。下面的 `$lib` 是资料库目录，`$space` 是从列表取得的完整空间标识。先核对 ID 和页面范围，再决定是否使用带外发授权的命令。

```powershell
sk vector $lib spaces --json
sk embed $lib --doc 12 --structured --dry-run --json
sk embed $lib --doc 12 --structured --allow-remote --json
sk vector $lib spaces --json
sk vector $lib select --space-id $space --confirm --json
sk vector $lib estimate --json
sk vector $lib build --json
sk vector $lib verify --json
sk vector $lib search --rank-by passage --search-mode fast --retrieval hybrid --query '救济灾民' --lexical-query '义赈会 放粮' --allow-remote --json
```

- `spaces` 列出已登记空间、维度、切块规则、已发布块数和可用状态。只有 `select` 改变检索绑定。建立细分候选不会自动抢占当前索引。必要时可用 `--embedding-model-id` 指明向量服务。对选定资料启用辅助切分，另加 `--segment-model-id <LLM服务ID> --allow-segmentation`。恢复该任务也要明确授权。
- 本地快速索引维护使用 `fast-status`、`estimate`、`build`、`verify`，可选 `--space-id`，省略时使用当前空间。`remove --space-id $space --confirm` 仅移除该空间快速副本。用 `status` 核对当前空间的实际覆盖率。
- 使用 `--rank-by passage` 后可选 `--search-mode exact|fast` 和 `--retrieval vector|hybrid`。默认精确、仅向量。混合模式的 `--lexical-query` 可省略。重排另加 `--rerank-service-id <服务ID> --rerank-limit 20 --allow-rerank`，条数可选 20 或 50。详见[正文发送范围](models.md#retrieval-services)。
- MCP 的 `vector_search` 对应字段为 `search_mode`、`retrieval`、`lexical_query`、`rerank_service_id`、`rerank_limit`、`allow_rerank`。服务器须在 `--allow-remote` 之外显式启用 `--allow-rerank`，本次请求还须单独同意。MCP 只读，不能切换库级绑定或构建索引。 本地切换复查用 `rescan_query_id`，不再带重排授权。
- 片段榜的 `requestedMode`、`searchMode`、`indexBackend`、`fallbackReason` 表示请求方式、实际方式、后端与回退原因。`retrieval` 区分向量、混合及仅全文。`rerankStatus` 区分关闭、成功和失败回退。每条看自己的 `scoreKind`。仅全文证据可能没有 `chunkId`，此时用 `spans` 和定位链接读取正式原文。

`sk vector <库> search` 用 `--rank-by document`（默认）或 `--rank-by passage`。MCP 的 `vector_search` 对应参数为 `rank_by`，结果中的 `rankBy` 表示实际排名单位。两者的返回上限分别用 `--top-k` 和 `top_k`，可选 10、20、50，默认 20。

```powershell
sk vector $lib search --query '铁路筹款' --rank-by passage --top-k 20 --allow-remote --json
```

| 排名单位 | 结果与计数 | MCP 的 `vector_passages` |
| --- | --- | --- |
| `document` | 每篇文献一行，`bestPassage` 为最佳片段。 | 用 `library_id`、`query_id`、`doc_id` 分页读该篇片段，含最佳片段。 |
| `passage` | 每组一行，同一期报纸可占多行。`hitId` 标识命中，`groupId` 标识折叠组，`bestPassage` 是代表片段。`passageCount` 含代表及本次已折叠的成员，`matchedDocsTotal` 只统计返回行涉及的去重文献数。 | 用 `library_id`、`query_id`、`group_id` 读取该组已折叠成员。`total` 和 `passages` 都不含代表。 |

MCP 只接受本次会话返回的目标。把 `queryId` 传给 `query_id`，按排名单位传入 `docId` 或 `groupId`，两者只能选一个。`offset` 从 0 开始，`limit` 默认 10，可选 1–20。展开不再次发送问题。收到 `session_stale` 后需重新检索。

MCP 本地复查使用 `vector_search`，仅传 `library_id`、`rescan_query_id`（上次片段查询的 `queryId`）、`search_mode` 和可选的 `top_k`。保留原问题、已提交范围及关键词，不重复编码或调用重排。复查返回新会话，`reusedQueryVector` 为真，`egress.sent` 为假。

CLI 不保留会话。片段模式直接返回 `passageGroups`，以每行的 `groupId` 取成员数组，空数组表示本次没有折叠成员。代表和成员的 `spans` 逐页提供出处，身份齐全时可用 `locationUri` 定位。用 `vector context` 扩读时传入文献 ID、片段的 `chunkId` 和原筛选条件。旧页级索引按整页返回，`chunkId` 为空。切块、折叠与定位边界见[向量检索模式](behavior.md#向量检索模式)。

### AI 检索和向量问答

| 命令 | 参数及行为 |
|---|---|
| `config <库>` | 终端问答 LLM 向导；`--show` 只读，`--no-test` 跳过保存后的连通验证，`--json` 输出配置快照且不进向导。 |
| `ai-search <库> <问题>` | LLM 出词后预览确认；`--yes/--no-preview` 跳过确认，`--rounds N` 最多尝试 N 轮（默认配置值 3）；支持 `--doc/--docs`、旧字段／时间过滤、`--limit 50`、`--json`；联网必须 `--allow-remote`。 |
| `embed <库>` | 补齐向量，用 `--doc/--docs` 圈定，支持[试算、页码与续传](#embed-preview)。`--json` 只输出结果。 |
| `ask <库> <问题>` | 当前索引召回后调用问答 LLM。`--top-k N` 默认 8，支持 `--doc/--docs`、标签、类型和页面时间过滤、`--json`。`--min-score` 限制语义证据的最低相关度，过滤非正分。`--lexical-query` 可在同一范围引入全文命中并按倒数排名融合。`--max-context-chars` 默认 24,000 个字符，计入系统提示、问题、出处与片段。 |

`config` 的库级 `[llm]` 用于问答和出词，环境变量 `SK_LLM_API_KEY` 优先于文件密钥。模型服务目录新增的 `type="llm"` 当前仅供管理及合成连接测试，`models services/service-import/service-test/service-archive` 与GUI共用目录和凭据，测试仍须 `--allow-remote`；它不会自动替换 `ask/ai-search` 的旧配置。完整规则见[LLM连接](models.md#llm连接配置与测试)。`ai-search` 预览回车执行、`e` 改词、`q` 取消；历史浏览循环可用 `?` 查看上下文帮助。

问答没有可用证据时不调用回答模型。输入预算不足时只选能完整放入提示的块，旧页级索引保留原有单页长度限制。回答中的 `[n]` 必须指向实际提供的证据，编号缺失或越界时终止输出。编号检查不能证明结论符合史料，仍须核对出处。权限与实际外发取决于所选模型，问答已有的远端授权要求不变。

库级 LLM 出错时仅报告 HTTP 状态和错误类别。网络重试日志、非 JSON 响应和结构异常不回显供应商原文、请求地址或底层异常。连通验证只报告结果和耗时。正常的检索关键词、回答与引用仍按原命令返回。

当前业务 `embed` 自动按模型和切块策略续传，拒绝旧 `--rebuild`、`--batch`；这两个参数仅留给旧配置通路，分别表示清空该模型旧页向量重算、设置批大小。`--mock` 是隐藏的合成测试参数，不用于正式索引。

<a id="embed-preview"></a>

**试算、补齐与续传**　已有文本块索引且没有另选服务或业务文件时，优先复用当前索引的服务、维度、输入预算和切块策略。无索引时，使用入库设置中明确选择的服务或传入服务 ID。普通补向量更新当前检索绑定，细分候选按[检索空间](#vector-ranking)手动切换。两者保留原入库开关。未指定文献时范围为全库可用正文原件。手录稿及仅有附件作为来源的采用版使用 `edition ... embed`。

```powershell
sk embed $lib --docs 12,16 --pages 1,3-5 --embedding-model-id embedding-qwen --dry-run --json
sk embed $lib --docs 12,16 --pages 1,3-5 --embedding-model-id embedding-qwen --allow-remote --json
sk embed $lib --resume-job 42 --allow-remote --json
sk import $lib bulk --source D:/corpus --limit 20 --embedding-model-id embedding-qwen --dry-run --json
```

每份原件独立计算 `--pages`。省略时沿用业务里已启用的解析范围，否则为全部页。试算不创建任务、不发送正文。查看 `pending_chunks`、`reused_chunks`、`pending_characters`、`estimated_batches` 和 `pending_vector_bytes`，含义与误差见[用量说明](models.md#ocr-usage)。实跑的 `requested_batches` 按应用发起的批次计，不含传输层重试。服务持续不可用时，本命令停止后续原件，`deferred_sources` 为尚未尝试的原件数。部分完成返回 2，检查 `failed_chunks`、`unpublished_runs` 与 `unavailable_pages`。用 `embed --resume-job` 继续原补向量任务时不可同时更改文献、页码或模型。导入任务仍用 `ingest --resume-job`。

当前文本块模式 `ask` 使用本库已选索引，需要 `--allow-remote`；可传同一 `--embedding-model-id` 或同一 `--vector-dimension` 做一致性校验，不能切换成另一模型，也不接受 `--parser-model-id/--ingestion-config/--no-ocr`。没有索引先运行 `embed`。`--top-k` 是召回数量，文本块索引中按片段计算。

## 校对、编目与标注

| 命令 | 参数及行为 |
|---|---|
| `lowconf <库>` | `--threshold 0.85`、`--limit 50`，列已完成且有置信度的低置信页；没有 `--doc` 选项。 |
| `ocr-edit <库> <id> <页>` | `--text TEXT` 或 `--file UTF8文件` 替换整页，标记已校，同步 FTS 并失效向量。`--json` 必须二选一。普通模式省略两者时调 `EDITOR`，Windows 默认记事本。 |
| `meta <库> <id>` | TTY 默认进向导，非交互终端显示当前字段；`--manual` 强制向导，`--json` 只读快照。 |
| `tag <库> list [<id>]` | 列全库标签频次或单部标签；所有动作支持 `--json`。 |
| `tag <库> add/remove <id> <标签>` | 单篇可附加 `--uuid UUID` 在写入事务内检查身份。批量用 `--docs 1,2` 覆盖目标 ID 列表，不能与 `--uuid` 混用。当前批量写法仍保留位置 ID，如 `tag <库> add 1 待核 --docs 1,2`。 |
| `delete <库> <id>` | 默认保留原件，`--keep-files` 为显式兼容写法，`--purge-files` 才回收独享原件。推荐先 `--preview`，核对后同范围 `--confirm TOKEN`；`--json` 必须走令牌流程。无 JSON／令牌的兼容调用直接执行，不追加询问。 |

`meta` 参数式编辑支持 `--title/--author/--doc-type/--archive/--identifier/--date/--publisher/--pub-place/--pub-year/--isbn`，保存来源记为 `manual`；`--date` 是书目显示日期，不是条目时间。向导回车保留、`x` 清空。`--fetch ISBN_OR_TITLE --allow-remote` 查询外部书目，默认保护已有非空值，`--force` 允许覆盖；配 `--json` 仅输出待确认方案，不落库。

安全删除的预览令牌有效 5 分钟、只能使用一次，确认前核验目标和未提交草稿并先生成数据库恢复副本。物理回收开关须与预览一致。数据库副本需配合仍保留的原件，不能代替完整快照。

<a id="page-evidence"></a>

### 按原文核对题录与时间证据

`sk evidence $lib preview --doc-id 16 --pages 1,3 --json` 默认只在本地识别所选采用版页中的纪年。可用 `--candidates-json @候选.json` 提供字段候选。例如 `{"items":[{"field":"author","value":"张三","page":1,"quote":"作者张三","role":"作者"}]}`。引用须能在指定页唯一定位。相对时间还须给出同页可唯一定位的 `anchor`。另选 `--allow-remote` 时才调用库级问答模型提取候选，发送范围限明确选择的页，每次最多 64 页，连同提示合计最多 32,000 字符。

核对原文、版本、字段差异和候选编号后，用 `sk evidence $lib apply --doc-id 16 --confirm-token <预览令牌> --accept 1,3 --json` 保存选中的备注并补空。预览有效期 15 分钟。只接受原题录、采用版和上下文未变的预览。非空字段不会被改写，时间证据保存为原页备注，不更改条目时间和页面年代。预览和写入最多处理 256 条候选，不对模型判断作自动确认。

### 原书页码

```text
sk pagelabel <库> scan <id>
sk pagelabel <库> list <id>
sk pagelabel <库> anchor <id> <扫描页> <原书数字页>
sk pagelabel <库> set <id> <扫描页> <标签> [--volume 卷] [--issue 册]
sk pagelabel <库> confirm <id> <扫描页> [<修正标签>]
sk pagelabel <库> shift <id> 1 +2
sk pagelabel <库> export <id> [--file FILE]
sk pagelabel <库> import <id> --file FILE
```

`scan` 保留已确认项，`anchor` 按锚点重新填充映射，会覆盖已有确认项。`shift` 平移数字标签，跳过非数字；当前语法需要先给一个扫描页占位 `1`，之后才是偏移量 `+2/-2`，占位不限制平移范围。CSV 默认导出路径由命令返回，保留表头后再导入。

所有 `pagelabel` 动作支持 `--json`。旧 CLI 的 `anchor/shift` 不等于桌面页码批量预览流程，使用前核对覆盖范围。

### 条目时间

```text
sk doctime <库> get <id> --json
sk doctime <库> set <id> "公历民国二十五年三月十八日" --json
sk doctime <库> clear <id> --json
```

每篇 0..1 条明确时间或范围，跨页、原件和正文版本共用，结构 17 保存于 `document_times`。支持年份、年月、日期、明确区间及常见年号，保留原文；传统纪年未注明公历或明确为阴历时只归一到年份，拒绝“清末”等无边界表达。完整语义统一见[时间约定](behavior.md#条目时间与页面年代)。`entry time` 提供同一数据的适配接口，JSON 键名不同，见输出表。

### 页面时间

```text
sk pagetime <库> scan <id> [--llm --allow-remote]
sk pagetime <库> list <id>
sk pagetime <库> set <id> <扫描页> <公元年> [--label 原文时间] [--date ISO] [--date-end ISO]
sk pagetime <库> confirm <id> <扫描页> [<修正年>]
sk pagetime <库> export <id> [--file FILE]
sk pagetime <库> import <id> --file FILE
```

ISO 日期支持 `1936`、`1936-03`、`1936-03-18`。`set` 即使给 `--date` 也仍需位置公元年。扫描生成待确认候选并保留已确认项。同页多日期形成最早至最晚范围。

扫描会保留原文纪年。四位公元年日期和明确使用公历的纪年保留有效的月、日。年号、民国纪年没有注明历法时只给年份候选。阴历和闰月也只给年份，未做阴阳历换算。列表和 CSV 的 `calendar` 信息由原文判断，取值为 `gregorian`、`lunar`、`unspecified` 或 `mixed`。旧的待确认自动标注在显示和导出时也按原文限制精度，不改写已确认记录。CSV 导入沿用原文和手工编辑的日期，`calendar` 仅供参考。

`--llm --allow-remote` 会向配置的库级 LLM 发送采用版中尚无标注的非空正文片段并消耗额度，每批最多 10 页，每页至多前 300 字符。只采纳本批中的有效页码，跳过重复、越界或日期无效的响应项。写入前重新核对页身份、采用版、正文和已有标注，期间有变更的页面不写入。未采纳的原因按类型汇总。

### 书签

```text
sk bookmark <库> list <id> [--json]
sk bookmark <库> add <id> <标题> <扫描页> [--level N] [--json]
sk bookmark <库> remove <id> <标题> [--json]
sk bookmark <库> import <id> [--json]
sk bookmark <库> refresh <id> [--json]
```

`import` 从 PDF 内嵌目录导入；`refresh` 在页码映射修订后回填书签显示页码。`--level` 默认 1。修改书签可先 remove 再 add。

### 引用与 BibTeX

```text
sk cite <库> <id> [--page 扫描页] [--style gb] [--json]
sk cite <库> [<id>] --bib [--out FILE] [--json]
sk cite <库> --list-fields [--json]
```

内置风格 `gb/chicago/lsyj/mla/apa`；`--page` 经原书页码映射，无映射时标明扫描页序。BibTeX 不传 ID 时导出全库，默认 `<库>/export/shiliao.bib`。

自定义格式写在 `<库>/config.toml`：

```toml
[cite]
style_mynote = "{author_fallback}：《{title}》，第{page_label}页。"
```

用 `--style mynote` 选择，自定义同名格式优先。字段包括题名、作者、`author_fallback`、类型、`source_archive/source_collection/identifier/date_display`、出版项、ISBN、扫描 `page` 和渲染 `page_label`；完整名称和示例由 `--list-fields` 给出。缺失作者的 `author_fallback` 为“佚名”。

## 备份、检查与模型管理

| 命令 | 参数及行为 |
|---|---|
| `backup <库>` | 数据库、storage、脱敏配置及 manifest 的完整快照，生成后自校验；`--note TEXT`、`--json`。`--estimate` 只返回各盘的估算峰值和可用空间，不生成快照。 |
| `backup-verify <快照>` | 校验 CRC、哈希、数据库及原件引用；`--json`。不需要库参数。 |
| `restore <库> <快照>` | 整体恢复。先识别目标目录，已有库先自动备份。换入前核验归档、原件与版本，失败时回滚。 |
| `doctor <库>` | 默认深查 SQLite、全文词项、登记原件 SHA-256、两类向量、任务及最近备份；系统临时盘余量不足时支持 `SK_TEMP_DIR` 或同盘父目录暂存（绝不写入库内）。加 `--quick` 只查结构、存在性及向量长度；数据库 ≥512 MiB 时快速体检跳过全库 B-tree 页扫描与大表逐行外键全扫，单独核验页与文献、版本、来源文件及解析记录的关系，并把未检项记入 `not_checked`。`shared_storage_count` 提示有硬链接的原件数量。`--json`，发现错误退出 `2`。 |
| `storage-orphans <库> [--quarantine TOKEN] [--json]` | 预览内容哈希校验通过的未引用原件。输入预览令牌后，将该清单移入本库 `backups/orphan-storage-*` 并写出恢复清单。有未收尾作业时只可预览。 |
| `storage-detach <库> [--confirm TOKEN] [--json]` | 预览已登记原件中共享文件身份的数量、大小和路径样本，校验内容后生成令牌。确认时按原摘要逐份复制并原子替换库内路径，不改外部原件。中断后重新预览。内容已变时停止，需从可靠备份找回原件。 |
| `fts <库> status/optimize/check/rebuild [--json]` | `status` 只读报告库大小、页数、缺失索引和旧分词页数。`optimize` 仅补建性能索引并更新查询计划。`check` 将倒排索引与分词列比对，失败退出 `2`。`rebuild` 同时补索引，按批从正式文本重新归一和分词旧页，再重建并核验全文索引。中断后可重跑。见[旧库维护](usage.md#large-library-maintenance)。 |
| `stats <库>` | 文献、文件、页数、时间跨度、状态和向量统计；`--json`。 |
| `models <操作> [<源>]` | 无库参数；服务连接与兼容配置管理，详见下表和[模型服务](models.md)。 |

| models 操作 | 源与作用 |
|---|---|
| `services` / `service-presets` | 列已保存的连接及读取错误 / 列[按平台和类型区分的预设](models.md#模型平台与自动填写)。预设 ID 仅标识模板，不能替代已保存的服务 ID。 |
| `service-import FILE` | 导入服务 TOML。 |
| `service-save FILE` | 保存服务 JSON，`-` 从 stdin 读取；`--expected-revision` 检查修订，`--clear-key` 显式清密钥。使用文件时可 `--api-key-stdin` 从 stdin 读一行密钥，不把密钥放命令参数。 |
| `service-test ID --allow-remote` | 向指定服务发合成样本测试连接。 |
| `service-archive ID` | 归档服务；`--expected-revision REV` 可检查外部修改。 |
| `check-bailian-direct` / `check-mineru-direct` | `--base-url HTTPS地址` 或位置源提供目标，执行官方地址的无凭据直连检查；限制和结果见[直连指南](models.md#bailian-direct)。 |
| `profiles` / `adapters` | 列旧配置兼容视图 / 旧适配器描述。 |
| `config-import FILE` / `validate FILE` / `test ID` | 旧配置导入 / 本地验证 / 连接测试；新配置优先用服务接口。 |
| `status` | 旧模型缓存/环境状态。 |
| `fetch` / `import DIR` | 解析器仍接受，但本地模型下载/缓存导入已暂停，返回说明而不执行。 |

`models` 支持 `--json`，`--device cpu|gpu` 仅为隐藏历史参数。当前配置例统一放在 `examples/model-services/`；旧协议材料保留在测试夹具，不作为新配置模板。

## JSON 输出与脚本契约

**0.7.0a2 的 46 个顶层命令均接受 `--json`。** 输出为一个 UTF-8 JSON 值，保留中文，路径和时间转为字符串。执行失败时检查非零退出码和统一的 `error_detail` 对象，含 `code`、`message`、`retryable` 和可选 `details`。原有 `error` 字符串或对象继续保留。参数解析失败通常为 `invalid_input`，部分受理或部分完成为 `partial_failure`，体检发现错误可返回 `check_failed`。已有业务计数、作业号或部分结果应一并核对。帮助与版本输出仍是文本。

在已生成的 0.6.0 便携包中，下表前六行涉及的十个命令还不接受 `--json`，旧命令的错误也没有统一的 `error_detail`。调用旧包时请按其 `--help` 和退出码处理。

| 命令/模式 | 主要 JSON 形状 |
|---|---|
| `init` | `library`、`migrations`、`schema_version`。 |
| `ingest`、`attach`、`reocr` | 依处理通路返回作业号、状态与完成统计，或挂载结果。`ingest --dry-run` 返回试算。 |
| `open`、`export` | `open --list` 返回文件列表。打开或定位的 `sent` 只表示已发请求。`export` 返回 Markdown 路径 `files` 与 `count`。 |
| `ocr-edit`、`lowconf` | 前者查看 `updated`，后者的 `total` 是受 `limit` 限制的本次返回条数。 |
| `pagetime` | `doc_id`、`action` 和对应的候选、页记录或操作结果。 |
| `restore` | 快照、恢复前备份、恢复后迁移及统计。 |
| `search` 默认聚合 | `{total,offset,limit,rows:[{doc_id,title,hits,pages,snippet}]}`，`total` 为命中文献总数。 |
| `search` 逐页模式 | `{total,offset,limit,rows:[{seq,doc_id,title,page_no,ocr_conf,ocr_text,citation}]}`；`total` 是匹配页总数，不是本批行数。 |
| `search` 高级模式 | 桌面全目对象，含 `total/totalHits/rows/ids/hits/publication/statistics` 等；行使用桌面字段命名，不按旧逐页形状解析。`--explain --json` 返回字段诊断对象。 |
| `list` | `{total,offset,limit,rows:[...]}`；行含 ID、题名、元数据、OCR 状态、页/原件计数、`pdf_path`、`tags`、`vector_ratio`。 |
| `show` | `{doc_id,title,pages:[{page_no,page_uuid,book_page_label,ocr_conf,ocr_engine,text_version,ocr_text,location,location_uri}]}`。 |
| `stats` | 文献/文件/页面统计及 `year_range`、`vector`；没有时间标注时 min/max 为 null。 |
| `cite` | `{doc_id,page_no,style,citation,page_label,page_is_labeled,fields,available_styles,location,location_uri}`。 |
| `cite --list-fields` / `--bib` | `{fields:[{name,desc,example}]}` / `{bib,count}`，`count` 为实际整数。 |
| `bookmark list` / 其他动作 | `{doc_id,total,rows}` / `{doc_id,action,...动作结果}`。 |
| `meta` 只读 / 编辑 | `{doc_id,fields,meta_source}` / `{doc_id,updated,fields}`。 |
| `meta --fetch ...` | `{doc_id,query,query_kind,tried,hit,source,writable,skipped,overwrite,updated,written,requires_confirm}`，只出方案。 |
| `config` | `{path,exists,llm,embed,rag,cite,bookmeta}`；llm 仅给 `api_key_source` 和固定 `api_key_masked`。 |
| `doctime` / `entry time` | `{doc_id,action,item_time}` / `{docId,itemTime}`，未标注为 null；时间对象含 `rawText/calendar/precision/startDay/endDay/startIso/endIso`。 |
| `pagelabel list` / 其他动作 | `{doc_id,rows}` / 扫描、写入、导出等对应结果。 |
| `tag` / `job` / `delete` | 标签或作业列表／动作结果；归档及删除预览含 token，确认后返回执行结果。 |
| `backup` | `{snapshot,files,bytes,stats,verified,format_version}`。 |
| `backup-verify` / `doctor` | `{valid,snapshot,format_version,manifest,warnings}` / `{ok,library,app_version,errors,warnings,checks}`。 |
| `ai-search` | `{rounds,final_rows,final_total,aborted}` 等检索过程字段。 |
| `ask` | `{question,answer,sources,embed_model,llm_model,top_k}`；出处含 `page_no/page_nos/chunk_id/spans/citation/score`。 |
| `embed` | 当前业务返回操作计数及 `job_id/status`；旧模式返回嵌入计数、模型及维度。 |
| `models` | 依操作返回 `services/errors`、`presets`、配置、测试或归档结果。 |
| 桌面适配命令 | 各分派服务的对象；同时核对所需版本、标识、确认字段及上述适配限制，不将注册视为全流程已验证。 |

`list.vector_ratio` 是页面覆盖率；`pdf_path` 是首个优先原件，不是全部原件。`cite.page_label` 无映射时为 null，但 `fields.page_label` 会回退 `p.扫描页序`，二者用途不同。

### 脚本注意事项

- `embed --json` 在旧配置通路也会关闭命令自身的加载提示和进度显示。
- 脚本请显式传 `--json`。模型和写入授权仍需按命令分别提供。

`search --year --json`、`--explain --json`、`ai-search --json` 与全局 `-v --json` 已避免前置提示污染。

普通无时间过滤的聚合查询可这样读取：

```powershell
$result = sk search 'D:\我的资料库' '铁路' --json | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw '查询失败' }
$result.rows | Select-Object doc_id, title, hits
```

参数／查询语法错误通常退出 `2`，部分处理失败也为 `2`；统一服务的待升级为 `3`、库占用为 `75`、权限为 `77`、取消为 `130`。需结合错误 code 和命令判断，不仅看数字。命令帮助可随时重新核对，没有列出 `--json` 的命令不要自行添加。
