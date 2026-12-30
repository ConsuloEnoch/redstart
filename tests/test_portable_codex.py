"""Exercise the frozen host contract without touching an installed user plugin."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from src import codex_plugin as plugin, plugin_operations
from src.plugin_server import PluginServer


def _portable(tmp_path, monkeypatch):
    from test_stage6_distribution import _load_verifier
    folder = tmp_path / "水渠 & Alpha (1)!"
    exe = folder / "resources/sidecar/shiliao-sidecar.exe"
    exe.parent.mkdir(parents=True)
    exe.touch()
    _load_verifier().write_codex_plugin(folder)
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "用户运行目录"))
    monkeypatch.setattr(plugin, "__compiled__", object(), raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    return exe


def test_compiled_command_and_cli_relay(tmp_path, monkeypatch):
    exe = _portable(tmp_path, monkeypatch)
    config = tmp_path / "private" / "库.json"
    market = tmp_path / "marketplace"
    root = plugin.build_marketplace(market, config)
    server = json.loads((root / ".mcp.json").read_text("utf8"))["mcpServers"]["redstart"]
    assert server["command"] == str(exe)
    assert server["args"] == ["--codex-plugin", "serve", "--config", str(config)]
    assert server["cwd"] == str(exe.parent)
    assert server["env"] == {"SK_RUNTIME_DIR": os.environ["SK_RUNTIME_DIR"]}
    assert not config.exists()
    state = PluginServer(config).call_tool("list_libraries", {})
    assert "--codex-plugin configure" in state["setup"] and not state["libraries"]
    calls = []
    def invoke(args, **options):
        calls.append(args)
        assert options["input"] == '{"title":"铁路"}'
        assert options["cwd"] == exe.parent
        return subprocess.CompletedProcess(args, 0, '{"id":1}', "")
    monkeypatch.setattr(subprocess, "run", invoke)
    assert plugin_operations.run_cli(["entry", "lib", "create", "--meta-json", '{"title":"铁路"}']) == {"id": 1}
    assert calls == [[str(exe), "--cli", "entry", "lib", "create", "--meta-json", "-", "--json"]]


def test_move_reinstall_preserves_authorizations_and_fails_on_missing_assets(tmp_path, monkeypatch):
    first = _portable(tmp_path, monkeypatch)
    market = tmp_path / "market"
    config = tmp_path / "libraries.json"
    original = b'{"format":1,"libraries":{}}'
    config.write_bytes(original)
    root = plugin.build_marketplace(market, config)
    new_folder = tmp_path / "新目录"
    first.parents[2].rename(new_folder)
    current = new_folder / "resources/sidecar/shiliao-sidecar.exe"
    monkeypatch.setattr(sys, "executable", str(current))
    plugin.build_marketplace(market, config)
    settings = (root / ".mcp.json").read_text("utf8")
    assert json.loads(settings)["mcpServers"]["redstart"]["command"] == str(current)
    assert config.read_bytes() == original
    (new_folder / "resources/redstart-plugin/integrations/agent-skill/SKILL.md").unlink()
    with pytest.raises(ValueError, match="不完整"):
        plugin.build_marketplace(market, config)
    assert (root / ".mcp.json").read_text("utf8") == settings


@pytest.mark.parametrize("enabled", [False, True])
def test_install_checks_codex_receipt(tmp_path, monkeypatch, enabled):
    _portable(tmp_path, monkeypatch)
    calls = []
    monkeypatch.setattr(plugin, "locate_codex", lambda: "codex.exe")
    def invoke(args, **options):
        calls.append(args)
        assert options["check"] and not options.get("shell")
        status = {"installed": [{"pluginId": plugin.PLUGIN_ID, "installed": True, "enabled": enabled}]}
        return subprocess.CompletedProcess(args, 0, json.dumps(status), "")
    monkeypatch.setattr(subprocess, "run", invoke)
    if enabled:
        assert plugin.main(["install"]) == 0
    else:
        with pytest.raises(SystemExit) as failure:
            plugin.main(["install"])
        assert failure.value.code != 0
    assert [args[:3] for args in calls] == [["codex.exe", "plugin", verb]
                                            for verb in ("marketplace", "add", "list")]
    assert calls[1][-1] == plugin.PLUGIN_ID


def test_sidecar_empty_plugin_stdio(tmp_path):
    # Run the dispatch path as a module in source mode, with an explicit empty profile.
    lines = [
        {"jsonrpc": "2.0", "method": "tools/list", "id": 1},
        {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "list_libraries"}, "id": 2},
    ]
    result = subprocess.run(
        [sys.executable, "-m", "gui.electron_sidecar", "--codex-plugin", "serve"],
        input="".join(json.dumps(msg) + "\n" for msg in lines),
        env={**os.environ, "SK_RUNTIME_DIR": str(tmp_path / "runtime")},
        capture_output=True, encoding="utf8", timeout=20, check=True,
    )
    replies = {r["id"]: r["result"] for r in map(json.loads, result.stdout.splitlines())}
    assert [t["name"] for t in replies[1]["tools"]] == ["list_libraries"]
    assert replies[2]["structuredContent"]["libraries"] == []
