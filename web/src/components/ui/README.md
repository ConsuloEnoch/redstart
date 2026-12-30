# shadcn-vue 组件来源

2026-12-28 [陶橙与灰蓝主题](../../../../docs/gui/design-system.md#3-颜色与主题)沿用下列固定版本。Button 的主操作禁用态改用中性色，链接采用信息色。实心按钮、Checkbox 与 Switch 增加焦点间隔。AlertDialogAction 转发已有 Button 变体，使放弃编辑与保存操作的强调程度不同。未引入新组件库。

2026-12-27 [资料库升级进度](../LibraryUpgradeProgress.vue)复用下列固定版本的 [Card](https://www.shadcn-vue.com/docs/components/card) 与 [Progress](https://www.shadcn-vue.com/docs/components/progress)。升级任务单独处理步骤计数、实际工作量与剩余时间，沿用原有主题、间距和依赖。

2026-12-27 的待 OCR 筛选、用量与失败清单复用下列固定版本。参考 [Dialog](https://www.shadcn-vue.com/docs/components/dialog)、[Progress](https://www.shadcn-vue.com/docs/components/progress) 与 [Blocks](https://www.shadcn-vue.com/blocks) 的布局组合，使用已有 Collapsible、Button 和 Input。弹窗保留独立滚动、固定操作和键盘焦点。进度按篇、失败记录按页呈现，未改变基础组件或依赖。

这些基础组件来自 [unovue/shadcn-vue](https://github.com/unovue/shadcn-vue) 的 `new-york-v4` registry，固定提交为 `de1f76cbb4b319ea26b0dea175dc00c18fce3bd0`（2026-10-22 获取）。原始 MIT 文本保存在 [LICENSE](LICENSE)。

条目：button、card、input、label、field、select、checkbox、table、badge、dialog、alert、progress、tabs、tooltip、separator、dropdown-menu、switch、collapsible、sidebar，以及 sidebar 依赖的 sheet、skeleton。

本次控件库补充同一提交中的 textarea、radio-group、slider、toggle、toggle-group、popover、command、context-menu、alert-dialog、accordion、scroll-area、pagination、resizable、empty、sonner；其中 Sonner 依赖的 `vue-sonner` 由锁文件固定，MIT 许可随其包保留。

由于本机无法连接组件下载站，本次通过 GitHub 连接器读取同一提交下 `apps/v4/public/r/styles/new-york-v4/{name}.json`，提取其中原始组件源码，未用自制控件替代。复制时将 `cn` 导入映射至 `@/lib/utils`，registry 内部 UI 别名映射至 `@/components/ui`；依赖使用 `web/package-lock.json` 锁定版本。

项目调整集中在原组件：控件尺寸、8px 留白、完整焦点 ring、主题颜色与阴影。官方交互 primitives 和组件 API 保留。视觉规则见 [GUI 规范](../../../../docs/gui/design-system.md)，主题唯一源为 `web/src/theme.css`。

必要适配包括：Checkbox 使用原状态提供默认部分选中图标，仅在选中或部分选中时挂载指示器，避免整页勾选变更时逐项等待离场动画；Slider 为实际焦点滑块透传名称，增加可选 `thumbLabels`；Command 同步登记数量与过滤空态；EmptyDescription 正确使用声明的 class；滚动区将可访问名称传入 viewport。Sonner 仅在显式 `data-project-sonner` 范围内适配生成样式。基础组件用于隔离控件库及[单独授权的逐文献导入](../../../../docs/gui/replacement-plan.md#单独授权的导入流程)；通用四批尚未整批替换，实际范围与保留契约见该方案。

`web/src/reference/ReferenceApp.vue` 复用了同一提交中 [sidebar-07](https://github.com/unovue/shadcn-vue/blob/de1f76cbb4b319ea26b0dea175dc00c18fce3bd0/apps/v4/registry/new-york-v4/blocks/sidebar-07/page.vue) 的 SidebarProvider / Sidebar / SidebarInset 外壳结构，按项目导航和示例内容适配。

2026-12-14 [全目与筛选](../../../../docs/gui/replacement-plan.md#catalogue-migration)继续使用上述固定来源。Table 追加可选 `containerAttrs`、`tableStyle` 和公开的 `scrollHost`，使列宽、滚动宿主和表格标识分别落在正确节点。其余调用保留原默认值。未新增基础库或更改依赖版本。
