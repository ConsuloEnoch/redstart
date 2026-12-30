"""Use synthetic executable headers. Nothing in these tests starts Codex."""
import os
from pathlib import Path

import pytest

from src import codex_locator as locator


def _exe(folder, *, subsystem=3, timestamp=1_700_000_000):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "codex.exe"
    image = bytearray(256)
    image[:2] = b"MZ"
    image[0x3C:0x40] = (128).to_bytes(4, "little")
    image[128:132] = b"PE\0\0"
    image[128 + 24 + 68:128 + 24 + 70] = subsystem.to_bytes(2, "little")
    path.write_bytes(image)
    os.utime(path, (timestamp, timestamp))
    return path.resolve()


@pytest.fixture
def app_bin(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setattr(locator, "_WINDOWS", True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "用户 目录"))
    monkeypatch.setenv("PATH", "")
    return tmp_path / "用户 目录" / "OpenAI" / "Codex" / "bin"


def test_minimal_path_finds_latest_actual_cli_and_skips_stale_folders(app_bin):
    _exe(app_bin / "ffff0000aaaa0000")
    newest = _exe(app_bin / "12345678abcd1234", timestamp=1_710_000_000)
    (app_bin / "deadbeef01234567").mkdir()
    (app_bin / "deadbeef01234567" / "codex.exe").write_bytes(b"MZ")
    _exe(app_bin / "cache", timestamp=1_720_000_000)
    assert locator.locate_codex() == str(newest)


def test_app_cli_preferred_to_generic_path(app_bin, tmp_path, monkeypatch):
    _exe(tmp_path / "bin")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    expected = _exe(app_bin / "1.2.3")
    assert locator.locate_codex() == str(expected)


def test_path_search_ignores_cwd_relative_and_shell_entries(app_bin, tmp_path, monkeypatch):
    _exe(Path.cwd())
    _exe(Path("relative"))
    shim = tmp_path / "scripts"
    shim.mkdir()
    for name in ("codex.cmd", "codex.bat", "codex.ps1"):
        (shim / name).write_text("not a CLI", encoding="utf-8")
    _exe(tmp_path / "gui", subsystem=2)
    expected = _exe(tmp_path / "命令 行")
    _exe(tmp_path / "later")
    monkeypatch.setenv("PATH", os.pathsep.join((
        "", ".", "relative", str(Path.cwd()), str(shim), str(tmp_path / "gui"),
        f'"{expected.parent}"', str(tmp_path / "later"))))
    assert locator.locate_codex() == str(expected)


@pytest.mark.parametrize("link", ["OpenAI", "1234567890abcdef", "codex.exe"])
def test_reparse_points_cannot_redirect_lookup(app_bin, tmp_path, monkeypatch, link):
    _exe(app_bin / "1234567890abcdef")
    fallback = _exe(tmp_path / "tools")
    monkeypatch.setenv("PATH", str(fallback.parent))
    original = locator.is_reparse
    monkeypatch.setattr(locator, "is_reparse",
                        lambda path: (path.is_relative_to(app_bin.parents[2]) and path.name == link)
                        or original(path))
    assert locator.locate_codex() == str(fallback)


def test_missing_cli_does_not_use_cwd_or_network_paths(app_bin, monkeypatch):
    _exe(Path.cwd())
    _exe(Path("OpenAI/Codex/bin/abc0123456789def"))
    monkeypatch.delenv("LOCALAPPDATA")
    monkeypatch.setenv("PATH", os.pathsep.join(("", ".", str(Path.cwd()), r"\\server\bin")))
    monkeypatch.setattr(locator, "is_reparse", lambda path: pytest.fail("network lookup")
                        if str(path).startswith("\\\\") else False)
    with pytest.raises(ValueError, match="Codex CLI.*PATH"):
        locator.locate_codex()


def test_posix_uses_executable_codex_on_absolute_path(app_bin, tmp_path, monkeypatch):
    monkeypatch.setattr(locator, "_WINDOWS", False)
    monkeypatch.setenv("PATH", os.pathsep.join((".", str(tmp_path / "tools"))))
    path = tmp_path / "tools" / "codex"
    path.parent.mkdir()
    path.write_text("synthetic", encoding="utf8")
    monkeypatch.setattr(os, "access", lambda *args: False)
    with pytest.raises(ValueError, match="Codex CLI"):
        locator.locate_codex()
    monkeypatch.setattr(os, "access", lambda name, flag: name == path and flag == os.X_OK)
    assert locator.locate_codex() == str(path)
