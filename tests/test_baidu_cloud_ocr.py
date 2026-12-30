"""Isolated single-page Baidu AI Cloud jobs and their durable recovery."""
import base64
from contextlib import closing
import json
from unittest.mock import MagicMock

import pymupdf
import pytest
import requests

from src.db import LIB_DB_NAME, connect, init_library
from src.model_access import baidu_cloud_ocr as baidu, cloud_protocols as cloud
from src.model_access.concurrency import CloudSlots
from src.model_access.contracts import ModelError


_BASE = "https://synthetic.invalid/rest/2.0/brain/online/v2"
_SIGNED = "https://synthetic.bj.bcebos.com/output/result.json?signature=never-log"
_TASK = "task-123"
_PAGE = {"page_num": 0, "text": "合成史料正文"}


def _reply(payload):
    response = MagicMock(status_code=200, headers={}, raw=None)
    response.__enter__.return_value = response
    response.iter_content.return_value = [json.dumps(payload).encode()]
    return response


def _task(**fields):
    return _reply({"error_code": 0, "result": {"task_id": _TASK, **fields}})


def _done():
    return _task(status="success", parse_result_url=_SIGNED)


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("BAIDU_SYNTHETIC", "private-test-key")
    monkeypatch.setattr(cloud, "slots", CloudSlots())
    monkeypatch.setattr(cloud, "temp_dir", lambda: tmp_path)
    root = tmp_path / "library"
    conn, _ = init_library(root)
    conn.close()
    with pymupdf.open() as doc:
        for index in range(3):
            doc.new_page(width=200, height=100).insert_text((5, 30), f"Synthetic {index+1}")
        doc.save(root / "private-title.pdf")
    return root


@pytest.fixture
def send(monkeypatch):
    transport = MagicMock()
    monkeypatch.setattr(cloud, "send_request", transport)
    return transport


def _read(library, model="PaddleOCR-VL-1.8", **runtime):
    service = {"type": "ocr", "protocol": "baidu-cloud-ocr", "model": model, "id": "test-baidu",
               "provider": "百度智能云", "base_url": _BASE, "key_env": "BAIDU_SYNTHETIC"}
    settings = {"parser": {"page_range": "2", "runtime": {"poll_interval": .001, "retries": 0, **runtime}}}
    with closing(cloud.create_parser(service, settings, library)) as parser:
        assert parser.max_pages == 1 and not parser.replay_vision
        return parser.ocr_file_page(library / "private-title.pdf", 2)


def _record(library):
    with closing(connect(library / LIB_DB_NAME)) as conn:
        rows = conn.execute("SELECT * FROM parse_requests").fetchall()
        assert len(rows) == 1
        return dict(rows[0])


@pytest.mark.parametrize(("model", "route"), [
    ("PaddleOCR-VL-1.8", "paddle-vl-parser"), ("Unlimited-OCR 2", "unlimited-ocr-parser"),
])
def test_one_page_only_bearer_and_unauthenticated_result(library, send, model, route):
    assert model in baidu.BAIDU_MODELS
    send.side_effect = [_task(), _task(status="pending"), _task(status="running"),
                        _done(), _reply({"pages": [_PAGE]})]
    result = _read(library, model)
    assert result.text == _PAGE["text"] and result.source == {"page_no": 2}
    assert _read(library, model).text == result.text  # cached, even after restart
    endpoint = _BASE + "/" + route + "/task"
    calls = send.call_args_list
    assert [c.args for c in calls] == (
        [("POST", endpoint)] + [("POST", endpoint + "/query")] * 3 + [("GET", _SIGNED)]
    )
    for call in calls[:-1]:
        assert call.kwargs["headers"] == {"Authorization": "Bearer private-test-key"}
    form = calls[0].kwargs["data"]
    assert set(form) == {"file_name", "file_data"} and form["file_name"] == "fragment.pdf"
    with pymupdf.open(stream=base64.b64decode(form["file_data"], validate=True), filetype="pdf") as doc:
        assert [page.get_text().strip() for page in doc] == ["Synthetic 2"]
    assert all(c.kwargs["data"] == {"task_id": _TASK} for c in calls[1:-1])
    assert not calls[-1].kwargs["authenticated"] and not calls[-1].kwargs["headers"]
    assert all(not call.kwargs["allow_redirects"] for call in calls)
    record = _record(library)
    assert record["state"] == "done" and record["remote_id"] == _TASK
    assert "never-log" not in str(record) and "private-test-key" not in str(record)


