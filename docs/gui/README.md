# GUI 开发入口

视觉与组件的权威规则在 [design-system.md](design-system.md)，组合代码在 [patterns.md](patterns.md)。开始任务先核对[项目源码与交付](../status.md#当前源码与交付)，再按下表进入；本页不重复定义规则。

| 要做的事 | 入口 |
| --- | --- |
| 新增／重做正式页面 | [第 6 节页面标准](design-system.md#page-standard) · [每次修改评审](design-system.md#10-每次-gui-修改的评审清单) |
| 选择控件、图标和代码组合 | [参考范式与可交互示例](patterns.md) · [组件来源](../../web/src/components/ui/README.md) · [唯一主题 token](../../web/src/theme.css) |
| 确认已接入／未实施范围 | [组件接入与替换边界](replacement-plan.md)；按业务入口记录，原四批不再作为剩余待办 |
| 提交 GUI 修改前检查 | [强制检查与监测](../development.md#gui-checks)，执行 design:verify 并复核受影响业务截图 |
| 修改查询、任务、阅读和数据动作 | [开发架构](../development.md) · [行为约定](../behavior.md) |
| 修改模型、凭据或连接状态 | [模型配置](../models.md) |
| 登记反馈、复验或人工确认 | [QA 清单](../qa.md) · [当前验收](../acceptance.md) |
| 查运行操作或历史依据 | [使用指南](../usage.md) · [历史摘要与迁移清单](../archive/README.md) |

组件接入不等于人工验收。规范、参考页或已有控件不授权批量改版；具体范围按替换文档、QA 和[路线图](../roadmap.md)核对。

`assets/` 保留旧图片路径。`control-*.jpg` 是当时控件库的合成效果，`gui-reference-*.jpg` 是未采纳的早期整页试作；它们不覆盖现行规范，也不代表生产功能已经可用。当前效果以源码和可运行页面为准。
