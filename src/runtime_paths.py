"""安装包与源码模式共用的用户可写运行目录。"""
from __future__ import annotations

import os
import hashlib
import re
import stat
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path


def runtime_dir() -> Path:
    explicit = os.environ.get("SK_RUNTIME_DIR", "").strip()
    if explicit:
        root = Path(explicit)
    elif os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        root = Path(os.environ["LOCALAPPDATA"]) / "ShiliaoKB"
    else:
        root = Path.home() / ".shiliao"
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        # 受限沙箱/漫游配置不可写时仍必须有可用运行目录；不回退包目录。
        root = Path(tempfile.gettempdir()) / "ShiliaoKB-runtime"
        root.mkdir(parents=True, exist_ok=True)
    return root


def short_path(path: Path) -> Path:
    """Windows 上尽量转 8.3 短路径，规避部分 C 扩展的 Unicode 路径限制。"""
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt" or str(path).isascii():
        return path
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(32768)
        n = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf))
        if n and n < len(buf):
            return Path(buf.value)
    except Exception:
        pass
    return path


@lru_cache(maxsize=8)
def _private_ascii_runtime(profile: str) -> Path:
    """8.3 别名仍有中文时，用用户私有 ACL 的 ASCII 缓存（不存密钥/库）。"""
    system=Path(os.environ.get('SystemRoot',r'C:\Windows'))/'System32'
    who=subprocess.run([str(system/'whoami.exe'),'/user','/fo','csv','/nh'],capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW,check=True)
    match=re.search(rb'S-1-\d+(?:-\d+)+',who.stdout)
    if not match:raise RuntimeError('无法确认当前用户 SID，请设置纯英文可写路径 SK_RUNTIME_DIR。')
    sid=match.group().decode('ascii')
    suffix=hashlib.sha256((profile+sid).encode('utf-8')).hexdigest()[:20]
    for parent in (Path(os.environ.get('PUBLIC',r'C:\Users\Public')),Path(os.environ.get('PROGRAMDATA',r'C:\ProgramData'))):
        root=parent/'ShiliaoKB-runtime';target=root/suffix
        if not str(target).isascii():continue
        try:
            for folder in (parent,root,target):
                if folder.exists() and (folder.is_symlink() or getattr(folder.lstat(),'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0)):raise OSError('缓存路径含重解析点')
            target.mkdir(parents=True,exist_ok=True)
            # 先限制 ACL，再写任何缓存；不依赖 Public 的默认共享权限。
            subprocess.run([str(system/'icacls.exe'),str(target),'/inheritance:r','/grant:r',f'*{sid}:(OI)(CI)F','*S-1-5-18:(OI)(CI)F'],capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW,check=True)
            return target
        except (OSError,subprocess.CalledProcessError):continue
    raise RuntimeError('找不到安全的英文缓存目录，请设置纯英文可写路径 SK_RUNTIME_DIR。')


def _native_runtime_path(relative: str) -> Path:
    root=runtime_dir();candidate=short_path(root/relative)
    # GetShortPathNameW 可能返回含非 ASCII 字符的短名（如中文用户名缩略），不能把“短”误当作“ASCII”。
    if os.name=='nt' and not str(candidate).isascii():
        candidate=_private_ascii_runtime(str(root))/relative
        candidate.mkdir(parents=True,exist_ok=True)
    return candidate


def cache_dir(name: str) -> Path:
    if not name or Path(name).name!=name or name in {'.','..'}:raise ValueError('缓存名称不是安全目录名')
    return _native_runtime_path(f'cache/{name}')


def temp_dir() -> Path:
    return _native_runtime_path('tmp')

