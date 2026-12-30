"""Bounded download and direct Unicode PDF access on disposable inputs."""
from contextlib import closing
import io
import shutil
import tempfile
import zipfile

import pytest
import requests

from src.model_access import cloud_protocols as cloud
from src.model_access.contracts import ModelError, ProcessingCancelled
from src.ocr import pdf
from test_cloud_protocols import service, zip_result
from test_desktop_service import service as desktop_service, plan


def test_unicode_pdf_does_not_copy_and_preflight_reuses_identical_content(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path/"runtime"))
    desktop, tasks = desktop_service(tmp_path)
    source = tmp_path / "正文一號𠮷.pdf"
    with pdf.pymupdf.open() as doc:
        for _ in range(60):
            doc.new_page()
        doc.set_toc([[1, "One", 1]])
        doc.embfile_add("synthetic.bin", b"x" * (4 * 1024**2))
        source.write_bytes(doc.tobytes(garbage=0, deflate=False))
    duplicate = tmp_path / "副本.pdf"
    duplicate.write_bytes(source.read_bytes())
    def no_copy(*args,**kwargs):
        pytest.fail("duplicated the PDF on disk")
    monkeypatch.setattr(shutil, "copyfile", no_copy)
    calls = []
    count = pdf.page_count
    def counted(path):
        calls.append(path)
        return count(path)
    monkeypatch.setattr(pdf, "page_count", counted)
    result = plan(desktop, tasks, [source,duplicate])
    assert len(calls) == 1
    assert [unit["pages"] for unit in result["units"]] == [60,60]
    assert pdf.extract_toc(source)[0] == (1,"One",1)
    assert len(pdf.extract_textlayer(source)) == 60
    with closing(pdf.render_pages(source,dpi=36)) as images:
        assert next(images)[0] == 1


class Response:
    status_code = 200
    headers = {}
    def __init__(self,chunks):
        self.chunks=chunks
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def iter_content(self, size):
        for value in self.chunks:
            if isinstance(value,Exception):raise value
            yield value


def test_mineru_zip_download_retries_truncate_and_parse_by_file(monkeypatch, tmp_path):
    body = zip_result(["page one"])
    replies = iter([
        Response([b"x"*65536,requests.ConnectionError()]),
        Response([body[:12],body[12:]]),
    ])
    monkeypatch.setattr(cloud, "send_request",lambda *args,**kw:next(replies))
    monkeypatch.setattr(cloud, "_wait", lambda *args:None)
    with closing(cloud.CloudHTTP(service({"url":"https://synthetic.invalid"}))) as client:
        with tempfile.TemporaryFile(dir=tmp_path) as f:
            size = client.request("GET","https://synthetic.invalid/result",auth=False,download_file=f)
            assert size == len(body) and f.tell() == 0
            assert f.seek(0,2) == len(body)
            f.seek(0)
            assert cloud.mineru_results(f,[3],[[100,200]],"test")["3"]["text"]=="page one"


def test_download_limit_and_cancel_do_not_leave_a_partial_file(monkeypatch, tmp_path):
    replies = iter([Response([b"a"*64,b"b"*64])])
    monkeypatch.setattr(cloud, "send_request",lambda *args,**kw:next(replies))
    with closing(cloud.CloudHTTP(service({"url":"https://synthetic.invalid"}))) as client:
        with pytest.raises(ModelError,match="上限"), tempfile.TemporaryFile(dir=tmp_path) as f:
            client.request("GET","https://synthetic.invalid/result",auth=False,download_file=f,max_bytes=100)
    assert not list(tmp_path.iterdir())
    with pytest.raises(ProcessingCancelled):
        cloud.mineru_results(io.BytesIO(zip_result(["text"])), [1],[[10,10]],"test",control=lambda:False)
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,"w") as f:
        f.writestr("page_middle.json",b"not JSON")
    with pytest.raises(ModelError, match="无效"):
        cloud.mineru_results(stream,[1],[[10,10]],"test")
