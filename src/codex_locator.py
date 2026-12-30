"""Find an installed Codex CLI without starting candidates or invoking a shell."""
from __future__ import annotations

import os
from pathlib import Path
import re

from .maintenance_gate import is_reparse

_WINDOWS = os.name == "nt"
# The app currently uses build hashes. Also accept numeric release directories.
_BUILD = re.compile(r"[a-fA-F0-9]{8,64}|v?[0-9]+(?:\.[0-9]+){0,3}(?:[-+][0-9A-Za-z.-]+)?")


def _local_directory(path: Path) -> bool:
    # Reject relative PATH entries and UNC/device paths before accessing them.
    if not path.is_absolute() or ".." in path.parts or str(path).startswith(("\\\\", "//")):
        return False
    if _WINDOWS:
        # Check parents first, so a junction cannot redirect the lookup.
        for item in (*reversed(path.parents), path):
            if is_reparse(item):
                return False
    return path.is_dir()


def _console_exe(path: Path) -> bool:
    # Windows names are case-insensitive. Do not mistake the Codex.exe GUI
    # for the CLI, or launch a command script via a shell association.
    with path.open("rb") as binary:
        if binary.read(2) != b"MZ":
            return False
        binary.seek(0x3C)
        pe = int.from_bytes(binary.read(4), "little")
        binary.seek(pe)
        if binary.read(4) != b"PE\0\0":
            return False
        # The Subsystem field is at offset 68 of both PE32 and PE32+ optional
        # headers. IMAGE_SUBSYSTEM_WINDOWS_CUI is 3.
        binary.seek(pe + 24 + 68)
        return binary.read(2) == b"\x03\x00"


def _candidate(directory: Path, cwd: Path) -> Path | None:
    try:
        if not _local_directory(directory) or directory.resolve(strict=True) == cwd:
            return None
        path = directory / ("codex.exe" if _WINDOWS else "codex")
        if _WINDOWS and is_reparse(path):
            return None
        target = path.resolve(strict=True)
        if target.parent == cwd or not target.is_file():
            return None
        executable = _console_exe(target) if _WINDOWS else os.access(target, os.X_OK)
        if executable:
            return target
    except (OSError, RuntimeError, ValueError):
        # App updates can leave empty version folders and stale PATH entries.
        pass
    return None


def _app_cli(cwd: Path) -> Path | None:
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "OpenAI" / "Codex" / "bin"
    try:
        if not _local_directory(base):
            return None
        builds = list(base.iterdir())
    except (OSError, ValueError):
        return None
    available = []
    for directory in builds:
        if _BUILD.fullmatch(directory.name):
            exe = _candidate(directory, cwd)
            if exe:
                try:
                    available.append((exe.stat().st_mtime_ns, exe))
                except OSError:
                    continue
    return max(available)[1] if available else None


def locate_codex() -> str:
    """Return an absolute CLI path, including when Explorer has a minimal PATH."""
    cwd = Path.cwd().resolve()
    if _WINDOWS:
        app = _app_cli(cwd)
        if app:
            return str(app)
    # shutil.which on Windows can insert the working directory implicitly.
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if _WINDOWS:
            entry = entry.strip()
            if entry.startswith('"') and entry.endswith('"'):
                entry = entry[1:-1]
        exe = _candidate(Path(entry), cwd)
        if exe:
            return str(exe)
    name = "codex.exe" if _WINDOWS else "codex"
    raise ValueError(f"未找到可用的 Codex CLI。请先安装并启动 Codex 桌面应用，"
                     f"或将 {name} 所在的本机绝对目录加入 PATH 后重试。")
