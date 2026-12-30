"""Zero-dependency Windows portable distribution preparer & release gate.

Covers:
1. Pure-stdlib PE32/PE32+ import table audit for resources/sidecar/ (catches
   missing non-OS DLLs such as MSVCP140.dll).
2. Project AGPLv3 LICENSE, THIRD_PARTY_NOTICES.md, SIL OFL 1.1, Electron MIT,
   shadcn-vue MIT, and fail-on-missing-license collection for all locked
   runtime npm packages and Python runtime dependency closure.
3. CycloneDX 1.5 JSON SBOM generation (sbom.cdx.json).
4. Sanitization/leak scan (no debug.log, source maps, .env, personal DBs,
   private keys, API keys, or local user profile paths).
5. Illustrated README, build-specific trial guide and SHA256SUMS.txt generation.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata as md
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import stat
import struct
import sys
import tomllib
from datetime import datetime, timezone
import uuid
import zipfile

REPO_ROOT = Path(__file__).resolve().parent.parent
SOURCE_MIGRATIONS = sorted((REPO_ROOT / "migrations").glob("[0-9][0-9][0-9]_*.sql"))
CURRENT_SCHEMA = max(int(path.name[:3]) for path in SOURCE_MIGRATIONS)
KEEP_LOCALES = {"zh-CN.pak", "zh-TW.pak", "en-US.pak", "en-GB.pak"}
README_IMAGES = (
    "assets/redstart/redstart-01-perch-orange.png",
    "assets/redstart/search-0.6.1.png",
)
CODEX_INSTALLER = "安装水渠 Codex 插件.cmd"
CODEX_ROOT = Path("resources/redstart-plugin")
CODEX_FILES = (
    "integrations/codex/plugin.json",
    "integrations/codex/mcp.json",
    "integrations/codex/marketplace.json",
    "integrations/codex/skills/catalogue/SKILL.md",
    "integrations/codex/skills/imports/SKILL.md",
    "integrations/codex/skills/processing/SKILL.md",
    "integrations/codex/skills/maintenance/SKILL.md",
    "integrations/agent-skill/SKILL.md",
    "assets/redstart/redstart-01-perch-orange.png",
)
JIEBA_DATA = Path("resources/sidecar/jieba")
JIEBA_SEARCH_FILES = ("dict.txt", "finalseg/prob_start.p", "finalseg/prob_emit.p", "finalseg/prob_trans.p")
JIEBA_OPTIONAL_DIRS = ("lac_small", "analyse", "posseg")
LICENSE_FILE_RE = re.compile(r"(?:^|[-_.])(licen[cs]e|copying|notice)([._-]|$)", re.I)

# Explicitly exclude VC++ Redistributable DLLs (msvcp140*, vcruntime140*,
# concrt140*, vcomp140*, msvcr1*) so missing app-local copies always fail.
OS_DLLS = frozenset({
    "advapi32.dll", "avrt.dll", "bcrypt.dll", "bcryptprimitives.dll",
    "cabinet.dll", "cfgmgr32.dll", "combase.dll", "comctl32.dll",
    "comdlg32.dll", "credui.dll", "crypt32.dll", "cryptui.dll",
    "d3d11.dll", "dbghelp.dll", "dnsapi.dll", "dwmapi.dll", "dxgi.dll",
    "fwpuclnt.dll", "gdi32.dll", "gdiplus.dll", "glu32.dll", "imagehlp.dll",
    "imm32.dll", "iphlpapi.dll", "kernel32.dll", "kernelbase.dll", "msi.dll",
    "msimg32.dll", "msvcrt.dll", "mswsock.dll", "ncrypt.dll", "netapi32.dll",
    "netutils.dll", "normaliz.dll", "ntdll.dll", "ole32.dll", "oleaut32.dll",
    "opengl32.dll", "pdh.dll", "powrprof.dll", "profapi.dll", "propsys.dll",
    "psapi.dll", "rasapi32.dll", "rpcrt4.dll", "sechost.dll", "secur32.dll",
    "setupapi.dll", "shcore.dll", "shell32.dll", "shlwapi.dll", "sspicli.dll",
    "ucrtbase.dll", "urlmon.dll", "user32.dll", "userenv.dll", "uxtheme.dll",
    "version.dll", "winhttp.dll", "wininet.dll", "winmm.dll", "winnsi.dll",
    "winspool.drv", "wintrust.dll", "wkscli.dll", "wldap32.dll", "ws2_32.dll",
    "wtsapi32.dll",
})
VC_REDIST_RE = re.compile(r"^(?:msvcp\d+|vcruntime\d+|concrt\d+|vcomp\d+|msvcr1\d+)\w*\.dll$", re.I)

FORBIDDEN_FILENAMES = re.compile(
    r"^(?:debug\.log|\.env(?:\..+)?|library\.sqlite3(?:-wal|-shm)?|"
    r"processing-profiles.*\.json|recent-libraries.*\.json|libraries\.json)$",
    re.I,
)
FORBIDDEN_SUFFIXES = frozenset({".map", ".pem", ".key", ".pfx"})
ALLOWED_CERT_FILES = frozenset({"resources/sidecar/certifi/cacert.pem"})
SECRET_TEXT_PATTERNS = [
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    ("api_key_sk", re.compile(r"\bsk-(?!your-|example|test|demo|synthetic)[A-Za-z0-9_-]{24,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    ("local_user_path", re.compile(r"(?i)[A-Z]:[/\\]Users[/\\](?!Public\b|Default\b|your[-_]|example\b|user\b)[^/\\\s\"'<>|]+[/\\]")),
]
SCANNABLE_TEXT_SUFFIXES = frozenset({".py", ".json", ".md", ".txt", ".toml", ".cfg", ".ini", ".cmd"})
MIN_PYTHON_PATCH = (3, 11, 11)


def is_os_dll(name: str) -> bool:
    low = name.lower()
    if VC_REDIST_RE.match(low):
        return False
    if low.startswith(("api-ms-win-", "ext-ms-")):
        return True
    return low in OS_DLLS


def pe_imports(path: Path) -> list[str]:
    """Parse PE32/PE32+ import directory DLL names using pure stdlib."""
    data = path.read_bytes()
    if len(data) < 0x40 or data[:2] != b"MZ":
        raise ValueError(f"Not a valid PE file (missing MZ): {path}")
    pe_offset = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_offset + 24 > len(data) or data[pe_offset:pe_offset + 4] != b"PE\x00\x00":
        raise ValueError(f"Not a valid PE file (missing PE signature): {path}")
    num_sections = struct.unpack_from("<H", data, pe_offset + 6)[0]
    opt_size = struct.unpack_from("<H", data, pe_offset + 20)[0]
    opt_offset = pe_offset + 24
    if opt_offset + opt_size > len(data) or opt_size < 104:
        raise ValueError(f"Invalid PE optional header: {path}")
    magic = struct.unpack_from("<H", data, opt_offset)[0]
    if magic == 0x20B:  # PE32+
        dd_offset = opt_offset + 112
        num_dirs = struct.unpack_from("<I", data, opt_offset + 108)[0]
    elif magic == 0x10B:  # PE32
        dd_offset = opt_offset + 96
        num_dirs = struct.unpack_from("<I", data, opt_offset + 92)[0]
    else:
        raise ValueError(f"Unsupported PE magic 0x{magic:x}: {path}")
    if num_dirs < 2 or dd_offset + 16 > opt_offset + opt_size:
        return []
    import_rva, _import_size = struct.unpack_from("<II", data, dd_offset + 8)
    if import_rva == 0:
        return []
    sec_offset = opt_offset + opt_size
    sections: list[tuple[int, int, int]] = []
    for idx in range(num_sections):
        entry = sec_offset + idx * 40
        if entry + 40 > len(data):
            break
        vsize, vaddr, raw_size, raw_ptr = struct.unpack_from("<IIII", data, entry + 8)
        sections.append((vaddr, max(vsize, raw_size), raw_ptr))

    def rva_to_off(rva: int) -> int | None:
        for vaddr, span, raw_ptr in sections:
            if vaddr <= rva < vaddr + span:
                off = raw_ptr + (rva - vaddr)
                return off if off < len(data) else None
        return None

    desc_off = rva_to_off(import_rva)
    if desc_off is None:
        return []
    names: list[str] = []
    while desc_off + 20 <= len(data):
        oft, _ts, _fwd, name_rva, ft = struct.unpack_from("<IIIII", data, desc_off)
        if oft == 0 and name_rva == 0 and ft == 0:
            break
        if name_rva:
            noff = rva_to_off(name_rva)
            if noff is not None:
                end = data.find(b"\x00", noff)
                if end != -1:
                    dll = data[noff:end].decode("ascii", errors="replace").strip()
                    if dll:
                        names.append(dll)
        desc_off += 20
    return names


def audit_sidecar_dlls(sidecar_dir: Path) -> dict:
    """Verify every PE binary in resources/sidecar resolves non-OS DLL imports locally."""
    if not sidecar_dir.is_dir():
        return {"ok": False, "error": f"Missing sidecar directory: {sidecar_dir}", "checked": 0, "missing": []}
    available: set[str] = set()
    binaries: list[Path] = []
    for p in sidecar_dir.rglob("*"):
        if not p.is_file():
            continue
        low = p.suffix.lower()
        if low == ".dll":
            available.add(p.name.lower())
        if low in {".exe", ".dll", ".pyd"}:
            binaries.append(p)
    missing: list[dict] = []
    for binary in sorted(binaries):
        try:
            imports = pe_imports(binary)
        except ValueError as exc:
            missing.append({"binary": binary.relative_to(sidecar_dir).as_posix(), "dll": "<parse_error>", "reason": str(exc)})
            continue
        local_dlls = {f.name.lower() for f in binary.parent.glob("*.dll")}
        for dll in imports:
            low = dll.lower()
            if is_os_dll(low):
                continue
            if low in local_dlls or low in available:
                continue
            # Also match sidecar Python base DLLs in numpy.libs etc. already in available
            missing.append({
                "binary": binary.relative_to(sidecar_dir).as_posix(),
                "dll": dll,
                "reason": "non-OS DLL not bundled in resources/sidecar/",
            })
    return {
        "ok": len(missing) == 0 and len(binaries) > 0,
        "checked": len(binaries),
        "missing": missing,
    }


def _safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_") or "pkg"


def _dist_marker_matches(req: str) -> bool:
    if ";" not in req:
        return True
    marker = req.split(";", 1)[1].strip()
    if re.search(r"\bextra\s*==", marker):
        return False
    # Evaluate simple common platform/version guards safely without eval.
    if "sys_platform" in marker:
        if "== 'win32'" in marker or '== "win32"' in marker:
            return True
        if "!= 'win32'" in marker or '!= "win32"' in marker:
            return False
        if "linux" in marker or "darwin" in marker:
            return False
    if "platform_system" in marker and "Windows" not in marker:
        return False
    if "python_version" in marker:
        m = re.search(r"([<>!=]+)\s*['\"](\d+)\.(\d+)['\"]", marker)
        if m:
            op, maj, minor = m.group(1), int(m.group(2)), int(m.group(3))
            cur = sys.version_info[:2]
            ver = (maj, minor)
            if op == "<" and not (cur < ver):
                return False
            if op == "<=" and not (cur <= ver):
                return False
            if op == ">" and not (cur > ver):
                return False
            if op == ">=" and not (cur >= ver):
                return False
            if op == "==" and not (cur == ver):
                return False
            if op == "!=" and not (cur != ver):
                return False
    return True


def python_runtime_closure(pyproject_path: Path = REPO_ROOT / "pyproject.toml") -> list[md.Distribution]:
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    seeds: list[str] = []
    for spec in data.get("project", {}).get("dependencies", []):
        m = re.match(r"^([A-Za-z0-9._-]+)", spec.strip())
        if m:
            seeds.append(m.group(1))
    seen: dict[str, md.Distribution] = {}
    stack = list(seeds)
    while stack:
        name = stack.pop()
        key = re.sub(r"[-_.]+", "-", name).lower()
        if key in seen:
            continue
        try:
            dist = md.distribution(name)
        except md.PackageNotFoundError as exc:
            raise RuntimeError(f"Missing runtime dependency metadata: {name}") from exc
        seen[key] = dist
        for req in dist.requires or []:
            if not _dist_marker_matches(req):
                continue
            m = re.match(r"^([A-Za-z0-9._-]+)", req.strip())
            if m:
                stack.append(m.group(1))
    return [seen[k] for k in sorted(seen)]


def _declared_py_license(dist: md.Distribution) -> str:
    expr = dist.metadata.get("License-Expression")
    if expr:
        return expr.strip()
    lic = (dist.metadata.get("License") or "").strip()
    if lic and len(lic) <= 80 and "\n" not in lic:
        return lic
    for clf in dist.metadata.get_all("Classifier") or []:
        if clf.startswith("License :: "):
            return clf.split(" :: ")[-1].strip()
    return lic.splitlines()[0].strip()[:80] if lic else ""


def collect_python_licenses(dest_dir: Path) -> list[dict]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    manifest: list[dict] = []
    for dist in python_runtime_closure():
        name = str(dist.metadata["Name"])
        version = str(dist.version)
        pkg_dir = dest_dir / _safe_name(f"{name}-{version}")
        collected: list[str] = []
        # 1. Inspect dist.files and dist-info directory for license/notice files.
        candidate_paths: list[Path] = []
        for f in dist.files or []:
            rel = str(f).replace("\\", "/")
            if LICENSE_FILE_RE.search(Path(rel).name) or "/licenses/" in rel.lower():
                located = Path(dist.locate_file(f))
                if located.is_file():
                    candidate_paths.append(located)
        dist_root = Path(dist._path)  # type: ignore[attr-defined]
        if dist_root.is_dir():
            for child in dist_root.rglob("*"):
                if child.is_file() and (
                    LICENSE_FILE_RE.search(child.name) or "licenses" in [p.lower() for p in child.relative_to(dist_root).parts]
                ):
                    candidate_paths.append(child)
        seen_real: set[Path] = set()
        for src in candidate_paths:
            real = src.resolve()
            if real in seen_real:
                continue
            seen_real.add(real)
            pkg_dir.mkdir(parents=True, exist_ok=True)
            out = pkg_dir / src.name
            if out.exists() and out.read_bytes() != src.read_bytes():
                out = pkg_dir / f"{len(collected)}_{src.name}"
            shutil.copy2(src, out)
            collected.append(out.relative_to(dest_dir.parent.parent).as_posix())
        # 2. If wheel embeds full license text inside METADATA License: field (>=120 chars).
        license_source = None
        if not collected:
            raw_lic = (dist.metadata.get("License") or "").strip()
            if len(raw_lic) >= 120:
                pkg_dir.mkdir(parents=True, exist_ok=True)
                out = pkg_dir / "LICENSE-from-METADATA.txt"
                out.write_text(raw_lic + "\n", encoding="utf-8")
                collected.append(out.relative_to(dest_dir.parent.parent).as_posix())
        # 3. Allow explicitly committed, upstream-verified license texts for wheels omitting LICENSE.
        if not collected:
            override = REPO_ROOT / "packaging" / "licenses" / f"{_safe_name(f'{name}-{version}')}-LICENSE.txt"
            if override.is_file():
                pkg_dir.mkdir(parents=True, exist_ok=True)
                out = pkg_dir / "LICENSE.txt"
                shutil.copy2(override, out)
                collected.append(out.relative_to(dest_dir.parent.parent).as_posix())
                license_source = f"packaging/licenses/{override.name}"
        row = {
            "package": name,
            "version": version,
            "declaredLicense": _declared_py_license(dist),
            "files": collected,
        }
        if license_source:
            row["licenseSource"] = license_source
        manifest.append(row)
    cpython_lic = Path(sys.base_prefix) / "LICENSE.txt"
    if cpython_lic.is_file():
        cp_out = dest_dir / "CPython-LICENSE.txt"
        shutil.copy2(cpython_lic, cp_out)
        manifest.append({
            "package": "CPython",
            "version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "declaredLicense": "PSF-2.0",
            "files": [cp_out.relative_to(dest_dir.parent.parent).as_posix()],
        })
    (dest_dir / "dependencies.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def collect_npm_licenses(dest_dir: Path, web_root: Path = REPO_ROOT / "web") -> list[dict]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    notices_dir = web_root / "dist" / "notices"
    manifest_src = notices_dir / "dependencies.json"
    if not manifest_src.is_file():
        raise FileNotFoundError(f"Missing npm notices manifest (run vite build first): {manifest_src}")
    raw_manifest = json.loads(manifest_src.read_text(encoding="utf-8"))
    out_manifest: list[dict] = []
    for entry in raw_manifest:
        copied: list[str] = []
        for rel in entry.get("files", []):
            sub = rel.removeprefix("notices/")
            src = notices_dir / sub
            if not src.is_file():
                continue
            target = dest_dir / sub
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
            copied.append(target.relative_to(dest_dir.parent.parent).as_posix())
        row = dict(entry)
        row["files"] = copied
        out_manifest.append(row)
    (dest_dir / "dependencies.json").write_text(json.dumps(out_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out_manifest


def _spdx_license_entry(declared: str) -> list[dict]:
    val = (declared or "").strip()
    if not val:
        return []
    if re.fullmatch(r"[A-Za-z0-9.+-]+", val) and val.upper() not in {"UNKNOWN", "OTHER", "CUSTOM"}:
        return [{"license": {"id": val}}]
    return [{"license": {"name": val[:120]}}]


def generate_sbom(
    out_path: Path,
    *,
    app_version: str,
    git_commit: str,
    electron_version: str,
    npm_manifest: list[dict],
    py_manifest: list[dict],
    zotero_version: str | None = None,
) -> dict:
    components: list[dict] = [
        {
            "type": "framework",
            "name": "electron",
            "version": electron_version,
            "purl": f"pkg:npm/electron@{electron_version}",
            "licenses": [{"license": {"id": "MIT"}}],
        }
    ]
    for item in npm_manifest:
        name = item["package"]
        ver = item.get("version", "")
        if "/node_modules/" in name:
            name = name.split("/node_modules/")[-1]
        comp: dict = {
            "type": "library",
            "name": name,
            "version": ver,
            "purl": f"pkg:npm/{name}@{ver}",
            "licenses": _spdx_license_entry(item.get("declaredLicense", "")),
        }
        components.append(comp)
    for item in py_manifest:
        name = item["package"]
        ver = item.get("version", "")
        if name == "CPython":
            comp = {
                "type": "platform",
                "name": "cpython",
                "version": ver,
                "licenses": [{"license": {"id": "PSF-2.0"}}],
            }
        else:
            norm = re.sub(r"[-_.]+", "-", name).lower()
            comp = {
                "type": "library",
                "name": name,
                "version": ver,
                "purl": f"pkg:pypi/{norm}@{ver}",
                "licenses": _spdx_license_entry(item.get("declaredLicense", "")),
            }
        components.append(comp)
    if zotero_version:
        components.append({
            "type": "application",
            "name": "shiliao-zotero-bridge",
            "version": zotero_version,
            "licenses": [{"license": {"id": "AGPL-3.0-only"}}],
        })
    bom = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{uuid.uuid4()}",
        "version": 1,
        "metadata": {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "tools": [{"vendor": "ShiliaoKB", "name": "verify_distribution.py", "version": "1"}],
            "component": {
                "type": "application",
                "name": "shiliao-kb",
                "version": app_version,
                "licenses": [{"license": {"id": "AGPL-3.0-only"}}],
                "properties": [
                    {"name": "shiliao:git_commit", "value": git_commit},
                    {"name": "shiliao:python_version", "value": sys.version.split()[0]},
                    {"name": "shiliao:openssl_version", "value": ssl.OPENSSL_VERSION},
                ],
            },
        },
        "components": components,
    }
    out_path.write_text(json.dumps(bom, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return bom


def write_portable_readme(artifact_dir: Path, app_version: str) -> None:
    """Ship the user-facing part of the repository README and only its two images."""
    source = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    guide, marker, _ = source.partition("\n<!-- repository-only -->\n")
    if not marker:
        raise ValueError("Missing repository-only boundary in README.md")
    title = "# 水渠（Redstart）"
    if title not in guide:
        raise ValueError("Missing portable README title")
    guide = guide.replace(title, f"{title} {app_version}", 1)
    for name in README_IMAGES:
        if name not in guide:
            raise ValueError(f"Missing image reference in README.md: {name}")
        target = artifact_dir / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / name, target)
    (artifact_dir / "README.md").write_text(guide.rstrip() + "\n", encoding="utf-8")


def _codex_installer() -> bytes:
    # cmd.exe reads the first ASCII lines before switching to UTF-8. No BOM.
    template = REPO_ROOT / "packaging/install_codex_plugin.cmd"
    return template.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8")


def write_codex_plugin(artifact_dir: Path) -> None:
    """Stage only source templates. Never copy a generated local marketplace."""
    artifact_dir = artifact_dir.resolve(strict=True)
    directory = artifact_dir / CODEX_ROOT
    installer = artifact_dir / CODEX_INSTALLER
    if any(os.path.lexists(p) for p in (installer, directory, artifact_dir / "build-info.json",
                                      artifact_dir / "SHA256SUMS.txt")) or directory.parent.resolve() != directory.parent:
        raise ValueError("Expected a fresh portable staging directory without Codex files")
    sources = [REPO_ROOT / name for name in CODEX_FILES]
    for source in sources:
        if source.resolve() != source or not source.is_file() or not source.stat().st_size:
            raise ValueError(f"Missing or invalid Codex template: {source.name}")
    directory.mkdir(parents=True)
    for source in sources:
        target = directory / source.relative_to(REPO_ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    with installer.open("xb") as stream:
        stream.write(_codex_installer())


def _linked(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def verify_codex_plugin(artifact_dir: Path) -> list[str]:
    """Legacy packages have neither a profile nor an installer or templates."""
    directory = artifact_dir / CODEX_ROOT
    installer = artifact_dir / CODEX_INSTALLER
    manifest = artifact_dir / "build-info.json"
    try:
        info = json.loads(manifest.read_text(encoding="utf-8-sig")) if manifest.is_file() else {}
        if not isinstance(info, dict):
            return ["Invalid build-info.json"]
        if "codex_plugin_profile" not in info:
            version = re.match(r"^(\d+)\.(\d+)\.(\d+)", str(info.get("software_version", "")))
            if ((version and tuple(map(int, version.groups())) >= (0, 6, 1))
                    or os.path.lexists(installer) or os.path.lexists(directory) or "codex_plugin_version" in info):
                return ["Undeclared Codex plugin in portable build"]
            return []
        if info["codex_plugin_profile"] != "local-v1":
            return ["Unsupported codex_plugin_profile in build-info.json"]
        if (not installer.is_file() or _linked(installer) or installer.stat().st_nlink != 1
                or installer.read_bytes() != _codex_installer()):
            return ["Missing or modified Codex installer"]
        if any(p.suffix.lower() in {".cmd", ".bat"} and p.name != CODEX_INSTALLER for p in artifact_dir.iterdir()):
            return ["Unexpected batch file next to Codex installer"]
        if not directory.is_dir() or _linked(directory.parent) or _linked(directory):
            return ["Missing or linked Codex resource directory"]
        expected = {Path(name) for name in CODEX_FILES}
        folders = {parent for path in expected for parent in path.parents}
        found = set()
        for path in directory.rglob("*"):
            relative = path.relative_to(directory)
            if _linked(path):
                return ["Linked Codex resource"]
            if path.is_dir() and relative in folders:
                continue
            if relative not in expected or not path.is_file() or path.stat().st_nlink != 1:
                return ["Unexpected Codex resource"]
            found.add(relative)
            source = REPO_ROOT / relative
            if path.suffix == ".png":
                same = path.read_bytes() == source.read_bytes()
            else:
                same = path.read_text(encoding="utf-8") == source.read_text(encoding="utf-8")
            if not same or not path.stat().st_size:
                return [f"Codex resource differs from source: {relative.as_posix()}"]
        if expected != found:
            return [f"Missing Codex resource: {path.as_posix()}" for path in sorted(expected - found)]
        plugin = json.loads((directory / "integrations/codex/plugin.json").read_text(encoding="utf-8"))
        if (plugin.get("name") != "redstart" or not plugin.get("version")
                or plugin["version"] != info.get("codex_plugin_version")):
            return ["Codex plugin identity differs from build-info.json"]
        mcp = json.loads((directory / "integrations/codex/mcp.json").read_text(encoding="utf-8"))
        servers = mcp.get("mcpServers", {})
        server = servers.get("redstart", {})
        if (set(servers) != {"redstart"} or server.get("command") != "python"
                or server.get("args") != ["-E", "-X", "utf8", "-m", "src.codex_plugin", "serve"]
                or set(server) - {"command", "args", "startup_timeout_sec", "tool_timeout_sec"}):
            return ["Expected an unconfigured Codex MCP template"]
    except (OSError, ValueError, AttributeError):
        return ["Missing or unreadable Codex templates, installer or build-info.json"]
    return []


def write_trial_readme(artifact_dir: Path, *, app_version: str, git_commit: str, zotero_xpi: str | None) -> None:
    py_ver = ".".join(map(str, sys.version_info[:3]))
    patch_note = (
        f"当前随包 Python 为 {py_ver}（OpenSSL `{ssl.OPENSSL_VERSION}`），"
        + ("已满足 >= 3.11.11。" if sys.version_info[:3] >= MIN_PYTHON_PATCH else "低于 3.11.11 维护目标，正式 Beta 前须升级构建环境。")
    )
    zotero_line = (
        f"- 在 Zotero「工具 → 插件」中拖入 `{zotero_xpi}`，安装水渠桥接（Redstart Bridge）。\n" if zotero_xpi else ""
    )
    text = f"""# 水渠（Redstart） {app_version} Windows x64 小范围试用包

