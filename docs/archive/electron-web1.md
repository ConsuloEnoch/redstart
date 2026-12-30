# Electron 宿主与 Web 1 工作台历史

历史摘要，覆盖 2026-10-04 至 2026-10-06。当前运行方式见 [开发说明](../development.md)，交互以 [GUI 行为约定](../behavior.md) 为准，当前交付见 [项目状态](../status.md)。本页测试结果仅为原交付证据，本次整理未重跑。

## 路线与验收

Web 0 的 pywebview/WebView2 路线通过后，前端继续采用 Vue 3、TypeScript、Pinia 和本地 CSS/字体，宿主改为 Electron；Python 业务核心不改为网页业务，也不通过 CLI 转调。旧 pywebview Web 1 R3 留在历史检查点，不再是日常入口。

2026-10-06 用户原文“更新后验收通过，启动 Web 2 开发”。统一 Web 1 验收记录据此确认现用 Electron 0E/1E R4 整体验收通过，包含 17 项总体设计/交互/宿主条款；不是逐项人工操作日志。独立 R1–R4 报告中“待复验/不推进 Web 2”是交付当时状态，后来由本次整体通过取代。

该次通过只覆盖安全宿主与 123 部合成资料工作台，未宣称真实库、OCR、原件、可写校对已经接通；随后授权进入真实建库/导入阶段。

## 宿主与多面板决策

- Electron 主进程负责单实例、托盘、原生视图和 sidecar 生命周期；renderer 使用 sandbox、contextIsolation，关闭 Node 集成，窄 preload 和 IPC sender 校验。静态资源经 `app://` 加载，导航、新窗口和权限默认拒绝，普通运行不开放测试 CDP。
- Python sidecar 使用版本化 JSONL，单帧上限 4 MiB；stdout 仅传协议，日志写运行目录。请求幂等、状态改变请求不重放；当时支持 60 秒内一次崩溃恢复，连续故障不无限重启。
- 未安装包包含 Nuitka standalone sidecar，不要求目标机预装 Python；避免 onefile 启动解压和标准输入转发问题。仅验证当时本机运行，不能据此认定干净机器分发就绪。
- App 级 PanelHost 采用递归 split/group 树，五向拖放、空组折叠、活动分组与最小尺寸约束。Help 使用 WebContentsView，跟随 slot 边界，非活动/拖动/菜单时隐藏并裁剪；Browser/Terminal 未注册，不放无效入口。
- 状态原子保存，坏文件保留；旧偏好只读迁移，恢复布局/页码/滚动但不恢复 dirty 编辑正文。退出前等待落盘，避免立即退出丢最后状态。

## 交互修订脉络

| 日期/修订 | 保留下来的决策 | 后续覆盖 |
| --- | --- | --- |
| 10-04，1E 首稿 | App 级分栏、Document/Source/Diff/TaskLog/Help、重启恢复 | 当时 resourceKey 去重和双击固定后来被 R4 改写 |
| 10-05，R1 | 行式 AND/OR/NOT；AND/NOT 优先；全文 NOT 排除整部；metadata-only OR 不伪造命中；出版时间轴、时间不详、草稿隔离；可收起导航与图标操作 | 合成检索用于验证交互，真实服务另行接入 |
| 10-05，R2 | 浏览器式题名/类型图标/中键关闭；每分组“＋”选书，空标签原位打开 | “已有文献复用原标签”后来改为允许独立副本 |
| 10-05，R3 | 四格布局与贴底滚动；App 级拖动清理；打开跟随活动分组；条目拖入明确标签，dirty 目标保护 | 同书迁移去重不再是当前约定 |
| 10-06，R4 | 同书副本独立；固定与预览拆分；分栏右键关闭保护；跨页多选拖入；每标签命中导航和查询快照 | `tabPolicyVersion=2` 保留旧标签但不把旧普通标签误作固定保护 |

R4 关闭本页可明确关闭固定标签；关闭其他/全部保留固定和未保存标签，且不影响其他分栏。命中导航以召回页为一处，首末不循环，手动翻到非命中页仍可找最近命中；新搜索不污染旧标签。123 部合成资料可以全部打开，旧每栏 64 标签恢复限制已移除，状态文件仍有结构/大小校验。

![R4 固定状态和分栏右键菜单](../gui/assets/electron-stage1-r4-menu.png)

![R4 每标签完整命中导航](../gui/assets/electron-stage1-r4-hit-navigator.png)

## 原验证记录

| 检查点 | 自动结果与边界 |
| --- | --- |
| Electron 0E | Python 463 项；真实 Electron 4 项；Forge Windows x64/Nuitka 构建；当时 npm 审计 0 漏洞 |
| 1E 首稿 | Vitest 24 项、Edge 36 项；原生 Help 边界、恢复与 sidecar 事件验证 |
| R1 | Vitest 32、Edge 48、真实 Electron 5 项 |
| R2 | Vitest 34、Edge 52、真实 Electron 6 项 |
| R3 | Vitest 37、Edge 56、真实 Electron 8 项 |
| R4 / 统一 Web 1 | Vitest 45、Edge 72、真实 Electron 10 项；类型检查与未安装包构建通过 |

各行是逐轮完整/局部测试记录，不累加。R4 未改变 Python 业务核心，Python 463 和依赖审计沿用宿主基线，不能说成本轮重跑。Edge 的 1366/1920、125%/150% 是浏览器视口/缩放矩阵，不能替代 Windows 系统 DPI 与人工观感。Electron 44 的 Playwright 启动兼容问题当时通过测试专用 loopback CDP 验证，普通运行不开放端口。

历史标签包括 `electron-gui-stage-0`、`electron-gui-stage-1` 及 R1–R4，Web 1 的 accepted 依据为上述统一记录；标签/bundle 保留原意，不改写。真实业务的后续变更见 [Web 2 历史](web2.md)。
