"""Local Codex installation and explicit, per-library permissions for Redstart."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from .db import LIB_DB_NAME
from .codex_locator import locate_codex
from .library_inspection import readonly_database, validate_schema
from .maintenance_gate import disjoint, is_reparse
from .runtime_paths import runtime_dir

GRANTS = frozenset({"edit", "import", "archive", "export", "tasks", "process", "remote", "rerank",
                    "backup", "delete", "upgrade", "restore", "migrate"})
ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "redstart@redstart-local"


def sidecar() -> Path | None:
    # Nuitka standalone places the interpreter and the compiled entry in one EXE.
    if "__compiled__" in globals():
        return Path(sys.executable).resolve(strict=True)
    return None


def cli_launcher():
    exe = sidecar()
    if exe is not None:
        return [str(exe), "--cli"], exe.parent
    return [sys.executable, "-X", "utf8", "-m", "src.cli"], ROOT


@dataclass(frozen=True)
class Binding:
    path: Path
    uuid: str
    grants: frozenset[str] = frozenset()
    inbox: Path | None = None
    destination: Path | None = None
    # Include changes to unsupported grants in live-session revocation checks,
    # but never expose them through the effective permissions in "grants".
    ignored_grants: frozenset[str] = frozenset()

    def identity(self):
        """Reject a replacement library, even if it has the same numeric document IDs."""
        if self.path.resolve() != self.path or not self.path.is_dir() or is_reparse(self.path):
            raise ValueError("资料库目录失效，请重新配置。")
        with readonly_database(self.path) as db:
            schema = validate_schema(db)
            if schema < 12:
                raise ValueError("旧库尚无稳定身份，请先在桌面备份升级。")
            row = db.execute("SELECT library_uuid FROM library_identity WHERE singleton=1").fetchone()
            if not row or not row[0] or (self.uuid and row[0] != self.uuid):
                raise ValueError("资料库身份已改变，请重新配置。")
            st = (self.path / LIB_DB_NAME).stat()
            return row[0], schema, st.st_dev, st.st_ino


def _pairs(items):
    result = {}
    for spec in items:
        alias, _, value = spec.partition("=")
        if (not re.fullmatch(r"[\w-]{1,64}", alias) or not value.strip() or alias in result):
            raise ValueError("请使用唯一的 别名=值。别名仅含文字、数字、下划线或连字符。")
        result[alias] = value.strip()
    return result


def _parse(data, *, allow_unknown_grants=False):
    if (not isinstance(data, dict) or set(data) - {"format", "default", "libraries"}
            or data.get("format") != 1 or not isinstance(data.get("libraries"), dict)):
        raise ValueError("无法读取插件配置。")
    bindings = {}
    for alias, item in data["libraries"].items():
        if (not re.fullmatch(r"[\w-]{1,64}", alias) or not isinstance(item, dict)
                or not isinstance(item.get("uuid"), str) or not item["uuid"]
                or not isinstance(item.get("grants"), list)
                or not all(isinstance(g, str) and re.fullmatch(r"\w[\w.:-]*", g) for g in item["grants"])):
            raise ValueError("无效的库别名、身份或权限。")
        declared = frozenset(item["grants"])
        ignored = declared - GRANTS
        if ignored and not allow_unknown_grants:
            raise ValueError("未支持的插件权限，请用 configure --help 核对。")
        grants = declared & GRANTS
        b = Binding(Path(item["path"]), item["uuid"], grants,
                    Path(item["inbox"]) if item.get("inbox") else None,
                    Path(item["destination"]) if item.get("destination") else None,
                    ignored_grants=ignored)
        if not all(p.is_absolute() for p in (b.path, b.inbox, b.destination) if p):
            raise ValueError("配置路径须为绝对路径。")
        if ("import" in grants) != bool(b.inbox) or ("migrate" in grants) != bool(b.destination):
            raise ValueError("授权 import 时须配对 --inbox，授权 migrate 时须配对 --destination。")
        if ("rerank" in grants or "process" in grants) and "remote" not in grants:
            raise ValueError("重排或模型处理需同时明确授予 remote。")
        bindings[alias] = b
    default = data.get("default")
    if default is not None and default not in bindings:
        raise ValueError("默认别名必须属于已授权的资料库。")
    return bindings, default


def _write(path: Path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if is_reparse(path.parent) or path.is_symlink() or (path.exists() and is_reparse(path)):
        raise ValueError("插件配置或目标位置不能使用链接。")
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def configure(args, config: Path):
    # Never overwrite an unrelated file supplied by mistake, even on --clear.
    previous, _ = read_config(config)
    libs = _pairs(args.library)
    grants, sources, destinations = map(_pairs, (args.grant, args.inbox, args.destination))
    if (set(grants) | set(sources) | set(destinations)) - set(libs):
        raise ValueError("授权与目录只能分配给本次指定的别名。")
    if args.clear == bool(libs) or (args.clear and args.default):
        raise ValueError("请明确指定 --library 或 --clear。")
    data = {"format": 1, "default": args.default or (next(iter(libs)) if len(libs) == 1 else None),
            "libraries": {}}
    paths = {alias: Path(raw).resolve(strict=True) for alias, raw in libs.items()}
    for alias, root in paths.items():
        disjoint(root, config)
        uid = Binding(root, "").identity()[0]
        item = {"path": str(root), "uuid": uid,
                "grants": sorted(set(grants[alias].split(","))) if alias in grants else []}
        if alias in sources:
            inbox = Path(sources[alias]).resolve(strict=True)
            if not inbox.is_dir():
                raise ValueError("导入白名单需要已存在的目录。")
            for lib in paths.values():
                disjoint(lib, inbox)
            disjoint(inbox, config)
            item["inbox"] = str(inbox)
        if alias in destinations:
            target = Path(destinations[alias]).absolute()
            if target.is_symlink() or target.exists() or not target.parent.is_dir():
                raise ValueError("请指定父目录已存在的新迁移目录。")
            for lib in paths.values():
                disjoint(lib, target)
            disjoint(config, target)
            item["destination"] = str(target.resolve())
        data["libraries"][alias] = item
    _parse(data)
    if any(b.ignored_grants for b in previous.values()):
        print("configure 将整体替换授权清单，也会移除本版本不支持的权限。", file=sys.stderr)
    _write(config, data)
    return data


def read_config(path: Path):
    if not path.exists():
        return {}, None
    if is_reparse(path) or is_reparse(path.parent):
        raise ValueError("插件配置不能使用链接。")
    return _parse(json.loads(path.read_text(encoding="utf-8-sig")), allow_unknown_grants=True)


def build_marketplace(output: Path, config: Path):
    """Only copy packaged resources. User library mappings never enter the marketplace."""
    exe = sidecar()
    if exe is not None:
        templates = exe.parent.parent / "redstart-plugin" / "integrations" / "codex"
    elif (ROOT / "integrations" / "codex" / "plugin.json").is_file():
        templates = ROOT / "integrations" / "codex"
    else:
        templates = Path(sys.prefix) / "share" / "shiliao-kb" / "integrations" / "codex"
    output = output.absolute()
    disjoint(output, config)
    marker = output / ".redstart-local"
    if output.exists() and (is_reparse(output) or (any(output.iterdir()) and (
            not marker.is_file() or is_reparse(marker)
            or json.loads(marker.read_text(encoding="utf8")) != {"plugin": PLUGIN_ID}))):
        raise ValueError("请选择空目录或水渠生成的本地插件目录。")
    if output.exists() and any(is_reparse(child) or (child.is_file() and child.stat().st_nlink != 1)
                               for child in output.rglob("*")):
        raise ValueError("插件目录内不能包含链接。")
    plugin = output / "plugins" / "redstart"
    def read(name):
        return json.loads((templates / name).read_text(encoding="utf-8"))
    manifest = read("plugin.json")
    marketplace = read("marketplace.json")
    mcp = read("mcp.json")
    server = mcp["mcpServers"]["redstart"]
    # Codex starts stdio servers with a reduced environment. Share the desktop
    # runtime explicitly for drafts, model bindings and CLI continuation tokens.
    if exe is not None:
        server.update(command=str(exe), cwd=str(exe.parent), args=["--codex-plugin", "serve"])
    else:
        server.update(command=sys.executable, cwd=str(ROOT))
    server["env"] = {"SK_RUNTIME_DIR": str(runtime_dir().resolve())}
    server["args"].extend(["--config", str(config.resolve())])
    files = {"skills/shiliao-kb/SKILL.md": templates.parent / "agent-skill" / "SKILL.md",
             "assets/redstart.png": templates.parents[1] / "assets" / "redstart" / "redstart-01-perch-orange.png"}
    for name in ("catalogue", "imports", "processing", "maintenance"):
        files[f"skills/{name}/SKILL.md"] = templates / "skills" / name / "SKILL.md"
    if not all(source.is_file() and not is_reparse(source) for source in files.values()):
        raise ValueError("插件资源不完整，请完整解压水渠便携包后再试。")
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    _write(marker, {"plugin": PLUGIN_ID})
    # The native Codex layout supports a pinned executable outside the plugin cache.
    _write(plugin / ".mcp.json", mcp)
    _write(plugin / ".codex-plugin" / "plugin.json", manifest)
    for rel, source in files.items():
        dest = plugin / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.resolve().is_relative_to(output.resolve()) or dest.is_symlink():
            raise ValueError("插件资源路径异常。")
        shutil.copyfile(source, dest)
    _write(output / ".agents" / "plugins" / "marketplace.json", marketplace)
    return plugin


def install(codex: str, output: Path):
    # Don't look up a user-controlled executable relative to the unpacked package.
    def invoke(*args, **kwargs):
        return subprocess.run([codex, "plugin", *args], check=True, **kwargs)
    invoke("marketplace", "add", str(output))
    invoke("add", PLUGIN_ID)
    status = invoke("list", "--marketplace", "redstart-local", "--json",
                    capture_output=True, encoding="utf-8")
    if not any(p.get("pluginId") == PLUGIN_ID and p.get("installed") and p.get("enabled")
               for p in json.loads(status.stdout).get("installed", [])):
        raise ValueError("Codex 尚未启用水渠，请在插件列表核对。")
    print("已安装并启用「水渠 Redstart」。请在 Codex 新会话中询问「列出水渠已授权的资料库」。")
    if sidecar() is not None:
        print("请保留整个便携目录。移动或换包后，在新目录重新运行安装程序。安装不会自动连接资料库。")


def main(argv=None):
    parser = argparse.ArgumentParser(description="水渠本地 Codex 插件")
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("configure", "status", "build", "install", "serve"):
        p = commands.add_parser(name)
        p.add_argument("--config", type=Path, help="指定独立的本机授权配置文件")
        if name in ("build", "install"):
            p.add_argument("--output", type=Path, help="本机插件市场目录")
        if name == "configure":
            for field in ("library", "grant", "inbox", "destination"):
                p.add_argument(f"--{field}", action="append", default=[], metavar="ALIAS=VALUE",
                               help="逗号分隔，可选 " + ",".join(sorted(GRANTS)) if field == "grant" else None)
            p.add_argument("--default", help="默认库别名")
            p.add_argument("--clear", action="store_true", help="移除插件所有接库授权")
    args = parser.parse_args(argv)
    config = (args.config or runtime_dir() / "codex" / "libraries.json").absolute()
    try:
        if args.action == "serve":
            from .mcp_server import run_stdio
            from .plugin_server import PluginServer
            server = PluginServer(config)
            if sys.platform == "win32" and any({"archive", "import"} <= b.grants
                                               for b in server.bindings.values()):
                # openpyxl imports NumPy. On Windows the native extension can
                # stall on its first load in the tool worker while the main
                # thread waits for the next frame on the open stdin pipe.
                import numpy  # noqa: F401
            return run_stdio(server)
        if args.action in ("build", "install"):
            codex = locate_codex() if args.action == "install" else None
            output = (args.output or runtime_dir() / "codex" / "local-marketplace").absolute()
            plugin = build_marketplace(output, config)
            print(f"插件目录 {plugin}", flush=True)
            if codex:
                install(codex, output)
        else:
            if args.action == "configure":
                configure(args, config)
            libs, default = read_config(config)
            status = {"default": default, "libraries": {k: sorted(v.grants) for k, v in libs.items()}}
            ignored = {k: sorted(v.ignored_grants) for k, v in libs.items() if v.ignored_grants}
            if ignored:
                status["ignored_grants"] = ignored
            print(json.dumps(status, ensure_ascii=False))
    except subprocess.CalledProcessError as exc:
        parser.error(f"Codex 执行失败（退出码 {exc.returncode}）。请确认已更新 Codex 且支持本地插件。")
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