本包为 Windows 便携试用目录（来源提交 `{git_commit[:12]}`，资料库结构 `{CURRENT_SCHEMA}`，模型配置格式 `3`）。若从 GitHub 下载，请按预发布页的步骤验证 ZIP 签名。程序本身没有 Windows 代码签名。

启动、资料整理和备份操作见[水渠使用说明](README.md)。

## 启动前准备

1. 在 PowerShell 中计算下载包的校验值，与该包旁的同名 `.sha256` 对照。下面以 ZIP 为例，若下载的是 `.tar.xz`，请把 `*.zip` 换成 `*.tar.xz`。
   ```powershell
   Get-FileHash .\\Redstart-*.zip -Algorithm SHA256
   ```
2. 完整解压到独立目录。选择 `.tar.xz` 时，如果第一步只解出了 `.tar` 文件，请继续解压到能看到 `Redstart.exe`。包内 `SHA256SUMS.txt` 用于核对解压后的各个文件。版本与结构号见 `build-info.json`。
3. 从系统托盘彻底退出先前运行的程序，再从完整解压目录启动 `Redstart.exe`。请保留整个目录。旧版程序名为 `ShiliaoKB.exe`，更名不改变资料库位置和个人设置。
{zotero_line}
## 安装或更新水渠 Codex 插件

