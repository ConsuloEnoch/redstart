"""Shared plugin profiles may list capabilities introduced by a newer reader."""
import json

import pytest

from src import codex_plugin as plugin
from src.plugin_server import PluginServer
from src.service_errors import ServiceError
from test_codex_plugin import paths


def test_reader_without_archive_can_open_sibling_library(paths, monkeypatch, capsys):
    root, _, config = paths
    plugin.main(["configure", "--config", str(config), "--default", "read",
                 "--library", f"read={root}", "--library", f"work={root}", "--grant", "work=archive"])
    capsys.readouterr()
    before = config.read_bytes()
    assert plugin.read_config(config)[0]["work"].grants == {"archive"}
    monkeypatch.setattr(plugin, "GRANTS", plugin.GRANTS - {"archive"})
    plugin.main(["status", "--config", str(config)])
    assert json.loads(capsys.readouterr().out) == {
        "default": "read", "libraries": {"read": [], "work": []}, "ignored_grants": {"work": ["archive"]},
    }
    server = PluginServer(config)
    assert all(not row["grants"] for row in server.call_tool("list_libraries", {})["libraries"])
    assert "confirm_change" not in {t["name"] for t in server.tool_definitions()}
    assert not server.call_tool("library_inspect", {"library_id": "read"})["remoteEnabled"]
    with pytest.raises(ServiceError) as exc:
        server.call_tool("preview_archive_import", {"library_id": "work"})
    assert exc.value.code == "permission_denied"
    assert config.read_bytes() == before


def test_future_grants_are_inert_and_changes_invalidate_session(paths, capsys):
    root, _, config = paths
    opts = ["configure", "--config", str(config), "--library", f"work={root}"]
    plugin.main(opts)
    data = json.loads(config.read_bytes())
    grants = data["libraries"]["work"]["grants"]
    grants.extend(["edit", "remote-v2", "all"])
    config.write_text(json.dumps(data), encoding="utf8")
    server = PluginServer(config)
    assert server.bindings["work"].grants == {"edit"}
    assert not server.call_tool("library_inspect", {"library_id": "work"})["remoteEnabled"]
    grants.remove("all")
    config.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ServiceError) as exc:
        server.call_tool("list_libraries", {})
    assert exc.value.code == "configuration_changed"

    before = config.read_bytes()
    with pytest.raises(SystemExit):
        plugin.main([*opts, "--grant", "work=edit,remote-v2"])
    assert config.read_bytes() == before
    capsys.readouterr()
    plugin.main(opts)
    assert "整体替换" in capsys.readouterr().err
    assert json.loads(config.read_bytes())["libraries"]["work"]["grants"] == []
    config.write_bytes(before)
    plugin.main(["configure", "--config", str(config), "--clear"])
    assert plugin.read_config(config) == ({}, None)


@pytest.mark.parametrize("grants", [
    "edit", [None], [True], [1], [{}], [[]], [""], [" edit"], ["edit,remote"],
    ["future", "process"], ["future", "rerank"], ["future", "migrate"], ["future", "import"],
])
def test_invalid_profiles_are_not_made_valid_by_forward_compatibility(tmp_path, grants):
    config = tmp_path / "libraries.json"
    item = {"path": str(tmp_path / "example"), "uuid": "test", "grants": grants}
    config.write_text(json.dumps({"format": 1, "libraries": {"example": item}}), encoding="utf8")
    with pytest.raises(ValueError):
        plugin.read_config(config)
