"""Synthetic LlamaParse v2 integration through CloudHTTP and the real job store."""
from contextlib import closing
import json
import time
from types import SimpleNamespace

import pymupdf
import pytest
import requests

from src.db import init_library
from src.model_access import cloud_protocols as protocols, llama_parse, services
from src.model_access.contracts import ModelError, ProcessingCancelled
from src.model_access.llama_parse import LLAMA_TIERS, parse_llama
from src.model_access.parser_jobs import file_digest


ROOT = "https://synthetic.invalid/api/v2"
JOB_ID = "pjb-123"
SUBMIT = ("POST", ROOT + "/parse/upload")
POLL = ("GET", ROOT + "/parse/" + JOB_ID + "?expand=markdown")
CREATED = {"id": JOB_ID, "status": "PENDING"}
PAGE = {"page_number": 1, "success": True, "markdown": "# 合成正文"}
DONE = {"job": {"id": JOB_ID, "status": "COMPLETED"}, "markdown": {"pages": [PAGE]},
        "result_content_metadata": {"markdown": {"presigned_url": "https://unused.invalid"}}}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("SYNTHETIC_LLAMA_KEY", "fixture-token")
    monkeypatch.setattr(protocols, "temp_dir", lambda: tmp_path)
    library = tmp_path / "library"
    conn, _ = init_library(library)
    conn.close()
    source = tmp_path / "synthetic.pdf"
    with pymupdf.open() as pdf:
        for i in (1, 2, 3):
            pdf.new_page().insert_text((20, 20), f"physical {i}")
        pdf.save(source)
    state = SimpleNamespace(calls=[], replies=[], uploads=[], tier="agentic", cancel=False)

    def send(method, url, **kwargs):
        state.calls.append((method, url))
        assert kwargs["headers"]["Authorization"] == "Bearer fixture-token"
        assert not kwargs["allow_redirects"]
        if method == "POST":
            name, stream, mime = kwargs["files"]["file"]
            assert name == "page.pdf" and mime == "application/pdf"
            assert json.loads(kwargs["data"]["configuration"]) == {"tier": state.tier, "version": "latest"}
            with pymupdf.open(stream=stream.read(), filetype="pdf") as pdf:
                state.uploads.append([page.get_text().strip() for page in pdf])
        reply = state.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if callable(reply):
            reply = reply()
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(reply).encode()
        response._content_consumed = True
        return response

    monkeypatch.setattr(protocols, "send_request", send)

    def parse():
        service = services.validate_service(dict(
            id="test-llama", type="ocr", provider="LlamaCloud", protocol="llamaparse",
            model=state.tier, name="synthetic", key_env="SYNTHETIC_LLAMA_KEY", base_url=ROOT,
        ))
        recipe = {"page_range": "2", "runtime": {"poll_interval": .001, "poll_timeout": 30, "retries": 2}}
        with closing(protocols.create_parser(service, recipe, library, control=lambda _: not state.cancel)) as parser:
            assert parser.max_pages == 1 and not parser.replay_vision
            state.rows = lambda: parser.store.rows(file_digest(source), service["id"], parser.revision)
            return parser.ocr_file_page(source, 2)

    state.parse = parse
    return state


@pytest.mark.parametrize("tier", LLAMA_TIERS)
def test_upload_only_selected_page_and_cache_inline_result(setup, tier):
    setup.tier = tier
    setup.replies = [CREATED, {"job": CREATED},
                     {"job": {"id": JOB_ID, "status": "RUNNING"}}, DONE]
    for _ in range(2):
        result = setup.parse()
        assert result.text == "# 合成正文" and result.source == {"page_no": 2}
    assert setup.calls == [SUBMIT, POLL, POLL, POLL]
    assert setup.uploads == [["physical 2"]]
    assert setup.rows()[0]["state"] == "done"


@pytest.mark.parametrize("lost", [{}, {"id": "../new"}, requests.ConnectionError("lost")])
def test_missing_id_never_replays_upload(setup, lost):
    setup.replies = [lost]
    for _ in range(2):
        with pytest.raises(ModelError) as error:
            setup.parse()
        assert error.value.pending_recovery and error.value.inconclusive
        assert setup.rows()[0]["state"] == "unknown"
    assert setup.calls == [SUBMIT]


def test_cancel_after_creation_saves_id_before_stopping(setup):
    def interrupt():
        setup.cancel = True
        return CREATED

    setup.replies = [interrupt, DONE]
    with pytest.raises(ProcessingCancelled):
        setup.parse()
    assert setup.rows()[0]["remote_id"] == JOB_ID
    assert setup.calls == [SUBMIT]
    setup.cancel = False
    assert setup.parse().text == PAGE["markdown"]
    assert setup.calls == [SUBMIT, POLL]


def test_poll_timeout_keeps_remote_job(setup, monkeypatch):
    setup.replies = [CREATED, {"job": CREATED}, DONE]
    clock = SimpleNamespace(monotonic=time.monotonic)

    def advance_past_deadline(*_args):
        clock.monotonic = lambda: time.monotonic() + 31

    with monkeypatch.context() as patch:
        patch.setattr(llama_parse, "time", clock)
        patch.setattr(protocols, "_wait", advance_past_deadline)
        with pytest.raises(protocols.RemotePollTimeout):
            setup.parse()
    assert setup.rows()[0]["state"] == "recoverable"
    assert setup.parse().text == PAGE["markdown"]
    assert setup.calls == [SUBMIT, POLL, POLL]


@pytest.mark.parametrize("bad", [
    {"job": {"status": "COMPLETED", "id": "other"}},
    {"job": {"status": "UNKNOWN", "id": JOB_ID}},
    {"markdown": {"pages": []}},
    {"markdown": {"pages": [PAGE, PAGE]}},
    {"markdown": {"pages": [PAGE | {"page_number": 2}]}},
    {"markdown": {"pages": [PAGE | {"success": 1}]}},
    {"markdown": {"pages": [PAGE | {"markdown": None}]}},
])
def test_bad_page_or_job_never_published_or_recreated(setup, bad):
    setup.replies = [CREATED, DONE | bad, DONE]
    with pytest.raises(ModelError):
        setup.parse()
    assert setup.rows()[0]["state"] == "recoverable"
    assert setup.parse().text == PAGE["markdown"]
    assert setup.calls == [SUBMIT, POLL, POLL]


@pytest.mark.parametrize("failed", [
    {"job": {"id": JOB_ID, "status": "FAILED", "error_message": "sensitive"}},
    {"job": {"id": JOB_ID, "status": "CANCELLED"}},
    DONE | {"markdown": {"pages": [{"page_number": 1, "success": False, "error": "sensitive"}]}},
])
def test_terminal_failure_is_not_repolled_or_leaked(setup, failed):
    setup.replies = [CREATED, failed]
    with pytest.raises(protocols.RemoteTaskFailed, match="LlamaParse"):
        setup.parse()
    row = setup.rows()[0]
    assert row["state"] == "remote_failed" and "sensitive" not in row["error"]
    assert setup.calls == [SUBMIT, POLL]


def test_multiple_input_pages_rejected_before_upload():
    with pytest.raises(ModelError, match="物理页"):
        parse_llama(None, None, {"source_pages": [1, 2]}, {})