1. 请先安装并启动支持插件的 Codex 桌面应用，或将支持 `codex plugin` 的 `codex.exe` 所在目录加入 PATH。完整解压后双击 `{CODEX_INSTALLER}`，查看窗口里的安装结果。无需另装 Python 或下载水渠源码。
2. 安装不会新增资料库授权。要让 Codex 只读访问已有库，可在本目录打开 PowerShell，把示例路径换成实际库目录后执行。再次配置会整体替换授权清单。

   ```powershell
   .\\resources\\sidecar\\shiliao-sidecar.exe --codex-plugin configure --library "study=D:\\your-library"
   .\\resources\\sidecar\\shiliao-sidecar.exe --codex-plugin status
   ```

3. 重启 Codex，在新会话中输入「用水渠列出已授权的资料库」。返回的正文会进入 Codex 会话，请按资料使用范围授权。安装后请保留整个便携目录，移动或更换目录后重新安装。

## 无 Python 环境使用 CLI 与 MCP

本包内置控制台后端 `resources\\sidecar\\shiliao-sidecar.exe`，无需预装 Python：

```powershell
# CLI。用 --help 查看各命令支持的选项
.\\resources\\sidecar\\shiliao-sidecar.exe --cli doctor D:\\path\\to\\library --json

# MCP stdio 服务（默认离线，10 个只读工具）
.\\resources\\sidecar\\shiliao-sidecar.exe --mcp --library study=D:\\path\\to\\library
```

