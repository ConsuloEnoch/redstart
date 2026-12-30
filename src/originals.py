"""Publish digest-checked originals without sharing writable source files."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import tempfile

from .library_inspection import library_file


def verify_file(path: Path, digest: str) -> None:
    with path.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != digest:
            raise ValueError(f'原件与入库摘要不符，未覆盖文件：{path.name}')


def store_copy(root: Path, relative: str, digest: str, source: Path | bytes) -> bool:
    """Return True only for a new file owned by the caller's rollback list.

    The caller holds the library write lock. Even a matching orphan may be
    a hard link left by an older importer. Detach it before reuse.
    """
    target = library_file(root, relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    existed = target.exists()
    if existed:
        verify_file(target, digest)
        if target.stat().st_nlink == 1:
            return False
    output = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
    temp = Path(output.name)
    try:
        with output:
            if isinstance(source, bytes):
                output.write(source)
            else:
                with source.open("rb") as stream:
                    shutil.copyfileobj(stream, output, 1 << 20)
        verify_file(temp, digest)
        if library_file(root, relative).exists() != existed:
            raise ValueError("原件位置在暂存期间发生变化，请重试。")
        if existed:
            verify_file(target, digest)
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
    return not existed