@pytest.mark.parametrize("failure", [
    requests.ReadTimeout("private"), {"error_code": 0, "result": {}},
    {"error_code": 0, "result": {"task_id": "https://private.invalid/"}},
    {"error_code": 282000, "error_msg": "private"},
])
def test_unconfirmed_creation_never_reposts(library, send, failure):
    send.side_effect = [_reply(failure) if isinstance(failure, dict) else failure]
    for _ in range(2):
        with pytest.raises(ModelError) as error:
            _read(library, retries=2)
        assert error.value.pending_recovery
        assert "private" not in str(error.value)
        assert _record(library)["state"] == "unknown"
    send.assert_called_once()


@pytest.mark.parametrize("failure", ["timeout", "download"])
def test_resume_known_job_queries_instead_of_resubmitting(library, send, failure):
    first = [_task(status="running")] if failure == "timeout" else [_done(), requests.ReadTimeout("private")]
    send.side_effect = [_task(), *first, _done(), _reply({"pages": [_PAGE]})]
    with pytest.raises(ModelError) as error:
        _read(library, poll_interval=.3, poll_timeout=.15 if failure == "timeout" else 10)
    assert error.value.pending_recovery
    assert _record(library)["state"] == "recoverable"
    assert _record(library)["remote_id"] == _TASK
    assert _read(library).text == _PAGE["text"]
    assert sum(c.args[1].endswith("/task") for c in send.call_args_list) == 1


def test_explicit_auth_rejection_is_not_an_unconfirmed_billable_request(library, send):
    send.return_value = _reply({"error_code": 6, "error_msg": "private details"})
    with pytest.raises(ModelError, match="无接口权限") as error:
        _read(library)
    assert "private" not in str(error.value)
    assert _record(library)["state"] == "failed"
    send.assert_called_once()


@pytest.mark.parametrize("url", [
    None, "file:///x", "http://synthetic.bj.bcebos.com/result", "https://localhost/test",
    "https://x.bcebos.com.invalid/result", "https://user@x.bcebos.com/result",
    "https://x.bcebos.com:9443/result", "https://x.bcebos.com/result#unexpected", "https://[broken",
])
def test_reject_unsafe_download_links_before_get(library, send, url):
    send.side_effect = [_task(), _task(status="success", parse_result_url=url)]
    with pytest.raises(ModelError, match="地址"):
        _read(library)
    assert _record(library)["state"] == "recoverable"
    assert send.call_count == 2


@pytest.mark.parametrize("pages", [
    None, [], [_PAGE, _PAGE], [{"page_num": 0}], [_PAGE | {"page_num": 1}],
    [_PAGE | {"page_num": False}], [_PAGE | {"text": None}],
])
def test_reject_wrong_page_shape(library, send, pages):
    send.side_effect = [_task(), _done(), _reply({"pages": pages})]
    with pytest.raises(ModelError):
        _read(library)
    assert not _record(library)["result_json"]


@pytest.mark.parametrize(("payload", "state"), [
    ({"status": "failed", "task_error": "private failure"}, "remote_failed"),
    ({"status": "failed", "task_id": "different"}, "recoverable"),
    ({"status": "unknown"}, "recoverable"),
])
def test_task_id_must_match_before_terminal_transition(library, send, payload, state):
    send.side_effect = [_task(), _task(**payload)]
    with pytest.raises(ModelError) as error:
        _read(library)
    assert "private" not in str(error.value)
    assert _record(library)["state"] == state
    assert send.call_count == 2
