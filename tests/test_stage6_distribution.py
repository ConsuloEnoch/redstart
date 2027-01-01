"""Stage 6 tests for PE DLL audit, license/SBOM gate, leak scan, and lazy PDF hook."""
from __future__ import annotations

import importlib.util
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

from gui import pdf_runtime

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_verifier():
    spec = importlib.util.spec_from_file_location(
        "verify_distribution", REPO_ROOT / "packaging" / "verify_distribution.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_is_os_dll_rejects_vcredist_and_allows_api_sets():
    v = _load_verifier()
    assert v.is_os_dll("KERNEL32.dll") is True
    assert v.is_os_dll("api-ms-win-crt-runtime-l1-1-0.dll") is True
    assert v.is_os_dll("MSVCP140.dll") is False
    assert v.is_os_dll("vcruntime140.dll") is False
    assert v.is_os_dll("vcruntime140_1.dll") is False
    assert v.is_os_dll("concrt140.dll") is False


def test_portable_readme_is_self_contained_and_uses_build_version(tmp_path):
    v = _load_verifier()
    v.write_portable_readme(tmp_path, "1.2.3a4")
    guide = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "# 水渠（Redstart） 1.2.3a4" in guide.splitlines()
    assert "Redstart.exe" in guide and "README-TRIAL.md" in guide
    assert "无需另下签名或校验文件" in guide and ".sigstore.json" not in guide
    assert "repository-only" not in guide and "从源码运行" not in guide
    assert "docs/" not in guide and "examples/" not in guide
    for name in v.README_IMAGES:
        assert name in guide
        assert (tmp_path / name).read_bytes() == (REPO_ROOT / name).read_bytes()
    assert {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()} == {
        "README.md", *v.README_IMAGES,
    }
    checksums = v.write_checksums(tmp_path).read_text(encoding="ascii")
    for name in ("README.md", *v.README_IMAGES):
        assert f"  {name}\n" in checksums
    assert v.scan_for_leaks(tmp_path)["ok"]
    assert not v.scan_for_leaks(tmp_path, extra_forbidden_terms=["Redstart.exe"])["ok"]


def test_portable_readme_gate_preserves_older_archives(tmp_path):
    v = _load_verifier()
    manifest = tmp_path / "build-info.json"
    info = {"software_version": "0.6.0"}
    manifest.write_text(json.dumps(info), encoding="utf-8-sig")
    assert not v.verify_portable_readme(tmp_path)
    info["readme_profile"] = "illustrated-v1"
    manifest.write_text(json.dumps(info), encoding="utf-8-sig")
    assert v.verify_portable_readme(tmp_path)
    v.write_portable_readme(tmp_path, "0.6.0")
    assert not v.verify_portable_readme(tmp_path)
    screenshot = tmp_path / v.README_IMAGES[-1]
    screenshot.unlink()
    assert any(screenshot.name in msg for msg in v.verify_portable_readme(tmp_path))
    info["readme_profile"] = "unknown"
    manifest.write_text(json.dumps(info), encoding="utf-8-sig")
    assert v.verify_portable_readme(tmp_path)


def test_trial_and_migrations_use_current_schema_and_verify_historical_packages(tmp_path):
    v = _load_verifier()
    v.write_trial_readme(tmp_path, app_version="test", git_commit="abcdef", zotero_xpi=None)
    guide = (tmp_path / "README-TRIAL.md").read_text(encoding="utf-8")
    assert guide.startswith("# 水渠（Redstart） test ")
    assert "Redstart-*.zip" in guide and "启动 `Redstart.exe`" in guide
    assert "在线验签" in guide and "GitHub 发布页" in guide
    assert ".sha256" not in guide and ".sigstore.json" not in guide and "SHA256SUMS.txt" in guide
    assert "*.tar.xz" in guide and "继续解压" in guide
    assert r"%LOCALAPPDATA%\ShiliaoKB" in guide
    assert "资料库结构 `19`" in guide and "结构 18 及以下" in guide
    assert "旧版也不能恢复由更高版本创建的快照" in guide
    assert v.CODEX_INSTALLER in guide and "--codex-plugin configure" in guide
    info = tmp_path / "build-info.json"
    files = v.SOURCE_MIGRATIONS
    assert not v.verify_migrations(tmp_path, files)
    assert v.verify_migrations(tmp_path, files[:-1])
    info.write_text('{"database_schema": 17}', encoding="utf-8-sig")
    assert not v.verify_migrations(tmp_path, files[:17])
    assert v.verify_migrations(tmp_path, files[:18])
    assert v.verify_migrations(tmp_path, files)
    info.write_text('{"database_schema": 18}', encoding="utf-8")
    assert not v.verify_migrations(tmp_path, files[:18])
    assert v.verify_migrations(tmp_path, files[:17])
    assert v.verify_migrations(tmp_path, files)
    info.write_text('{"database_schema": 20}', encoding="utf-8")
    assert v.verify_migrations(tmp_path, files)
    info.write_text('{"database_schema": 19}', encoding="utf-8")
    assert not v.verify_migrations(tmp_path, files)
    assert v.verify_migrations(tmp_path, files[:-2] + [files[-1], files[-1]])
    invalid = tmp_path / files[-1].name
    invalid.write_text("SELECT 1", encoding="utf-8")
    assert v.verify_migrations(tmp_path, files[:-1] + [invalid])


def _stage_codex(root, v):
    v.write_codex_plugin(root)
    plugin = json.loads((REPO_ROOT / "integrations/codex/plugin.json").read_text(encoding="utf-8"))
    info = {"software_version": "0.6.1", "codex_plugin_profile": "local-v1",
            "codex_plugin_version": plugin["version"]}
    (root / "build-info.json").write_text(json.dumps(info), encoding="utf-8-sig")
    return info


def test_portable_codex_exact_templates_and_utf8_inventory(tmp_path):
    v = _load_verifier()
    _stage_codex(tmp_path, v)
    assert not v.verify_codex_plugin(tmp_path)
    assert v.scan_for_leaks(tmp_path)["ok"]
    directory = tmp_path / "resources/redstart-plugin"
    expected = {"integrations/agent-skill/SKILL.md", "assets/redstart/redstart-01-perch-orange.png",
                "integrations/codex/marketplace.json", "integrations/codex/mcp.json", "integrations/codex/plugin.json"}
    expected.update(f"integrations/codex/skills/{name}/SKILL.md"
                    for name in ("catalogue", "imports", "processing", "maintenance"))
    assert {p.relative_to(directory).as_posix() for p in directory.rglob("*") if p.is_file()} == expected
    for name in expected:
        assert (directory / name).read_bytes() == (REPO_ROOT / name).read_bytes()
    installer = tmp_path / "安装水渠 Codex 插件.cmd"
    script = installer.read_bytes()
    assert script.startswith(b"@echo off\r\n") and b"\n" not in script.replace(b"\r\n", b"")
    assert b"DisableDelayedExpansion" in script and b"65001" in script
    assert b'"%~dp0resources\\sidecar\\shiliao-sidecar.exe" --codex-plugin install\r\n' in script
    assert b"%*" not in script and b"pause\r\nexit /b %result%" in script
    checksums = v.write_checksums(tmp_path).read_text(encoding="utf-8")
    assert f"{hashlib.sha256(script).hexdigest()}  {installer.name}\n" in checksums
    spec = importlib.util.spec_from_file_location("pack_portable_xz", REPO_ROOT / "packaging/pack_portable_xz.py")
    packer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(packer)
    assert packer._inventory(tmp_path)[installer.name] == hashlib.sha256(script).hexdigest()
    with pytest.raises(ValueError, match="fresh"):
        v.write_codex_plugin(tmp_path)


def test_portable_codex_rejects_mislabeled_build_and_accepts_legacy(tmp_path):
    v = _load_verifier()
    info = _stage_codex(tmp_path, v)
    manifest = tmp_path / "build-info.json"
    for invalid in ({"codex_plugin_profile": "future"}, {"codex_plugin_version": "0.0.0"}):
        manifest.write_text(json.dumps({**info, **invalid}), encoding="utf-8")
        assert v.verify_codex_plugin(tmp_path)
    manifest.write_text('{"software_version":"0.6.0"}', encoding="utf-8")
    assert v.verify_codex_plugin(tmp_path)
    old = tmp_path / "historical"
    old.mkdir()
    (old / manifest.name).write_bytes(manifest.read_bytes())
    assert not v.verify_codex_plugin(old)
    for version in ("0.6.1", "0.7.0a1"):
        (old / manifest.name).write_text(json.dumps({"software_version": version}), encoding="utf-8")
        assert v.verify_codex_plugin(old)
    (old / manifest.name).write_text(json.dumps(info), encoding="utf-8")
    assert v.verify_codex_plugin(old)


def test_portable_zip_rejects_missing_renamed_or_tampered_installer(tmp_path):
    v = _load_verifier()
    root = tmp_path / "Redstart-0.6.1-test"
    root.mkdir()
    _stage_codex(root, v)
    v.write_checksums(root)
    inventory = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in root.rglob("*") if p.is_file()}
    for changed in ("none", "missing", "renamed", "modified"):
        with zipfile.ZipFile(str(root) + ".zip", "w") as archive:
            for name in inventory:
                data = (root / name).read_bytes()
                if name == v.CODEX_INSTALLER:
                    if changed == "missing":
                        continue
                    if changed == "renamed":
                        name = "??? Codex ??.cmd"
                    if changed == "modified":
                        data = b"echo altered"
                archive.writestr(root.name + "\\" + name.replace("/", "\\"), data)
        if changed == "none":
            assert v.verify_portable_zip(root, inventory) == len(inventory)
        else:
            with pytest.raises(ValueError, match="ZIP"):
                v.verify_portable_zip(root, inventory)


