"""无 Qt／pywebview 的源码 GUI 启动入口。"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys


# Earlier builds used the same executable name in several checkpoint folders.
# Keep their original priority, from the last reader build to the old default.
_LEGACY_OUTPUTS = (
    "out-reader-workspace",
    "out-document-import-compact", "out-document-import-review", "out-document-import",
    "out-task-download", "out-task-recovery",
    "out-model-services-concurrent", "out-model-services-diagnostics", "out-model-services-global",
    "out-model-services-v3-simple", "out-model-services-v3", "out-cloud-models",
    "out-models-v2-compat", "out-models-v2", "out-r3-actions",
    "out-r2-task-flow", "out-r2-models", "out",
)


def command(root: Path, *, dev: bool = False) -> tuple[list[str], Path]:
    web = root / "web"
    if not dev:
        executable = web / "out" / "Redstart-win32-x64" / "Redstart.exe"
        if executable.is_file():
            return [str(executable)], web
        for output in _LEGACY_OUTPUTS:
            legacy = web / output / "ShiliaoKB-win32-x64" / "ShiliaoKB.exe"
            if legacy.is_file():
                return [str(legacy)], web
    node = shutil.which("node")
    forge = web / "node_modules" / "@electron-forge" / "cli" / "dist" / "electron-forge.js"
    if not node or not forge.is_file() or not (web / "node_modules" / "electron").is_dir():
        raise RuntimeError("未找到 Electron 构建或开发依赖；请在 web 目录执行 npm ci 和 npm run electron:build。")
    return [node, str(forge), "start"], web


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="启动水渠（Redstart）桌面端")
    parser.add_argument("--library", type=Path, help="显式打开的资料库；不自动创建或升级")
    parser.add_argument("--demo", action="store_true", help="打开合成验收库")
    parser.add_argument("--dev", action="store_true", help="直接从源码启动，跳过 Redstart.exe 和旧版检查点")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    try:
        launch, cwd = command(root, dev=args.dev)
        is_node = Path(launch[0]).name.casefold() in {"node", "node.exe"}
        if args.library and not is_node:
            launch.extend(["--library", str(args.library.resolve())])
        if args.demo and not is_node:
            launch.append("--demo")
        env = dict(os.environ)
        env.pop("ELECTRON_RUN_AS_NODE", None)
        env["SK_REPOSITORY_ROOT"] = str(root)
        env["ELECTRON_CACHE"] = str(cwd / ".electron-cache")
        if args.library:
            env["SK_STARTUP_LIBRARY"] = str(args.library.resolve())
        if args.demo:
            env["SK_ELECTRON_DEMO"] = "1"
        # 本入口本身即源码 Python 环境；独立 Electron 包仍使用随包 sidecar。
        env.setdefault("SK_PYTHON", sys.executable)
        subprocess.Popen(launch, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        return 0
    except (OSError, RuntimeError) as exc:
        print(f"无法启动水渠：{exc}", file=sys.stderr)
        return 1
