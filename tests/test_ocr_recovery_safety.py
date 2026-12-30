"""Cross-entry, targeted OCR recovery. Only a loopback synthetic service is used."""
from contextlib import closing
import json
import uuid

import pytest

from gui.business_actions import submit_process
from gui.recoverable_tasks import recovery_diagnostics
from src import business_pipeline as pipeline, cli
from src.db import connect, LIB_DB_NAME
from src.model_access import business, services
from src.model_access.contracts import ModelError
from src.ocredit import edit_page_with_text
from test_cli_business import args
from test_cloud_protocols import server, service
from test_desktop_service import finish
from test_document_imports import setup
from test_pdf_text_import import make_pdf, import_pdf, options


@pytest.fixture
def book(tmp_path, monkeypatch):
    app, tasks = setup(tmp_path, monkeypatch)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("NATIVE_TOKEN", "synthetic")
    source = make_pdf(tmp_path / "source.pdf", ["Leaf 1", "Leaf 2", "Leaf 3"])
    assert import_pdf(app, tasks, source, None, "store").state == "done"
    edit_page_with_text(app.root, 1, 1, "校对稿")
    with closing(connect(app.root / LIB_DB_NAME)) as conn, conn:
        conn.execute("INSERT INTO page_vectors(page_id,model,dim,vec) SELECT id,'test',1,zeroblob(4) FROM pages WHERE page_no=1")
    with server() as remote:
        yield app, tasks, remote


def send(app, opts, scope="pending_only", **policy):
    return submit_process(app, app.generation, [1], "ocr",
                          opts | {"ocr_reprocess": {"scope": scope, **policy}}, uuid.uuid4().hex)


@pytest.mark.parametrize("scope", ["pending_only", "selected_pages"])
def test_cli_uses_desktop_recovery_and_never_sends_corrected_pages(book, monkeypatch, capsys, scope):
    app, tasks, remote = book
    opts = options(remote, page_range="1-2" if scope == "selected_pages" else None)
    with monkeypatch.context() as hold:
        hold.setattr(tasks, "start_durable_batch", lambda _: [])
        job = send(app, opts, scope)["tasks"][0]["job_id"]
    with pytest.raises(ModelError, match="allow-remote"):
        cli.cmd_ingest(args(app.root, resume_job=job))
    cli.cmd_ingest(args(app.root, resume_job=job, dry_run=True))
    assert json.loads(capsys.readouterr().out)["missing_pages"] == (1 if scope == "selected_pages" else 2)
    assert not remote["calls"]
    cli.cmd_ingest(args(app.root, resume_job=job, allow_remote=True))
    outcome = json.loads(capsys.readouterr().out)
    assert outcome["status"] == "done" and outcome["resume_of"] == job and outcome["job_id"] != job
    wanted = ["Leaf 2"] if scope == "selected_pages" else ["Leaf 2", "Leaf 3"]
    assert [r["values"] for r in remote["jobs"].values()] == [wanted]
    with closing(connect(app.root / LIB_DB_NAME)) as conn:
        assert tuple(conn.execute("SELECT ocr_text,review_status FROM pages WHERE page_no=1").fetchone()) == ("校对稿", "corrected")
        assert conn.execute("SELECT count(*) FROM page_vectors").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM pages WHERE ocr_status='done'").fetchone()[0] == 1 + len(wanted)
    with pytest.raises(ModelError, match="恢复记录"):
        cli.cmd_ingest(args(app.root, resume_job=job, allow_remote=True))


def test_queued_confirmed_replacement_does_not_authorize_a_later_correction(book, monkeypatch):
    app, tasks, remote = book
    with monkeypatch.context() as hold:
        hold.setattr(tasks, "start_durable_batch", lambda _: [])
        job = send(app, options(remote, page_range="1"), "selected_pages",
                   include_corrected=True, confirmed=True)["tasks"][0]["job_id"]
    edit_page_with_text(app.root, 1, 1, "新的校对稿")
    with pytest.raises(SystemExit) as exc:
        cli.cmd_ingest(args(app.root, resume_job=job, allow_remote=True))
    assert exc.value.code == 2 and not remote["calls"]
    with closing(connect(app.root / LIB_DB_NAME)) as conn:
        assert conn.execute("SELECT ocr_text FROM pages WHERE page_no=1").fetchone()[0] == "新的校对稿"


