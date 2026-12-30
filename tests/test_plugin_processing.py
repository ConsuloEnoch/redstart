"""Confirm model operations against isolated libraries and offline fake transports."""
from contextlib import closing
import json
import socket
from threading import Event

import pytest

from src import reader, repo
from src.db import LIB_DB_NAME, connect
from src.ingest import ingest
from src.model_access import business
from src.ocr.mock import MockEngine
from src.plugin_processing import prepare
from src.plugin_server import PluginServer
from src.service_errors import ServiceError
from test_cli_business import add_text, cloud, library, pdf, save_defaults, save_model


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", lambda *_: pytest.fail("offline only"))


def _prepare(root, action, doc, model, **kwargs):
    return prepare(root, action, {"doc_id": doc, "model_id": model}, None, **kwargs)


def _job_count(root):
    with closing(connect(root / LIB_DB_NAME)) as db:
        return db.execute("SELECT count(*) FROM jobs").fetchone()[0]


def _correct(root, doc_id, page_no, text):
    with closing(connect(root / LIB_DB_NAME)) as conn, conn:
        page = repo.get_page(conn, doc_id, page_no)
        assert reader.save_text(conn, page, text, expected_version=reader.text_hash(page["ocr_text"] or ""),
                                commit_id=f"correct-{page_no}")["saved"]


def _scan(root, pages=3):
    pdf(root / "consume" / "synthetic.pdf", pages)
    engine = MockEngine()
    engine.skip_ocr = True
    ingest(root, engine, register_only=True)
    with closing(connect(root / LIB_DB_NAME)) as conn:
        return conn.execute("SELECT id FROM documents WHERE title='synthetic'").fetchone()[0]


def test_embed_offline_plan_then_confirm_only_requested_document(library, cloud):
    save_model("em", key_env="SECRET_ENV")
    doc = add_text(library, name="target", text="铁路文献")
    add_text(library, name="other", text="范围之外")
    before = _job_count(library)
    preview, confirm = _prepare(library, "embed", doc, "em")
    assert preview["pending_chunks"] == preview["eligible_pages"] == 1
    assert preview["model_id"] == "em" and preview["updates_search_binding"]
    assert preview["dry_run"] and not cloud["embedding"] and _job_count(library) == before
    result = confirm()
    assert result["status"] == "done" and result["embedded_chunks"] == 1 and result["job_id"]
    assert cloud["embedding"] == [(False, ["铁路文献"])]
    output = json.dumps([preview, result], ensure_ascii=False)
    for private in ("SECRET_ENV", "synthetic.invalid", "铁路文献", str(library)):
        assert private not in output


def test_reocr_only_selected_uncorrected_pages(library, cloud):
    doc = _scan(library)
    _correct(library, doc, 1, "保留校对稿")
    settings = business.default_ingestion_config()
    settings["parser"].update(page_range="1-2")
    save_defaults(library, settings)
    save_model("parser", "ocr")
    before = _job_count(library)
    preview, confirm = _prepare(library, "reocr", doc, "parser")
    assert preview["eligible_pages"] == preview["skipped_corrected"] == 1
    assert preview["total_pages"] == 3 and preview["page_range"] == "1-2"
    assert _job_count(library) == before and not cloud["destinations"]
    result = confirm()
    assert result["status"] == "done" and result["done_pages"] == 1
    assert [page for _, page in cloud["parser"]] == [2]
    with closing(connect(library / LIB_DB_NAME)) as conn:
        assert repo.get_page(conn, doc, 1)["ocr_text"] == "保留校对稿"
        assert repo.get_page(conn, doc, 2)["ocr_text"] == "合成 OCR 第2页"


@pytest.mark.parametrize("change", ["text", "service", "scope", "cancel"])
def test_confirmation_rechecks_frozen_inputs(library, cloud, change):
    doc = add_text(library, text="甲甲")
    save_model("em")
    before = _job_count(library)
    params = dict(doc_id=doc, model_id="em")
    preview, confirm = prepare(library, "embed", params, None)
    params["doc_id"] = 234
    preview["title"] = "mutated public preview"
    stop = Event()
    if change == "text":
        _correct(library, doc, 1, "乙乙")
    elif change == "service":
        save_model("em", base_url="https://changed.invalid/v1")
    elif change == "scope":
        settings = business.default_ingestion_config()
        settings["parser"].update(page_range="1")
        save_defaults(library, settings)
    else:
        stop.set()
    with pytest.raises(ServiceError) as err:
        confirm(cancel_event=stop)
    assert err.value.code == ("cancelled" if change == "cancel" else "conflict")
    assert not cloud["embedding"] and _job_count(library) == before


