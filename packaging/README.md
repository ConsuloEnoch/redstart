# Windows 构建与打包

先核对[当前构建与资料库兼容范围](../docs/status.md#当前源码与交付)。开发用 Forge 目录、便携试用 ZIP 和安装发行有各自的用途。版本和提交追溯见[版本规范](../docs/versioning.md#4-构建身份与产物)，正式分发条件见[发布门禁](../RELEASE-CHECKLIST.md)。

## 准备环境

Windows x64 使用 CPython 3.11、Node.js 24、项目指定的 npm、Microsoft Edge 和 Nuitka 支持的编译环境。当前发行构建要求 Python 3.11.11 或更高的 3.11 维护版。以下在仓库根目录的 PowerShell 运行。

```powershell
.\.venv\Scripts\python.exe -m pip install -e '.[dev]' nuitka
$env:SK_PYTHON = (Resolve-Path .venv/Scripts/python.exe).Path
Push-Location web
npm ci
Pop-Location
```

## 构建便携试用包

先按[版本规范](../docs/versioning.md)检查 Git 状态和构建输入。使用默认输出，避免继承旧检查点环境变量。完整流程由 [build_portable.ps1](build_portable.ps1) 执行。

```powershell
Remove-Item Env:SK_ELECTRON_CHECKPOINT_OUT -ErrorAction SilentlyContinue
.\packaging\build_portable.ps1 -Python $env:SK_PYTHON
```

脚本运行设计检查和 Forge 打包，加入 Zotero XPI、运行库、项目及依赖许可证、CycloneDX SBOM 和试用说明。随后生成构建信息，检查分发内容，写入文件校验清单并回读 ZIP。输出在 `packaging/out/artifacts/`，目录、ZIP 和 `.zip.sha256` 共用主文件名 `Redstart-<版本>-win32-x64-g<短提交号>-<时间戳>`。

新构建在程序根目录附带图文版 `README.md` 和按构建生成的 `README-TRIAL.md`。前者取自[仓库首页](../README.md)中 `<!-- repository-only -->` 之前的部分，标题自动附加本次版本号。正文链接应在解压目录内可用。仅复制 `README_IMAGES` 列出的图标与截图，更换图片时同步更新构建脚本的输入路径。两种归档均从同一目录生成，说明文件和图片计入校验清单。首次归档的 0.6.0 等旧包未声明 `readme_profile`，仍按原清单复核。

**水渠 Codex 插件**　0.7.0 Alpha 2 至 4 随附 0.4.0，旧版 0.6.1 和 0.7.0a1 也含本地插件。打包器按白名单把安装入口 `安装水渠 Codex 插件.cmd` 和九个模板资源放进便携目录，后者位于 `resources/redstart-plugin/`。构建信息记录 `codex_plugin_profile=local-v1` 与插件版本。安装到用户目录时才生成包含后端绝对路径的本机市场。不得打包已生成的市场、授权清单或 Codex 配置。[安装、接库与迁移](../docs/cli.md#codex-plugin)使用同一套插件入口。复核历史包时请使用对应构建提交的校验器及插件模板。包内 `SHA256SUMS.txt` 采用 UTF-8，ZIP 和 tar.xz 回读时都核对成员名称和摘要。

- 加 `-IncludeTarXz` 时，另从同一份目录生成 `.tar.xz` 和 `.tar.xz.sha256`。[压缩脚本](pack_portable_xz.py)使用 XZ 预设 3，按包内清单核对路径和文件摘要，拒绝额外文件、链接和已存在的目标。打包完成后再启动独立解压副本。
- 便携包准备阶段只精简新复制的后端资源。构建信息的 `jieba_data_profile` 为 `search-v1` 时，[检查器](verify_distribution.py)要求保留主词典和 `finalseg` 数据，拒绝夹带 `lac_small`、`analyse` 与 `posseg` 数据目录。旧包仍允许包含这些目录。更改分词调用或升级 jieba 时重新检查所需资源并复验导入、全文检索和命中定位。
- `-VcRuntimeDir` 可指定受信任的 VC++ 运行库目录。构建会校验 Microsoft 签名。
- PyMuPDF 的扩展使用 Python 稳定 ABI。[后端脚本](build_electron_sidecar.ps1)从指定解释器的 `sys.base_prefix` 复制 `python3.dll`，与 `python311.dll` 一起随包提供。缺少文件时检查该解释器安装是否完整。
- 若 Forge 启动的 `powershell.exe` 无法加载 `Get-AuthenticodeSignature`，请在新的 Windows PowerShell 5.1 会话中检查 `$env:PSModulePath`。确保系统的 `WindowsPowerShell\v1.0\Modules` 优先于从 PowerShell 7 继承的同名模块，再重跑签名校验和构建。
- `-ForceRebuildSidecar` 可在更换解释器或工具链后强制重新编译后端。
- 仅限内部 Alpha 试用构建可显式使用 `-AllowOlderPythonPatch`，结果记在 `python_patch_gate_passed`。正式包须满足维护版本要求并从干净输入重建。
- 脚本校验源码提交、构建输入和后端源码摘要，拒绝重用已有归档名。旧检查点输出变量会在构建进程中清除。测试归档包时请在新进程中清除 `SK_PYTHON`，确保使用包内后端。

## GitHub 预发布

从 0.7.0 Alpha 4 起，发布草稿只上传构建生成的 Windows ZIP，将 SHA-256 写入发布说明。保留本地 `.zip.sha256` 和包内 `SHA256SUMS.txt`。在对应版本标签上运行[签名工作流](../.github/workflows/sign-portable.yml)，提供草稿编号和已核对的 SHA-256。工作流只接受一份已上传的 ZIP，核对归档及构建身份后，将 Sigstore 证明登记到 GitHub。

发布前按 [GitHub CLI 验签说明](https://cli.github.com/manual/gh_attestation_verify)在线核对文件。使用构建标签、完整源码提交和本仓库的工作流约束签名来源。下例中的变量分别填写实际 ZIP 路径、标签和提交号。另将返回声明中的 `releaseAssetId` 与草稿附件编号比对。ZIP 签名与 Windows 应用的 Authenticode 签名分开验证。

```powershell
gh attestation verify $zip --repo ConsuloEnoch/redstart --signer-workflow ConsuloEnoch/redstart/.github/workflows/sign-portable.yml --source-ref "refs/tags/$tag" --source-digest $commit --predicate-type https://github.com/ConsuloEnoch/redstart/attestations/portable-zip/v1 --format json
```

## 复核已有产物

1. 用 `Get-FileHash -Algorithm SHA256 -LiteralPath <归档路径>` 与发布说明或本地归档旁的 `.sha256` 比对，完整解压到新目录。ZIP 和 tar.xz 任选一种，后者可用支持 XZ 的 `tar -xf <归档路径>` 解压。包内 `SHA256SUMS.txt` 用于核对各文件。复核前避免运行程序生成额外缓存。
2. 在仓库根目录用 `.\.venv\Scripts\python.exe packaging/verify_distribution.py verify <解压后的程序目录>` 复查 DLL、许可与包内容。普通复查不写回清单。运行时补丁检查依据执行检查器的 Python，另需读取包内 `build-info.json` 确认实际打包环境。
3. 新构建的 `build-info.json` 记录 `exe_name` 与 `exe_sha256`，复查时会核对 `Redstart.exe` 的名称和摘要。Alpha34 及更早的便携包仍用 `ShiliaoKB.exe`，按原有清单核对。
4. 从托盘退出旧实例，再从解压目录启动包内对应的程序。核对版本、建库、升级、导入及恢复。随包命令入口见 [CLI 与 MCP](../docs/cli.md#入口与外部-agent)。在测试副本上运行以保护归档原件。

## 开发构建与旧流程

### Windows 图标

[多尺寸北红尾鸲图标](../web/public/shiliao.ico)是桌面端的构建输入。[Forge](../web/forge.config.mjs)将它嵌入 `Redstart.exe`，另复制到 `resources/shiliao.ico` 供主窗口和系统托盘加载。Windows 文件属性中的产品名称和文件说明为“水渠（Redstart）”。开发模式直接读取 `web/public` 下的同一文件，浏览器页签也使用它。桌面菜单左侧与页签共用这一图标，标题栏和侧栏不显示字标。更换图标后需重新构建并完全退出旧实例。只复制 EXE 会遗漏运行资源。

### 构建与启动

从 `web` 运行 `npm run electron:build`，默认生成 `web/out/Redstart-win32-x64/Redstart.exe`。Forge 的 `prePackage` 根据后端摘要决定是否调用 [sidecar 构建脚本](build_electron_sidecar.ps1)，使用 `SK_PYTHON` 或仓库的 `.venv`。独立加载项用 `python integrations/zotero-bridge/build_xpi.py` 构建，记录实际来源和摘要。

保留 EXE 及整个 `resources` 目录。常规启动器按[已知目录顺序](../gui/electron_launcher.py)查找检查点，可能优先打开历史版本。源码调试用 `--dev`，Electron 自动化用 `SK_ELECTRON_EXECUTABLE` 指向指定 EXE。界面变更须执行[设计检查与截图核对](../docs/development.md#gui-checks)。

[旧 Windows 流程](build_windows.ps1)用于原核心和 OCR 分包，用 `-Python <解释器路径>` 和 `-Profile core`、`cpu` 或 `cuda126` 分别运行。旧 Inno 脚本对应这些输出，当前 Electron 的安装程序仍待验证。
