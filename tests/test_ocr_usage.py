"""Estimates and actual OCR counts on synthetic files and a loopback server."""
from contextlib import closing
import json
import uuid

import pytest

from src.db import LIB_DB_NAME, connect
from src.jobs import create_job
from src.ocr_usage import batch_usage, record, seconds_per_page
from test_cloud_protocols import server
from test_desktop_service import finish
from test_document_imports import setup
from test_pdf_text_import import make_pdf, options


@pytest.mark.parametrize("enabled", [False, True])
def test_preview_is_local_and_uses_physical_pages_and_body_selection(tmp_path, monkeypatch, enabled):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("NATIVE_TOKEN", "synthetic")
    app, tasks = setup(tmp_path, monkeypatch)
    source = make_pdf(tmp_path / "合成.pdf", [
        "An excluded first chapter.", "Historic river transport records.", "Physical 3",
        "A different record of steamboat traffic.", "Physical 5",
    ])
    with server() as remote:
        selection = options(remote if enabled else None, page_range="2-4")
        app.plan_start([{"path": str(source), "kind": "file"}], app.generation, measure_ocr=True)
        finish(tasks)
        plan = tasks.snapshot().result["plan"]
        rows = [{"id": plan["units"][0]["id"], "title": "合成资料"}]
        engine = "profile" if enabled else "store"
        summary = app.import_review(plan["id"], app.generation, rows, engine, selection)
        assert not remote["jobs"] and not remote["calls"]
        usage = summary["usage"]
        assert usage["planned"] == usage["fragments"] == int(enabled)
        assert usage["local"] == (2 if enabled else 0)
        assert usage["seconds"] is None
        token = uuid.uuid4().hex
        receipt = app.import_submit(plan["id"], app.generation, summary["revision"], rows,
                                    engine, selection, token)
        assert receipt["accepted_count"] == 1
        finish(tasks)
        with closing(connect(app.root / LIB_DB_NAME)) as db:
            observed = batch_usage(db)["rows"]
        if enabled:
            assert [job["values"] for job in remote["jobs"].values()] == [["Physical 3"]]
            assert observed[0]["planned"] == observed[0]["pages"] == observed[0]["completed"] == 1
            assert observed[0]["submission_id"] == token and not observed[0]["unknown"]
            assert "Physical" not in json.dumps(observed) and "synthetic" not in json.dumps(observed)
        else:
            assert not observed and not remote["jobs"]


def test_usage_separates_reuse_failure_and_unknown(tmp_path, monkeypatch):
    app, _ = setup(tmp_path, monkeypatch)
    params = dict(submission_id=uuid.uuid4().hex, titles=["测试"],
                  model_business={"services": {"parser": {"model": "合成模型"}}})
    first = create_job(app.root, "ingest", params=params)
    second = create_job(app.root, "reocr", params=params)
    with closing(connect(app.root / LIB_DB_NAME)) as db, db:
        record(db, first, "plan", "test", pages=20)
        for i in range(5):
            record(db, first, "submit", "test", request_id=str(i), pages=2)
            record(db, first, ["unknown", "failed", "done", "done", "done"][i], "test",
                   request_id=str(i), pages=2, elapsed_ms=5000)
        record(db, second, "reuse", "test", pages=4, fragments=2)
        record(db, second, "resume", "test", pages=0, fragments=1)
        seen = batch_usage(db)["rows"][0]
        assert seen["failed"] == seen["unknown"] == seen["resumed"] == 1
        assert seen["attempts"] == 5 and seen["pages"] == 10
        assert seen["completed"] == 6 and seen["reused"] == 4 and seen["reused_fragments"] == 2
        assert seconds_per_page(db, "test") == 2.5
        assert seen["remaining_seconds"] == 25
        assert batch_usage(db, 10)["rows"] == []
        with pytest.raises(ValueError):
            batch_usage(db, -1)