仅当显式附加 `--allow-remote` 时才允许向量查询外发文本。

## 数据安全与版本升级

- 首次打开结构 {CURRENT_SCHEMA - 1} 及以下的旧库时，请核对库路径，在“库管理”确认备份并升级。Alpha33 至 Alpha39 已使用结构 19，Alpha32 及更早版本无法直接打开结构 19 的库。
- 更换程序前，请用旧版创建并保留完整快照。即使资料库结构相同，旧版也不能恢复由更高版本创建的快照。需要回退时，请用旧版在新目录恢复旧版快照。
- 从 0.6.1、0.7.0a1 或 0.7.0a2 换到本包，可直接打开结构 19 的资料库。换版后另建并验证完整快照，回退仍需保留旧版创建的快照。
- 使用过早期同盘目录批量导入的库，先停止改写外部原件，运行随包 CLI 的 `doctor <库> --json` 深检。缺失或损坏的原件需从可靠备份找回。确认完整快照可用后，可用 `storage-detach <库> --json` 预览，核对后加 `--confirm TOKEN` 分离硬链接。
- 打开“库管理 → 体检与备份”，点击“检查索引”。保留可用的完整快照后，只有性能索引缺失时选“补建大库索引”，有旧分词时直接选“重建全文索引”。完成后可用“校验全文索引”复查。普通开库不会自动修改索引。
- 深度体检在临时副本上核对数据库和全文索引，逐件验证原件摘要，并校验最近的完整快照。当前阶段和耗时显示在库管理中。大库需要预留至少一份数据库副本的暂存空间。
- “编目与导出”可对比两份目录表，补录缺失字段，浏览档案层级与多来源对应。确认写入前请核对预览中的新建、补空、冲突和未配对数量。
- 数据库、原件副本和库配置保存在你选择的资料库目录。请将资料库放在程序目录以外。模型服务与凭据另存于用户运行目录，默认在 `%LOCALAPPDATA%\\ShiliaoKB`。
- 许可文本见根目录 `LICENSE`（AGPLv3）、`THIRD_PARTY_NOTICES.md` 及 `licenses/` 目录；依赖清单见 `sbom.cdx.json`。