def test_cli_fresh_reocr_protects_corrections(book):
    app, _, remote = book
    opts = options(remote)
    cli.cmd_reocr(args(app.root, doc_id=1, parser_model_id=opts["ingestion"]["parser"]["model_id"], allow_remote=True))
    assert [r["values"] for r in remote["jobs"].values()] == [["Leaf 2", "Leaf 3"]]


def test_keep_old_success_and_retry_only_a_failed_replacement(book):
    app, tasks, remote = book
    opts = options(remote)
    send(app, opts)
    assert finish(tasks).state == "done"
    remote["failed_jobs"] = {"job-2"}
    opts["ingestion"]["parser"]["page_range"] = "2"
    send(app, opts, "selected_pages")
    assert finish(tasks).state == "partial"
    with closing(connect(app.root / LIB_DB_NAME)) as conn:
        assert tuple(conn.execute("SELECT ocr_text,ocr_status FROM pages WHERE page_no=2").fetchone()) == ("Leaf 2", "done")
    opts["ingestion"]["parser"]["page_range"] = None
    assert send(app, opts, "failed_only")["accepted_count"] == 1
    assert finish(tasks).state == "done"
    assert remote["jobs"]["job-3"]["values"] == ["Leaf 2"]
    assert send(app, opts, "failed_only")["accepted_count"] == 0


def test_fresh_retry_does_not_replace_a_remote_id(book, monkeypatch):
    from src.model_access import cloud_protocols
    app, tasks, remote = book
    opts = options(remote)
    remote["pending"] = True
    original = cloud_protocols.CloudParser.__init__

    def short(self, *args, **kwargs):
        original(self, *args, **kwargs)
        self.poll_timeout = .3

    with monkeypatch.context() as slow:
        slow.setattr(cloud_protocols.CloudParser, "__init__", short)
        job = send(app, opts)["tasks"][0]["job_id"]
        assert finish(tasks).state == "partial"
    remote["pending"] = False
    for scope in ("failed_only", "all"):
        result = send(app, opts, scope)
        assert result["accepted_count"] == 0 and str(job) in result["rejected"][0]["reason"]
    app.retry_import(app.generation, job, {"mode": "snapshot", "remote_confirmed": True})
    assert finish(tasks).state == "done"
    assert len(remote["jobs"]) == 1


@pytest.mark.parametrize("model", ["test", "deepseek-ai/deepseek-ocr", "PaddlePaddle/PaddleOCR-VL-1.5"])
def test_compat_unknown_must_be_visible_before_changing_service(book, monkeypatch, model):
    app, tasks, remote = book
    saved = services.save_service(service(remote, "custom") | {"model": model})
    config = business.default_ingestion_config()
    config["parser"].update(enabled=True, model_id=saved["id"])
    with monkeypatch.context() as hold:
        hold.setattr(tasks, "start_durable_batch", lambda _: [])
        job = send(app, {"ingestion": config, "remote_confirmed": True})["tasks"][0]["job_id"]
    snapshot, params = pipeline.load_job_snapshot(app.root, job)
    digest, = params["source_hashes"]
    with closing(connect(app.root / LIB_DB_NAME)) as conn:
        source = app.root / conn.execute("SELECT file_path FROM files").fetchone()[0]
        with closing(pipeline.BusinessParser(app.root, snapshot, job_id=job, allowed_hashes=[digest])) as engine:
            parser = engine.adapter
            row = parser.store.ensure(source=source, source_hash=digest, service=parser.service,
                                      revision=parser.revision, pages=[2], recipe=parser.recipe, job_id=job)
            parser.store.update(row["id"], state="unknown")
        diagnosis = recovery_diagnostics(conn, [digest], snapshot, params)
        assert diagnosis["unknown_requests"] == diagnosis["unknown_pages"] == 1
    changed = options(remote) | {"mode": "current"}
    with pytest.raises(ModelError, match="未决远端请求"):
        app.retry_import(app.generation, job, changed)
    assert not remote["calls"]
    app.retry_import(app.generation, job, changed | {"resubmit_unknown": True})
    assert finish(tasks).state == "done"
    assert [r["values"] for r in remote["jobs"].values()] == [["Leaf 2", "Leaf 3"]]