@pytest.mark.parametrize("change", ["launcher", "missing", "extra", "mcp", "skill", "link"])
def test_portable_codex_rejects_missing_modified_and_private_files(tmp_path, change):
    v = _load_verifier()
    _stage_codex(tmp_path, v)
    directory = tmp_path / v.CODEX_ROOT / "integrations/codex"
    if change == "launcher":
        (tmp_path / v.CODEX_INSTALLER).write_text("echo unexpected", encoding="utf-8")
    elif change == "missing":
        (directory / "marketplace.json").unlink()
    elif change == "extra":
        (directory / "libraries.json").write_text("{}", encoding="utf-8")
    elif change == "mcp":
        data = {"cwd": r"C:\Users\PrivatePerson\library"}
        (directory / "mcp.json").write_text(json.dumps(data), encoding="utf-8")
    elif change == "skill":
        (directory / "skills/imports/SKILL.md").write_text("sk-abcdefghijklmnopqrstuvwxyz123456", encoding="utf-8")
    else:
        (tmp_path / "shared").hardlink_to(directory / "plugin.json")
    assert v.verify_codex_plugin(tmp_path)
    assert "Codex" in " ".join(v.verify_artifact(tmp_path)["errors"])
    if change in {"extra", "mcp", "skill"}:
        leaks = v.scan_for_leaks(tmp_path)
        assert not leaks["ok"]
        assert "PrivatePerson" not in str(leaks) and "abcdefghijklmnopqrstuvwxyz" not in str(leaks)