## 已知限制

- 便携包尚未代码签名，Windows SmartScreen 可能弹出提示。
- {patch_note}
- 仍待在干净 Windows 10/11 虚拟机（无 VC++ Redist、无 Python、中文用户名与只读目录）完成实机验收。
"""
    (artifact_dir / "README-TRIAL.md").write_text(text, encoding="utf-8")


def scan_for_leaks(artifact_dir: Path, extra_forbidden_terms: list[str] | None = None) -> dict:
    findings: list[dict] = []
    extra = [t for t in (extra_forbidden_terms or []) if t]
    for p in sorted(artifact_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(artifact_dir).as_posix()
        if FORBIDDEN_FILENAMES.match(p.name):
            findings.append({"path": rel, "kind": "forbidden_file", "detail": p.name})
            continue
        if p.suffix.lower() in FORBIDDEN_SUFFIXES and rel not in ALLOWED_CERT_FILES:
            findings.append({"path": rel, "kind": "forbidden_suffix", "detail": p.suffix})
            continue
        # Flag unexpected Python bytecode caches inside bundled worker/sidecar.
        if "__pycache__" in p.parts:
            findings.append({"path": rel, "kind": "pycache_artifact", "detail": p.name})
            continue
        # Scan text artifacts (model-worker, metadata, docs, licenses).
        scan_text = (
            rel.startswith(("resources/model-worker/", "resources/redstart-plugin/"))
            or rel == CODEX_INSTALLER
            or rel in {"build-info.json", "sbom.cdx.json", "README.md", "README-TRIAL.md", "THIRD_PARTY_NOTICES.md", "CHANGELOG.md"}
        ) and p.suffix.lower() in SCANNABLE_TEXT_SUFFIXES
        if scan_text and p.stat().st_size <= 2_000_000:
            body = p.read_text(encoding="utf-8", errors="ignore")
            if p.suffix.lower() == ".json":
                body += "\n" + body.replace("\\\\", "\\")
            for kind, pattern in SECRET_TEXT_PATTERNS:
                m = pattern.search(body)
                if m:
                    findings.append({"path": rel, "kind": kind, "detail": "<redacted>"})
            for term in extra:
                if term in body:
                    findings.append({"path": rel, "kind": "forbidden_term", "detail": "<redacted>"})
    return {"ok": len(findings) == 0, "findings": findings}


def write_checksums(artifact_dir: Path) -> Path:
    lines: list[str] = []
    for p in sorted(artifact_dir.rglob("*"), key=lambda x: x.relative_to(artifact_dir).as_posix().lower()):
        if not p.is_file() or p.name == "SHA256SUMS.txt":
            continue
        h = hashlib.sha256()
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        lines.append(f"{h.hexdigest()}  {p.relative_to(artifact_dir).as_posix()}")
    out = artifact_dir / "SHA256SUMS.txt"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def verify_portable_zip(artifact_dir: Path, inventory: dict[str, str]) -> int:
    """Read all members for CRC, plus match UTF-8 names and hashes to the staged build."""
    expected = {f"{artifact_dir.name}/{name}": digest for name, digest in inventory.items()}
    with zipfile.ZipFile(str(artifact_dir) + ".zip") as archive:
        for item in archive.infolist():
            # Windows PowerShell's Compress-Archive can use backslash separators.
            name = item.filename.replace("\\", "/")
            if name.endswith("/") and not item.file_size:
                archive.read(item)
                continue
            if name not in expected:
                raise ValueError(f"Unexpected ZIP member: {name}")
            with archive.open(item) as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if digest != expected.pop(name):
                raise ValueError(f"ZIP checksum mismatch: {name}")
    if expected:
        raise ValueError(f"Missing ZIP member: {next(iter(expected))}")
    return len(inventory)


def verify_jieba_data(artifact_dir: Path) -> list[str]:
    """Legacy archives include optional Paddle, keyword and part-of-speech data."""
    root = artifact_dir / JIEBA_DATA
    errors = [
        f"Missing or empty jieba search data: {name}" for name in JIEBA_SEARCH_FILES
        if not (root / name).is_file() or not (root / name).stat().st_size
    ]
    manifest = artifact_dir / "build-info.json"
    if manifest.is_file():
        try:
            profile = json.loads(manifest.read_text(encoding="utf-8-sig")).get("jieba_data_profile")
        except (ValueError, OSError, AttributeError):
            return errors + ["Unable to read jieba_data_profile in build-info.json"]
        if profile == "search-v1":
            errors.extend(f"Unexpected optional jieba data: {name}" for name in JIEBA_OPTIONAL_DIRS
                          if (root / name).exists())
        elif profile is not None:
            errors.append("Unsupported jieba_data_profile in build-info.json")
    return errors


def trim_jieba_data(artifact_dir: Path) -> int:
    """Only prune known package data in a fresh copy, never the installed dependency."""
    artifact_dir = artifact_dir.resolve(strict=True)
    root = artifact_dir / JIEBA_DATA
    if (artifact_dir / "build-info.json").exists() or (artifact_dir / "SHA256SUMS.txt").exists():
        raise ValueError("Refusing to prepare an already packaged artifact")
    if not (root.parent / "shiliao-sidecar.exe").is_file() or root.resolve() != root:
        raise ValueError("Expected staged sidecar with its own jieba data")
    errors = verify_jieba_data(artifact_dir)
    if errors:
        raise ValueError("; ".join(errors))

    # Fail before deleting anything if the layout changes or a link leaves staging.
    known = {p.as_posix() for p in md.distribution("jieba").files or ()
             if p.suffix not in {".py", ".pyc"}}
    entries = []
    for name in JIEBA_OPTIONAL_DIRS:
        folder = root / name
        if not folder.exists():
            continue
        if folder.resolve() != folder or not folder.is_dir():
            raise ValueError(f"Unexpected staged jieba directory: {name}")
        for path in folder.rglob("*"):
            rel = path.relative_to(root.parent).as_posix()
            if path.resolve() != path or (not path.is_dir() and rel not in known):
                raise ValueError(f"Unexpected staged jieba entry: {rel}")
            entries.append(path)
        entries.append(folder)
    removed = 0
    for path in sorted(entries, key=lambda p: len(p.parts), reverse=True):
        if path.is_dir():
            path.rmdir()
        else:
            removed += path.stat().st_size
            path.unlink()
    return removed


def prepare_artifact(artifact_dir: Path, *, app_version: str, git_commit: str, electron_version: str, zotero_xpi: str | None) -> dict:
    jieba_removed = trim_jieba_data(artifact_dir)
    # Remove debug logs left by local Electron test runs.
    dbg = artifact_dir / "debug.log"
    if dbg.exists():
        dbg.unlink()
    # Trim Electron locales to keep Chinese & English packs only (~48 MiB saved).
    locales = artifact_dir / "locales"
    if locales.is_dir():
        for pak in locales.iterdir():
            if pak.is_file() and pak.name not in KEEP_LOCALES:
                pak.unlink()
    # Preserve Electron's MIT LICENSE separately instead of shadowing project AGPLv3.
    lic_dir = artifact_dir / "licenses"
    lic_dir.mkdir(parents=True, exist_ok=True)
    root_license = artifact_dir / "LICENSE"
    if root_license.is_file():
        content = root_license.read_text(encoding="utf-8", errors="ignore")
        if "MIT License" in content or len(content) < 5000:
            shutil.move(str(root_license), str(lic_dir / "ELECTRON-LICENSE.txt"))
    shutil.copy2(REPO_ROOT / "LICENSE", root_license)
    shutil.copy2(REPO_ROOT / "THIRD_PARTY_NOTICES.md", artifact_dir / "THIRD_PARTY_NOTICES.md")
    shutil.copy2(REPO_ROOT / "CHANGELOG.md", artifact_dir / "CHANGELOG.md")
    fonts_dir = lic_dir / "fonts"
    fonts_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / "gui" / "assets" / "fonts" / "OFL.txt", fonts_dir / "OFL.txt")
    shutil.copy2(REPO_ROOT / "web" / "src" / "components" / "ui" / "LICENSE", lic_dir / "shadcn-vue-LICENSE.txt")
    npm_manifest = collect_npm_licenses(lic_dir / "npm")
    py_manifest = collect_python_licenses(lic_dir / "python")
    zotero_version = None
    if zotero_xpi:
        m = re.search(r"-(\d+\.\d+\.\d+)\.xpi$", zotero_xpi)
        if m:
            zotero_version = m.group(1)
    bom = generate_sbom(
        artifact_dir / "sbom.cdx.json",
        app_version=app_version,
        git_commit=git_commit,
        electron_version=electron_version,
        npm_manifest=npm_manifest,
        py_manifest=py_manifest,
        zotero_version=zotero_version,
    )
    write_portable_readme(artifact_dir, app_version)
    write_codex_plugin(artifact_dir)
    write_trial_readme(artifact_dir, app_version=app_version, git_commit=git_commit, zotero_xpi=zotero_xpi)
    return {
        "jieba_removed_bytes": jieba_removed,
        "npm_packages": len(npm_manifest),
        "python_packages": len(py_manifest),
        "sbom_components": len(bom["components"]),
    }


def verify_migrations(artifact_dir: Path, migrations: list[Path]) -> list[str]:
    """Check the exact migration chain, respecting a historical build's declared schema."""
    info = artifact_dir / "build-info.json"
    try:
        schema = json.loads(info.read_text(encoding="utf-8-sig"))["database_schema"] if info.is_file() else CURRENT_SCHEMA
    except (ValueError, OSError, TypeError, KeyError):
        return ["Unable to read database_schema in build-info.json"]
    if type(schema) is not int or not 17 <= schema <= CURRENT_SCHEMA:
        return [f"Unsupported database_schema in build-info.json (expected 17–{CURRENT_SCHEMA})"]
    expected = [p for p in SOURCE_MIGRATIONS if int(p.name[:3]) <= schema]
    if len(expected) != schema or [p.name for p in migrations] != [p.name for p in expected]:
        return [f"Expected migrations 001–{schema:03d} in sidecar for schema {schema}, got {len(migrations)} files"]
    errors = []
    for source, bundled in zip(expected, migrations):
        # Match the migration runner's universal-newline handling on Windows.
        try:
            if source.read_text(encoding="utf-8") != bundled.read_text(encoding="utf-8"):
                errors.append(f"Migration differs from source: {source.name}")
        except (OSError, UnicodeError):
            errors.append(f"Unreadable migration: {source.name}")
    return errors


