from pathlib import Path
import subprocess
import sys

def test_explicit_official_pdf_wrapper_loader_in_fresh_process():
    # 使用已锁定 wheel 的官方未修改源码验证 package/native 的初始化顺序。
    code="""
from pathlib import Path
import importlib.util
from gui.pdf_runtime import prepare_packaged_pdf
root=Path(importlib.util.find_spec('pymupdf').origin).parent.parent
prepare_packaged_pdf(root)
import pymupdf
doc=pymupdf.open();doc.new_page();assert doc.page_count==1;doc.close()
"""
    result=subprocess.run([sys.executable,'-X','utf8','-c',code],cwd=Path(__file__).resolve().parents[1],capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert result.returncode==0,result.stderr


def test_packaged_pdf_does_not_write_bytecode_into_distribution(tmp_path):
    folder = tmp_path / 'pymupdf'
    folder.mkdir()
    wrapper = folder / 'mupdf.py'
    wrapper.write_text("marker = 'fixture'\n", encoding='utf-8')
    code = """
from pathlib import Path
import sys
from gui.pdf_runtime import prepare_packaged_pdf
sys.dont_write_bytecode = False
prepare_packaged_pdf(Path(sys.argv[1]))
assert sys.modules['pymupdf.mupdf'].marker == 'fixture'
assert not sys.dont_write_bytecode
"""
    subprocess.run([sys.executable, '-X', 'utf8', '-c', code, str(tmp_path)],
                   cwd=Path(__file__).resolve().parents[1], check=True, timeout=15)
    assert list(folder.iterdir()) == [wrapper]