@pytest.mark.skipif(os.name != "nt", reason="Windows batch installer")
def test_codex_installer_handles_special_directory_and_forwards_only_install(tmp_path):
    v = _load_verifier()
    root = tmp_path / "水渠 (试用) & A!B!"
    root.mkdir()
    _stage_codex(root, v)
    cmd = Path(os.environ["SystemRoot"]) / "System32/cmd.exe"

    def run(expected):
        return subprocess.run(
            f'"{cmd}" /d /s /c ""{root / v.CODEX_INSTALLER}" ignored"',
            cwd=tmp_path, input=b"\r\n", capture_output=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW,
            env={**os.environ, "B": "should-not-expand", "STUB_RESULT": str(expected)},
        )

    missing = run(0)
    assert missing.returncode == 2  # No sidecar: do not search PATH.
    assert "找不到随包后端".encode() in missing.stdout
    target = root / "resources/sidecar/shiliao-sidecar.exe"
    target.parent.mkdir()
    # Windows' bundled Framework compiler builds an inert argument recorder.
    # No actual Redstart or Codex process, marketplace or user config is touched.
    csc = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    stub = tmp_path / "stub.cs"
    stub.write_text('''using System;
class Stub {
    public static int Main(string[] args) {
        Console.WriteLine("args=" + string.Join("|", args));
        return int.Parse(Environment.GetEnvironmentVariable("STUB_RESULT"));
    }
}
''', encoding="ascii")
    subprocess.run([csc, "/nologo", "/out:" + str(target), stub], cwd=tmp_path, check=True, timeout=30,
                   creationflags=subprocess.CREATE_NO_WINDOW)
    for expected in (0, 23):
        proc = run(expected)
        assert proc.returncode == expected, (proc.stdout, proc.stderr)
        assert b"args=--codex-plugin|install\r\n" in proc.stdout
        assert ("安装成功" if expected == 0 else "安装未完成").encode() in proc.stdout
        assert b"ignored" not in proc.stdout


