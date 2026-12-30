import hashlib
import importlib.util
from pathlib import Path
import tarfile

import pytest


@pytest.fixture
def packer():
    script = Path(__file__).resolve().parents[1] / "packaging" / "pack_portable_xz.py"
    spec = importlib.util.spec_from_file_location("pack_portable_xz", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def build(tmp_path):
    root = tmp_path / "Redstart-0.5.0a39-test"
    (root / "resources").mkdir(parents=True)
    files = {"Redstart.exe": b"sample", "resources/app.asar": b"data" * 300000, "LICENSE": b""}
    checksums = []
    for name, data in files.items():
        (root / name).write_bytes(data)
        checksums.append(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
    (root / "SHA256SUMS.txt").write_text("".join(checksums), encoding="ascii")
    return root


def test_archive_and_sidecar_match_portable_files_and_hide_host_metadata(build, packer):
    result = packer.pack_portable(build)
    output = build.parent / (build.name + ".tar.xz")
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    assert result == {"archive": output.name, "files": 4, "bytes": output.stat().st_size, "sha256": digest}
    assert Path(str(output) + ".sha256").read_text() == f"{digest}  {output.name}\n"
    with tarfile.open(output, "r:xz") as tar:
        assert set(tar.getnames()) == {
            p.relative_to(build.parent).as_posix() for p in build.rglob("*") if p.is_file()
        }
        for member in tar:
            assert member.isfile() and not member.uname and not member.gname
            assert member.uid == member.gid == member.mtime == 0
            assert member.mode == (0o755 if member.name.endswith(".exe") else 0o644)
            assert tar.extractfile(member).read() == (build.parent / member.name).read_bytes()


@pytest.mark.parametrize("suffix", [".tar.xz", ".tar.xz.sha256"])
def test_existing_outputs_never_overwritten(build, packer, suffix):
    existing = build.parent / (build.name + suffix)
    existing.write_bytes(b"previous")
    with pytest.raises(FileExistsError):
        packer.pack_portable(build)
    assert existing.read_bytes() == b"previous"
    assert set(build.parent.iterdir()) == {build, existing}


@pytest.mark.parametrize("change", ["extra", "missing", "modified", "duplicate", "traversal"])
def test_rejects_stale_or_malformed_inventory_without_publishing(build, packer, change):
    if change == "extra":
        (build / "debug.log").write_bytes(b"unexpected")
    elif change == "missing":
        (build / "Redstart.exe").unlink()
    elif change == "modified":
        (build / "Redstart.exe").write_bytes(b"changed")
    else:
        name = "Redstart.exe" if change == "duplicate" else "../elsewhere"
        with (build / "SHA256SUMS.txt").open("a", encoding="ascii") as f:
            f.write("0" * 64 + "  " + name + "\n")
    with pytest.raises(ValueError):
        packer.pack_portable(build)
    assert list(build.parent.iterdir()) == [build]
