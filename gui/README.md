# 桌面端开发入口

当前入口是 Electron + Vue + Python sidecar：

```powershell
# 仓库根目录，使用已安装依赖的 Python
.\.venv\Scripts\python.exe -m gui --dev
```

- [开发环境、架构与测试](../docs/development.md)
- [现行行为约定](../docs/behavior.md)
- [功能与待验收状态](../docs/status.md)
- [打包说明](../packaging/README.md)

此目录仍保留 Qt 样机与共用 Python 服务。旧 README 的 M1–M5 过程、信号安全、轮询快照（原“坑 10”）、视觉令牌和字体经验已提炼到 [早期设计与 Qt](../docs/archive/design-qt.md)，不作为当前 Electron 的界面规范。旧源码注释指向本文件时，从该历史入口查阅背景。