def _stage_jieba(root: Path):
    sidecar = root / "resources" / "sidecar"
    data = sidecar / "jieba"
    names = ("dict.txt", "finalseg/prob_emit.p", "finalseg/prob_trans.p", "finalseg/prob_start.p",
             "analyse/idf.txt", "posseg/prob_start.p", "lac_small/model_baseline/word_emb")
    for name in names:
        path = data / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode())
    (sidecar / "shiliao-sidecar.exe").write_bytes(b"staged")
    return data


def test_portable_jieba_trim_keeps_search_data_and_rejects_optional_data_in_new_builds(tmp_path):
    v = _load_verifier()
    data = _stage_jieba(tmp_path)
    expected = {name: (data / name).read_bytes() for name in v.JIEBA_SEARCH_FILES}
    manifest = tmp_path / "build-info.json"
    assert not v.verify_jieba_data(tmp_path)
    assert v.trim_jieba_data(tmp_path) > 0
    assert v.trim_jieba_data(tmp_path) == 0
    assert not any((data / name).exists() for name in ("analyse", "lac_small", "posseg"))
    assert {p.relative_to(data).as_posix(): p.read_bytes() for p in data.rglob("*") if p.is_file()} == expected
    manifest.write_text('{"jieba_data_profile":"search-v1"}', encoding="utf-8-sig")
    assert not v.verify_jieba_data(tmp_path)
    (data / "analyse").mkdir()
    (data / "analyse" / "idf.txt").write_bytes(b"extra")
    assert "analyse" in " ".join(v.verify_jieba_data(tmp_path))
    manifest.write_text('{"software_version":"0.5.0a38"}', encoding="utf-8")
    assert not v.verify_jieba_data(tmp_path)
    with pytest.raises(ValueError, match="already packaged"):
        v.trim_jieba_data(tmp_path)
    assert (data / "analyse" / "idf.txt").read_bytes() == b"extra"


@pytest.mark.parametrize("name", ["dict.txt", "finalseg/prob_emit.p", "finalseg/prob_trans.p", "finalseg/prob_start.p"])
def test_portable_jieba_trim_requires_complete_search_data_before_pruning(tmp_path, name):
    v = _load_verifier()
    data = _stage_jieba(tmp_path)
    (data / name).write_bytes(b"")
    with pytest.raises(ValueError, match="Missing or empty"):
        v.trim_jieba_data(tmp_path)
    (data / name).unlink()
    assert name in " ".join(v.verify_artifact(tmp_path)["errors"])
    assert (data / "lac_small" / "model_baseline" / "word_emb").exists()


def test_portable_jieba_trim_refuses_unexpected_files_without_partial_deletion(tmp_path):
    v = _load_verifier()
    data = _stage_jieba(tmp_path)
    custom = data / "posseg" / "other.txt"
    custom.write_bytes(b"preserve")
    with pytest.raises(ValueError, match="Unexpected staged jieba entry"):
        v.trim_jieba_data(tmp_path)
    assert custom.read_bytes() == b"preserve"
    assert (data / "analyse" / "idf.txt").exists()
    assert (data / "lac_small" / "model_baseline" / "word_emb").exists()


def test_redstart_executable_matches_build_info_without_requiring_old_packages_to_rename(tmp_path: Path):
    v = _load_verifier()
    binary = tmp_path / "Redstart.exe"
    manifest = tmp_path / "build-info.json"
    old = tmp_path / "ShiliaoKB.exe"
    old.write_bytes(b"old")
    manifest.write_text('{"database_schema": 19}', encoding="utf-8")
    assert not v.verify_desktop_executable(tmp_path)
    binary.write_bytes(b"current")
    assert v.verify_desktop_executable(tmp_path)
    info = {"exe_name": binary.name, "exe_sha256": hashlib.sha256(binary.read_bytes()).hexdigest()}
    manifest.write_text(json.dumps(info), encoding="utf-8-sig")
    assert not v.verify_desktop_executable(tmp_path)
    binary.write_bytes(b"changed")
    assert v.verify_desktop_executable(tmp_path)
    binary.unlink()
    assert v.verify_desktop_executable(tmp_path)


def test_pe_imports_reads_python_executable_and_rejects_non_pe(tmp_path: Path):
    v = _load_verifier()
    imports = v.pe_imports(Path(sys.executable))
    assert any(name.lower() == "kernel32.dll" for name in imports)
    junk = tmp_path / "not_pe.dll"
    junk.write_bytes(b"hello world")
    with pytest.raises(ValueError, match="MZ"):
        v.pe_imports(junk)


