<img align="right" src="assets/redstart/redstart-01-perch-orange.png" width="80" height="80" alt="水渠的北红尾鸲图标">

# 水渠（Redstart）

**Windows x64 便携试用版** · [0.7.0 Alpha 4 更新记录](CHANGELOG.md#v0-7-0a4) · [许可协议](LICENSE)

水渠是一款面向历史研究的本地史料管理与检索工具。把报刊、档案和书籍存入资料库后，可以按关键词、年代或语义查找线索，在同一窗口比读正文和原件，再复制带页码的引用。

![水渠 0.6.1 的全目与阅读工作区。左侧列出命中文献，右侧高亮原文中的检索词。图中为虚构资料。](assets/redstart/search-0.6.1.png)

**[下载 Windows x64 便携版（ZIP）](https://github.com/ConsuloEnoch/redstart/releases/download/v0.7.0-alpha.4/Redstart-0.7.0a4-win32-x64-g8cfab959-20270101214313.zip)** · [发布说明与在线验签](https://github.com/ConsuloEnoch/redstart/releases/tag/v0.7.0-alpha.4)

**获取源码**　[运行开发版](https://github.com/ConsuloEnoch/redstart#development) · [Codex 插件](https://github.com/ConsuloEnoch/redstart-codex) · [Zotero 桥接](https://github.com/ConsuloEnoch/redstart-zotero)

GitHub 的「Download ZIP」提供源代码。下列双击启动步骤适用于已经构建好的 Windows 便携包。

## 启动与升级

> **从旧版升级前，请先用旧程序创建并验证完整快照。** 即使资料库结构相同，旧程序也无法恢复由更高版本创建的快照。

1. **下载并解压**　只需下载上方的 Windows ZIP，完整解压到新目录。无需另下签名或校验文件。
2. **启动**　从系统托盘退出旧程序，双击新目录里的 `Redstart.exe`。请保留整个程序目录。便携包内含运行环境，无需另装 Python 或 Node.js。可按发布页说明在线验证 ZIP 签名。程序本身没有 Windows 代码签名，系统可能显示未知发布者。
3. **选择资料库**　首次使用点「新建资料库」，将资料库放在程序目录之外。已有资料库点「打开已有库」。如提示升级，先核对库路径，再点「确认备份并升级」。
4. **核对版本**　在「帮助 → 关于水渠」查看程序版本。包内 `build-info.json` 记录构建信息，`README-TRIAL.md` 提供校验方法和本次构建说明。日常操作可随时查阅「帮助 → 使用帮助」。

## 整理与使用史料

| 要做的事 | 操作 |
| --- | --- |
| 导入文件或目录 | 在「文献管理 → 导入文献」先核对「导入设置」，再选择或拖入资料。目录默认每文件一篇，也可按子目录分篇或整目录合并。检查通过后自动入队。 |
| 批次管理 | 在「文献任务 → 管理批次」暂停、继续或取消。重启后可批量恢复，或仅重试失败项。遇到「结果待确认」先查询结果，避免重复提交。 |
| 编目与标注时间 | 在「全目」右键选择「编辑题录」。每篇文献可标一个时间或区间，条目时间、出版年和页面记载年代分别保存。 |
| 检索与比读 | 「普通检索」可组合全文和题录条件，选择同页或同段落匹配。「向量检索」可按文献或片段排名，也可结合关键词混合检索。双击结果打开阅读标签。 |
| 对照与校对 | 在阅读区切换「正文」「原件」「校对」。可标注原书页码、添加书签和备注。草稿供恢复使用，点「保存正文」才会更新正式正文和全文索引。 |
| 引用与导出 | 在正文中右键点「复制引用与出处」，复制当前页的引用文本。已标原书页码时优先使用原书页码，否则注明扫描页。目录可导出为 CSV，正文可通过命令行逐篇导出为 Markdown。 |

**Zotero 与 Word**　需要书目联动时，将包内的 `.xpi` 文件拖入 Zotero 的「工具 → 插件」，在水渠「设置 → 外部集成」检查连接。在「全目 → 引用 / Zotero」关联书目或批量导入指定分类。准备 Word 引文后，请在 Word 的 Zotero 引用框核对书目并填写页码。

## 本地数据与模型服务

- **离线使用**　关闭「OCR / 文档解析」和「向量化」后，可在本机导入文字稿、提取 PDF 中可靠的文字层，进行全文检索、阅读和校对。需要识别扫描页时，在「全目」右键选择「OCR 处理」。
- **云端处理**　在「设置 → 模型服务」配置连接。OCR 会发送待识别页面，向量化会发送选定正文，向量查询会发送查询文字。辅助切分和重排需要单独授权。提交前请核对接收服务、资料范围和预计用量。已发送的请求即使在本机停止，也可能继续计费。
- **存放位置**　数据库和原件副本保存在所选资料库中。模型服务配置和凭据另存于当前用户的运行目录，默认为 `%LOCALAPPDATA%\ShiliaoKB`。更换程序时保留这两处数据。

## 备份与恢复

在「库管理 → 体检与备份」点「创建完整快照」。验证通过后，另存一份到其他磁盘。需要恢复时，可从欢迎页或「库管理」选择快照，优先恢复到新目录，核对文献、原件和检索结果后再切换。

「库管理 → 迁移与归档」可迁移资料库或创建独立副本。本机加密归档的还原依赖原 Windows 用户的保护凭据，跨机转移请预先保留完整快照。

## 命令行与外部 Agent

**安装水渠 Codex 插件**　先启动一次支持本地插件的 Codex。将水渠完整解压到准备长期保留的位置，双击目录里的 `安装水渠 Codex 插件.cmd`。看见安装成功提示后，重启 Codex，在新会话中输入「列出水渠已授权的资料库」。首次安装不会自动接库。只读接库示例见 `README-TRIAL.md`。插件直接使用本目录的后端，无需另装 Python 或下载源码。移动或换包后，在新目录重新双击安装。

在程序目录打开 PowerShell，运行下列命令查看可用操作。

```powershell
.\resources\sidecar\shiliao-sidecar.exe --cli --help
.\resources\sidecar\shiliao-sidecar.exe --mcp --help
.\resources\sidecar\shiliao-sidecar.exe --codex-plugin --help
```

CLI 支持检索、正文导出、批量导入及库维护，也有写入和删除操作。外部 Agent 可通过同一程序的 `--mcp` 入口以 stdio 方式访问明确指定的库。MCP 工具只读，默认关闭远程调用。请另行核对外部客户端如何处理返回的史料。

## 0.7.0 Alpha 4 使用提示

- **全目与阅览**　放大后可在全目与正文间往返。分页失败时可保留勾选并重试。校对遇到其他标签的更新，请先核对冲突再保存。
- **兼容性**　资料库结构为 19，模型配置格式为 3。从 0.6.1 或 0.7.0 Alpha 1 至 3 切换无需迁移或重建索引。请保留旧版快照，以便回退。
- **Codex 插件 0.4.0**　安装后沿用原有授权，未知权限不生效。检索报刊时可要求「先按页做繁简同查，再按期号核对前后期」。全文查询默认限时 15 秒，遇到超时可缩小日期范围或改查精确短语。
- **出版日期**　可按有据可查的见报日筛选。只有年份或期号时不会自行推算日期。可用随包 CLI 的 `import <库> publication-dates --manifest <清单.csv> --json` 预检校订清单。
- **大库体检**　数据库文件达到 128 MiB 后，深度体检可能漏报部分字段约束异常。重要迁移前请在新目录验证快照能否恢复。
- **跨版续报**　混合检索可能把续文排在前十条之后。查找跨版报道时，建议扩大查看范围并用关键词检索交叉核对。

水渠采用 [GNU AGPL v3](LICENSE) 许可。依赖及资源许可见[第三方声明](THIRD_PARTY_NOTICES.md)。

<!-- repository-only -->

<a id="development"></a>

## 从源码运行

桌面端使用 Electron 和 Vue，与命令行共用 Python 业务核心。请在 Windows 上准备 CPython 3.11 x64。桌面开发另需 Node.js 24 和 [npm 11.11.0](web/package.json)。在仓库根目录打开 PowerShell，依次运行以下命令。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m src.cli --version

Push-Location web
npm ci
Pop-Location
.\.venv\Scripts\python.exe -m gui --dev
```

只用命令行时，完成前三条命令即可。激活虚拟环境后可直接运行 `sk`。桌面端用 `--dev` 启动工作区源码，省略时可能打开已有构建。

如需用开发环境运行[水渠 Codex 本地插件](docs/cli.md#codex-plugin)，安装 Python 依赖后执行 `.\.venv\Scripts\redstart-plugin.exe install`。开发环境和便携包使用同一个插件标识，以最后一次成功安装的位置为准。

主仓库保留两个插件的源文件，便于独立打包和运行集成测试。仅使用插件时，可直接前往上方对应的独立仓库。

## 按任务查阅

| 主题 | 文档 |
| --- | --- |
| 使用与配置 | [使用指南](docs/usage.md) · [模型服务](docs/models.md) · [配置示例](examples/model-services/) · [批量导入 Zotero](docs/usage.md#zotero-batch-import) |
| 自动化与集成 | [CLI 参考](docs/cli.md) · [Codex 插件安装与授权](docs/cli.md#codex-plugin) · [只读 MCP 工具与 Skill](integrations/agent-skill/SKILL.md) |
| 进度与测试 | [0.7.0 Alpha 4 更新记录](CHANGELOG.md#v0-7-0a4) · [项目现状](docs/status.md) · [更新计划](docs/roadmap.md) · [QA 清单](docs/qa.md) |
| 开发与协作 | [开发指南](docs/development.md) · [行为约定](docs/behavior.md) · [GUI 规范](docs/gui/README.md) · [协作约定](AGENTS.md) |
| 构建与发布 | [打包说明](packaging/README.md) · [版本管理](docs/versioning.md) · [发布门禁](RELEASE-CHECKLIST.md) · [历史摘要](docs/archive/README.md) |

请将个人资料库、真实配置和密钥保存在仓库之外。