def verify_desktop_executable(artifact_dir: Path) -> list[str]:
    """Only new portable builds declare the desktop filename in their manifest."""
    manifest = artifact_dir / "build-info.json"
    executable = artifact_dir / "Redstart.exe"
    if not manifest.is_file():
        return ["Missing build-info.json for Redstart.exe"] if executable.is_file() else []
    try:
        info = json.loads(manifest.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError):
        return ["Unable to read build-info.json"]
    if not isinstance(info, dict):
        return ["Invalid build-info.json"]
    if "exe_name" not in info and not executable.is_file():
        return []
    if info.get("exe_name") != executable.name:
        return ["Unexpected exe_name in build-info.json"]
    try:
        with executable.open("rb") as binary:
            digest = hashlib.file_digest(binary, "sha256").hexdigest()
    except OSError:
        return ["Missing or unreadable Redstart.exe"]
    if info.get("exe_sha256") != digest:
        return ["Redstart.exe differs from build-info.json"]
    return []


def verify_portable_readme(artifact_dir: Path) -> list[str]:
    # Earlier packages, including the original 0.6.0, shipped README-TRIAL.md alone.
    manifest = artifact_dir / "build-info.json"
    if not manifest.is_file():
        return []
    try:
        info = json.loads(manifest.read_text(encoding="utf-8-sig"))
        if not isinstance(info, dict):
            return ["Invalid build-info.json"]
        if "readme_profile" not in info:
            return []
        if info["readme_profile"] != "illustrated-v1":
            return ["Unsupported readme_profile in build-info.json"]
        guide = (artifact_dir / "README.md").read_text(encoding="utf-8")
    except (OSError, ValueError, TypeError):
        return ["Missing or unreadable README.md or build-info.json"]
    errors = []
    version = info.get("software_version")
    if not version or f"# 水渠（Redstart） {version}" not in guide.splitlines() or "<!-- repository-only -->" in guide:
        errors.append("Invalid portable README.md")
    for name in README_IMAGES:
        image = artifact_dir / name
        if name not in guide or not image.is_file() or not image.stat().st_size:
            errors.append(f"Missing or unreferenced README image: {name}")
    return errors


