"""Build a clean reproducible XPI archive for the Redstart Zotero Bridge plugin.

Excludes prototype/ scripts and test artifacts so only runtime extension files
are packaged. Outputs the XPI and prints its SHA-256 digest.
"""
from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent
INCLUDE_FILES = [
    "manifest.json",
    "bootstrap.js",
    "src/bridge.js",
]
FIXED_ZIP_TIME = (2026, 1, 1, 0, 0, 0)


def build_xpi(out_path: Path | None = None) -> tuple[Path, str, str]:
    manifest = json.loads((PLUGIN_ROOT / "manifest.json").read_text(encoding="utf-8"))
    version = str(manifest["version"])
    target = out_path or (PLUGIN_ROOT / "dist" / f"shiliao-zotero-bridge-{version}.xpi")
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel in sorted(INCLUDE_FILES):
            src = PLUGIN_ROOT / rel
            if not src.is_file():
                raise FileNotFoundError(f"missing plugin file: {src}")
            info = zipfile.ZipInfo(rel, date_time=FIXED_ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, src.read_bytes())
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    return target, version, digest


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    path, version, digest = build_xpi(out)
    print(json.dumps({"path": str(path), "version": version, "sha256": digest}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