def test_leak_scan_catches_debug_log_sourcemaps_keys_and_user_paths(tmp_path: Path):
    v = _load_verifier()
    (tmp_path / "debug.log").write_text("x", encoding="utf-8")
    (tmp_path / "resources" / "model-worker").mkdir(parents=True)
    (tmp_path / "resources" / "model-worker" / "main.cjs.map").write_text("{}", encoding="utf-8")
    (tmp_path / "resources" / "model-worker" / "bad.py").write_text(
        'k = "sk-abcdefghijklmnopqrstuvwxyz123456"\n'
        r'p = "C:\Users\RealPerson\Desktop\foo"' + "\n",
        encoding="utf-8",
    )
    (tmp_path / "resources" / "sidecar" / "certifi").mkdir(parents=True)
    (tmp_path / "resources" / "sidecar" / "certifi" / "cacert.pem").write_text("PUBLIC CA", encoding="utf-8")
    (tmp_path / "resources" / "sidecar" / "stray.pem").write_text("BAD", encoding="utf-8")
    (tmp_path / "README-TRIAL.md").write_text("safe placeholder D:/your-library\n", encoding="utf-8")
    res = v.scan_for_leaks(tmp_path, extra_forbidden_terms=["SECRET_MARKER"])
    assert res["ok"] is False
    assert all("cacert.pem" not in f["path"] for f in res["findings"])
    assert any("stray.pem" in f["path"] for f in res["findings"])
    kinds = {f["kind"] for f in res["findings"]}
    assert {"forbidden_file", "forbidden_suffix", "api_key_sk", "local_user_path"}.issubset(kinds)


def test_verify_artifact_fails_closed_on_missing_license_and_mit_root(tmp_path: Path):
    v = _load_verifier()
    (tmp_path / "resources" / "sidecar" / "migrations").mkdir(parents=True)
    (tmp_path / "LICENSE").write_text("MIT License", encoding="utf-8")
    (tmp_path / "licenses" / "npm").mkdir(parents=True)
    (tmp_path / "licenses" / "python").mkdir(parents=True)
    (tmp_path / "licenses" / "npm" / "dependencies.json").write_text(
        json.dumps([{"package": "foo", "version": "1.0.0", "files": []}]), encoding="utf-8"
    )
    (tmp_path / "licenses" / "python" / "dependencies.json").write_text(
        json.dumps([{"package": "bar", "version": "2.0.0", "files": []}]), encoding="utf-8"
    )
    res = v.verify_artifact(tmp_path)
    assert res["ok"] is False
    joined = "\n".join(res["errors"])
    assert "AGPLv3" in joined
    assert "foo@1.0.0" in joined
    assert "bar==2.0.0" in joined
    assert "DLL audit failed" in joined


def test_lazy_packaged_pdf_finder_is_oneshot_and_skips_unrelated_imports(monkeypatch, tmp_path: Path):
    # Collection may have loaded the native wrapper in another PDF test.
    monkeypatch.delitem(sys.modules, "pymupdf.mupdf", raising=False)
    called = []
    monkeypatch.setattr(pdf_runtime, "prepare_packaged_pdf", lambda root: called.append(root))
    finder = pdf_runtime._LazyPackagedPdfFinder(tmp_path)
    sys.meta_path.insert(0, finder)
    try:
        assert finder.find_spec("json") is None
        assert called == []
        assert finder in sys.meta_path
        assert finder.find_spec("pymupdf") is None
        assert called == [tmp_path]
        assert finder not in sys.meta_path
    finally:
        if finder in sys.meta_path:
            sys.meta_path.remove(finder)


def test_lazy_packaged_pdf_finder_preserves_an_already_loaded_wrapper(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "pymupdf.mupdf", object())
    called = []
    monkeypatch.setattr(pdf_runtime, "prepare_packaged_pdf", called.append)
    finder = pdf_runtime._LazyPackagedPdfFinder(tmp_path)
    assert finder.find_spec("pymupdf") is None
    assert called == []


def test_python_runtime_license_collection_complete(tmp_path: Path):
    v = _load_verifier()
    manifest = v.collect_python_licenses(tmp_path / "licenses" / "python")
    assert len(manifest) >= 8
    missing = [row for row in manifest if not row["files"]]
    assert missing == [], f"Runtime Python packages missing license texts: {missing}"