def verify_artifact(artifact_dir: Path, *, extra_forbidden_terms: list[str] | None = None, require_python_patch: bool = False) -> dict:
    errors: list[str] = []
    # 1. PE DLL import audit.
    dll_audit = audit_sidecar_dlls(artifact_dir / "resources" / "sidecar")
    if not dll_audit["ok"]:
        errors.append(f"DLL audit failed: {len(dll_audit['missing'])} missing imports")
    # 2. Required license & notice files.
    agpl_path = artifact_dir / "LICENSE"
    if not agpl_path.is_file() or "GNU AFFERO GENERAL PUBLIC LICENSE" not in agpl_path.read_text(encoding="utf-8", errors="ignore"):
        errors.append("Root LICENSE missing or is not AGPLv3")
    for req in (
        "THIRD_PARTY_NOTICES.md",
        "CHANGELOG.md",
        "README-TRIAL.md",
        "licenses/ELECTRON-LICENSE.txt",
        "licenses/fonts/OFL.txt",
        "licenses/shadcn-vue-LICENSE.txt",
        "licenses/npm/dependencies.json",
        "licenses/python/dependencies.json",
        "sbom.cdx.json",
    ):
        if not (artifact_dir / req).is_file():
            errors.append(f"Missing required release file: {req}")
    # 3. Fail-on-missing-license gate for npm & Python runtime packages.
    npm_missing: list[str] = []
    npm_meta = artifact_dir / "licenses" / "npm" / "dependencies.json"
    if npm_meta.is_file():
        for row in json.loads(npm_meta.read_text(encoding="utf-8")):
            if not row.get("files"):
                npm_missing.append(f"{row.get('package')}@{row.get('version')}")
    if npm_missing:
        errors.append(f"Missing npm license texts: {', '.join(npm_missing[:10])}")
    py_missing: list[str] = []
    py_meta = artifact_dir / "licenses" / "python" / "dependencies.json"
    if py_meta.is_file():
        for row in json.loads(py_meta.read_text(encoding="utf-8")):
            if not row.get("files"):
                py_missing.append(f"{row.get('package')}=={row.get('version')}")
    if py_missing:
        errors.append(f"Missing Python license texts: {', '.join(py_missing[:10])}")
    # 4. SBOM check.
    sbom_components = 0
    sbom_path = artifact_dir / "sbom.cdx.json"
    if sbom_path.is_file():
        bom = json.loads(sbom_path.read_text(encoding="utf-8"))
        if bom.get("bomFormat") != "CycloneDX" or bom.get("specVersion") != "1.5" or not bom.get("components"):
            errors.append("Invalid CycloneDX 1.5 SBOM")
        sbom_components = len(bom.get("components") or [])
    # 5. Desktop binary, migrations & sidecar CLI binary presence.
    errors.extend(verify_desktop_executable(artifact_dir))
    errors.extend(verify_portable_readme(artifact_dir))
    errors.extend(verify_codex_plugin(artifact_dir))
    errors.extend(verify_jieba_data(artifact_dir))
    migrations = sorted((artifact_dir / "resources" / "sidecar" / "migrations").glob("*.sql"))
    errors.extend(verify_migrations(artifact_dir, migrations))
    if not (artifact_dir / "resources" / "sidecar" / "shiliao-sidecar.exe").is_file():
        errors.append("Missing resources/sidecar/shiliao-sidecar.exe")
    # 6. Sanitization / leak scan.
    leaks = scan_for_leaks(artifact_dir, extra_forbidden_terms=extra_forbidden_terms)
    if not leaks["ok"]:
        errors.append(f"Leak scan failed: {len(leaks['findings'])} findings")
    # 7. Python patch level gate.
    py_patch_ok = sys.version_info[:3] >= MIN_PYTHON_PATCH
    if require_python_patch and not py_patch_ok:
        errors.append(f"Python {'.'.join(map(str, sys.version_info[:3]))} < required 3.11.11")
    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "dll_audit": dll_audit,
        "npm_missing_licenses": npm_missing,
        "python_missing_licenses": py_missing,
        "sbom_components": sbom_components,
        "migrations_count": len(migrations),
        "leak_scan": leaks,
        "python_version": ".".join(map(str, sys.version_info[:3])),
        "openssl_version": ssl.OPENSSL_VERSION,
        "python_patch_gate_passed": py_patch_ok,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Prepare and verify the Redstart Windows portable distribution.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_prep = sub.add_parser("prepare")
    p_prep.add_argument("artifact_dir", type=Path)
    p_prep.add_argument("--app-version", required=True)
    p_prep.add_argument("--git-commit", required=True)
    p_prep.add_argument("--electron-version", required=True)
    p_prep.add_argument("--zotero-xpi", default=None)

    p_ver = sub.add_parser("verify")
    p_ver.add_argument("artifact_dir", type=Path)
    p_ver.add_argument("--require-python-patch", action="store_true")
    p_ver.add_argument("--write-checksums", action="store_true")
    p_ver.add_argument("--forbidden-term", action="append", default=[])

    p_zip = sub.add_parser("verify-zip")
    p_zip.add_argument("artifact_dir", type=Path)

    args = parser.parse_args(argv)
    if args.cmd == "verify-zip":
        from pack_portable_xz import _inventory
        root = args.artifact_dir.resolve(strict=True)
        print(verify_portable_zip(root, _inventory(root)))
        return 0
    if args.cmd == "prepare":
        res = prepare_artifact(
            args.artifact_dir.resolve(),
            app_version=args.app_version,
            git_commit=args.git_commit,
            electron_version=args.electron_version,
            zotero_xpi=args.zotero_xpi or None,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    env_terms = [t.strip() for t in os.environ.get("SK_FORBIDDEN_TERMS", "").split(",") if t.strip()]
    res = verify_artifact(
        args.artifact_dir.resolve(),
        extra_forbidden_terms=[*env_terms, *args.forbidden_term],
        require_python_patch=args.require_python_patch,
    )
    if args.write_checksums and res["ok"]:
        write_checksums(args.artifact_dir.resolve())
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
