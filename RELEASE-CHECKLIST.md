# 发布门禁

本页记录 Beta 与安装发行的阻塞条件。当前阶段和包身份见[项目现状](docs/status.md)，构建步骤见[打包说明](packaging/README.md)，标签规则见[版本规范](docs/versioning.md)。阻塞项完成前不得创建 `v0.5.0-beta.1` 标签。

## 试用构建已有的检查

[便携包脚本](packaging/build_portable.ps1)已集成应用本地 VC++ 运行库、依赖许可收集、CycloneDX SBOM、禁用文件与敏感内容检查、ZIP 回读和 SHA-256 清单。[检查器](packaging/verify_distribution.py)会因缺少所查依赖的许可证而失败。每个发行候选仍需单独验证。

[Alpha29 试用包](docs/archive/web2.md#desktop-alpha29)已使用 Python 3.11.15 通过维护版检查。Beta 候选仍需按下列清单独立核验。[阶段 6 试用包](docs/archive/web2.md#stage6-package)仍使用早期运行时。早期 CPU/GPU、双 worker 和快照测试见[历史证据](docs/archive/design-qt.md)，各自只覆盖当时环境。

## 阻塞项

- [ ] 冻结版本与完整源码输入，核对未跟踪文件、构建环境及输出清单。使用满足项目要求的 CPython 3.11.11+ 维护版重编，或完成新版本适配。
- [ ] 为同一构建记录 Python、前端、Electron 业务回归及[用户人工验收](docs/acceptance.md)，列明失败、跳过与未覆盖范围。
- [ ] 核对最终 ZIP 摘要、包内清单、DLL、字体、项目及依赖许可全文、SBOM 和脱敏结果，排除资料库、真实配置、密钥、测试材料和调试缓存。
- [ ] 在干净 Windows 10/11 构建与启动，验证无预装 Python 或 VC++ 运行库、中文及含空格路径、目录权限、下载来源标记和物理缩放。旧核心与 OCR 分包如需分发则另验。
- [ ] 明确安装及签名方案，验证安装、升级、卸载、配置保留、数据回退和兼容性。现有 Forge 生成可运行目录，用户级 Inno Setup 留待 Beta 评估。
- [ ] 最终发布提交后重建并核对源码快照、Git bundle、产物与记录，确认版本及来源一致，再按规范创建对应标签。