def test_reocr_rechecks_review_state_and_physical_original(library, cloud):
    doc = _scan(library, 2)
    save_model("parser", "ocr")
    _, confirm = _prepare(library, "reocr", doc, "parser")
    _correct(library, doc, 1, "人工已校")
    with pytest.raises(ServiceError) as err:
        confirm()
    assert err.value.code == "conflict"
    preview, confirm = _prepare(library, "reocr", doc, "parser")
    assert preview["eligible_pages"] == 1
    with closing(connect(library / LIB_DB_NAME)) as conn:
        source = library / conn.execute("SELECT file_path FROM files WHERE document_id=?", (doc,)).fetchone()[0]
    source.write_bytes(b"changed synthetic original")
    with pytest.raises(ServiceError) as err:
        confirm()
    assert err.value.code == "conflict" and not cloud["destinations"]


def test_model_or_scope_errors_never_accept_job(library, cloud):
    doc = add_text(library)
    save_model("ocr", "ocr")
    save_model("em")
    save_model("disabled", enabled=False)
    before = _job_count(library)
    for action, did, model in (("embed", doc, "ocr"), ("reocr", doc, "ocr"), ("embed", doc, "unknown"),
                               ("embed", doc, "disabled"), ("embed", doc + 99, "em"), ("reocr", 0, "ocr"),
                               ("embed", True, "em"), ("embed", doc, ""), ("embed", doc, None)):
        with pytest.raises(ServiceError):
            _prepare(library, action, did, model)
    with pytest.raises(ServiceError):
        prepare(library, "embed", dict(doc_id=doc, model_id="em", allow_remote=True), None)
    assert _job_count(library) == before and not cloud["destinations"] and not cloud["embedding"]


def test_all_corrected_pages_do_not_offer_confirmation(library, cloud):
    doc = _scan(library, 1)
    _correct(library, doc, 1, "已校")
    save_model("parser", "ocr")
    before = _job_count(library)
    preview, confirm = _prepare(library, "reocr", doc, "parser")
    assert preview["eligible_pages"] == 0 and preview["skipped_corrected"] == 1
    assert confirm is None and _job_count(library) == before and not cloud["destinations"]


def test_plugin_enforces_grants_and_per_request_consent(tmp_path, library, cloud):
    doc = add_text(library)
    save_model("em")
    with closing(connect(library / LIB_DB_NAME)) as conn:
        identity = {"path": str(library), "uuid": reader.library_uuid(conn)}
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"format": 1, "libraries": {
        "read": {**identity, "grants": ["remote"]},
        "work": {**identity, "grants": ["remote", "process"]},
    }}), encoding="utf-8")
    server = PluginServer(config)
    params = {"doc_id": doc, "model_id": "em"}
    with pytest.raises(ServiceError) as err:
        server.call_tool("preview_embed", dict(params, library_id="read"))
    assert err.value.code == "permission_denied"
    plan = server.call_tool("preview_embed", dict(params, library_id="work"))
    ticket = dict(library_id="work", token=plan["token"], action="embed", confirm=True)
    with pytest.raises(ServiceError) as err:
        server.call_tool("confirm_change", ticket)
    assert err.value.code == "remote_disabled" and not cloud["embedding"]
    ticket["allow_remote"] = True
    saved = server.call_tool("confirm_change", ticket)
    assert saved["result"]["status"] == "done" and len(cloud["embedding"]) == 1
    with pytest.raises(ServiceError) as err:
        server.call_tool("confirm_change", ticket)
    assert err.value.code == "preview_stale" and len(cloud["embedding"]) == 1


def test_cancelled_reocr_retains_completed_pages(library, monkeypatch):
    from src.model_access import cloud_protocols
    from src.ocr.base import PageResult
    doc = _scan(library)
    save_model("parser", "ocr")
    stop = Event()

    class Parser:
        def configure_file(self, file, pages):
            pass

        def ocr_file_page(self, file, page):
            stop.set()
            return PageResult(text="已完成第一页", conf=0.99)

        def close(self):
            pass

    monkeypatch.setattr(cloud_protocols, "create_parser", lambda *a, **kw: Parser())
    _, confirm = _prepare(library, "reocr", doc, "parser")
    result = confirm(cancel_event=stop)
    assert result["status"] == "cancelled" and result["done_pages"] == 1
    with closing(connect(library / LIB_DB_NAME)) as conn:
        assert repo.get_page(conn, doc, 1)["ocr_text"] == "已完成第一页"
        assert repo.get_page(conn, doc, 2)["ocr_text"] is None
        assert conn.execute("SELECT status FROM jobs WHERE id=?", (result["job_id"],)).fetchone()[0] == "cancelled"
