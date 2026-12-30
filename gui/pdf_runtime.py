"""加载随 Nuitka 包发布的官方 SWIG 包装源码；不接受 renderer 提供的路径。"""
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
import threading
from types import ModuleType

_HOOK_LOCK = threading.Lock()
_HOOK_INSTALLED = False


class _PackagedSourceLoader(SourceFileLoader):
    """Read the shipped wrapper directly without using a sibling bytecode cache."""

    def get_code(self, fullname):
        source = self.get_filename(fullname)
        return self.source_to_code(self.get_data(source), source)


def prepare_packaged_pdf(root: Path) -> None:
    if 'pymupdf' in sys.modules:
        return
    folder = root / 'pymupdf'
    wrapper = folder / 'mupdf.py'
    if not wrapper.is_file():
        raise RuntimeError('独立后端缺少官方 PyMuPDF 包装资源，请重新构建。')
    # Nuitka 的 standalone importer 不自动加载被排除的 .py。显式加载唯一
    # 已打包资源；临时包壳只为 SWIG 的相对原生扩展导入提供 __path__。
    package = ModuleType('pymupdf')
    package.__path__ = [str(folder)]
    package.__package__ = 'pymupdf'
    sys.modules['pymupdf'] = package
    name = 'pymupdf.mupdf'
    spec = spec_from_file_location(name, wrapper, loader=_PackagedSourceLoader(name, str(wrapper)))
    if not spec or not spec.loader:
        raise RuntimeError('PyMuPDF 包装资源没有可用 loader。')
    module = module_from_spec(spec)
    sys.modules['pymupdf.mupdf'] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop('pymupdf.mupdf', None)
        raise
    finally:
        sys.modules.pop('pymupdf', None)
    # 后续正常 import pymupdf 执行已编译的 __init__，复用此 wrapper/native 扩展。


class _LazyPackagedPdfFinder:
    """Delay loading PyMuPDF native DLLs until the first `import pymupdf`."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._busy = threading.local()

    def find_spec(self, fullname: str, path=None, target=None):
        if fullname != 'pymupdf' and not fullname.startswith('pymupdf.'):
            return None
        if getattr(self._busy, 'active', False):
            return None
        self._busy.active = True
        try:
            if 'pymupdf.mupdf' not in sys.modules:
                prepare_packaged_pdf(self._root)
        finally:
            self._busy.active = False
            try:
                sys.meta_path.remove(self)
            except ValueError:
                pass
        return None


def install_packaged_pdf_hook(root: Path) -> None:
    """Register a one-shot meta_path hook so startup never loads MuPDF DLLs eagerly."""
    global _HOOK_INSTALLED
    with _HOOK_LOCK:
        if _HOOK_INSTALLED or 'pymupdf.mupdf' in sys.modules:
            return
        sys.meta_path.insert(0, _LazyPackagedPdfFinder(root))
        _HOOK_INSTALLED = True
