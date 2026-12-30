"""Create an optional compact archive from a checksum-gated portable build."""
from __future__ import annotations

import argparse
import hashlib
import json
import lzma
import os
from pathlib import Path
import re
import stat
import tarfile
import tempfile


MANIFEST = "SHA256SUMS.txt"


def _inventory(root: Path) -> dict[str, str]:
    """Match actual paths before using any names from the checksum file."""
    files = set()

    def visit(path: Path) -> None:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("Linked files and directories cannot be packaged")
        if stat.S_ISDIR(info.st_mode):
            for child in path.iterdir():
                visit(child)
        elif stat.S_ISREG(info.st_mode):
            files.add(path.relative_to(root).as_posix())
        else:
            raise ValueError("Unsupported file type in portable directory")

    visit(root)
    data = (root / MANIFEST).read_bytes()
    expected = {MANIFEST: hashlib.sha256(data).hexdigest()}
    for line in data.decode("utf-8").splitlines():
        checksum, _, name = line.partition("  ")
        if not re.fullmatch("[a-f0-9]{64}", checksum) or not name or name in expected:
            raise ValueError("Invalid or duplicate checksum entry")
        expected[name] = checksum
    if len(expected) < 2 or files != expected.keys():
        raise ValueError("Portable directory does not match SHA256SUMS.txt")
    return expected


def _verify(archive: Path, expected: dict[str, str]) -> None:
    remaining = expected.copy()
    with lzma.open(archive, "rb") as stream:
        with tarfile.open(fileobj=stream, mode="r|", bufsize=1 << 20) as tar:
            for item in tar:
                if not item.isfile() or item.name not in remaining:
                    raise ValueError(f"Unexpected archive member: {item.name}")
                with tar.extractfile(item) as handle:
                    digest = hashlib.file_digest(handle, "sha256").hexdigest()
                if digest != remaining.pop(item.name):
                    raise ValueError(f"Checksum mismatch: {item.name}")
        # tar stops at its end marker. Also require a complete XZ stream.
        while stream.read(1 << 20):
            pass
    if remaining:
        raise ValueError("Missing archive members")


def pack_portable(root: Path) -> dict:
    root = root.absolute()
    archive = root.with_name(root.name + ".tar.xz")
    checksum = archive.with_name(archive.name + ".sha256")
    for target in (archive, checksum):
        if os.path.lexists(target):
            raise FileExistsError(target)
    files = _inventory(root)
    expected = {f"{root.name}/{name}": digest for name, digest in files.items()}
    with tempfile.TemporaryDirectory(dir=root.parent) as temp:
        staged = Path(temp) / archive.name
        with tarfile.open(staged, "x:xz", preset=3) as tar:
            for name in sorted(files):
                # Build fresh headers without host account, file mode or timestamps.
                item = tarfile.TarInfo(f"{root.name}/{name}")
                item.mode = 0o755 if name.lower().endswith(".exe") else 0o644
                with (root / name).open("rb") as source:
                    item.size = os.fstat(source.fileno()).st_size
                    tar.addfile(item, source)
        _verify(staged, expected)
        with staged.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        staged_sum = Path(temp) / checksum.name
        staged_sum.write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
        # Both operations must refuse an output created during compression.
        publish = os.rename if os.name == "nt" else os.link
        publish(staged, archive)
        try:
            publish(staged_sum, checksum)
        except OSError:
            archive.unlink()
            raise
    return {"archive": archive.name, "files": len(files), "bytes": archive.stat().st_size, "sha256": digest}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact_dir", type=Path)
    print(json.dumps(pack_portable(parser.parse_args().artifact_dir)))
