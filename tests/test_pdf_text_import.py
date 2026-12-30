"""Local PDF body detection and cloud fallbacks, with isolated synthetic originals."""
from contextlib import closing
import uuid

import pymupdf
import pytest
from gui.business_actions import submit_process
from src import repo
from src.business_pipeline import BusinessParser, process_registered_files
from src.db import connect, LIB_DB_NAME
from src.model_access import business, services
from src.ocr import pdf
from src.ocredit import edit_page_with_text
from src.search import search
from test_cloud_protocols import server, service
from test_desktop_service import finish, plan
from test_document_imports import setup, submit


def make_pdf(path, lines):
    with pymupdf.open() as doc:
        for line in lines:
            page = doc.new_page()
            if line:
                page.insert_text((72, 72), line, fontname="helv" if line.isascii() else "china-s")
        doc.save(path)
    return path


def options(remote=None, *, page_range=None, force=False):
    config = business.default_ingestion_config()
    config["parser"]["enabled"] = remote is not None
    if remote is not None:
        model = services.save_service(service(remote, "mineru" if force else "paddleocr"))
        config["parser"].update(model_id=model["id"], page_range=page_range, ocr_mode="force" if force else "auto")
    return {"ingestion": config, "remote_confirmed": True}


def import_pdf(app, tasks, source, processing, engine="profile"):
    preview = plan(app, tasks, [source])
    assignments = [{"id": preview["units"][0]["id"], "title": "合成扫描本"}]
    receipt = submit(app, preview, assignments, engine, processing)
    assert receipt["accepted_count"] == 1, receipt
    finish(tasks)
    return tasks.get(receipt["tasks"][0]["task_id"])


@pytest.mark.parametrize('engine', ['profile', 'store'])
def test_local_pdf_text_is_indexed_without_ocr_and_keeps_physical_pages(tmp_path, monkeypatch, engine):
    app, tasks = setup(tmp_path, monkeypatch)
    source = make_pdf(tmp_path / "文字与扫描.pdf", [
        "A catalogue of river ports and shipping.", None, "这是一段可以检索的中文史料正文。",
        "CONFIDENTIAL WATERMARK", "Doc9 physical 5", "Bad glyphs (cid:419) in an incomplete record.",
    ])
    original = source.read_bytes()
    result = import_pdf(app, tasks, source, options(), engine)
    assert result.state == "done", result.error
    assert source.read_bytes() == original
    assert [row["page_no"] for row in search(app.root, "shipping")] == [1]
    assert [row["page_no"] for row in search(app.root, "中文史料")] == [3]
    assert not search(app.root, "watermark")
    with closing(connect(app.root / LIB_DB_NAME)) as conn:
        rows = conn.execute("SELECT * FROM pages ORDER BY page_no").fetchall()
        assert [row["ocr_status"] for row in rows] == ["done", "pending", "done", "pending", "pending", "pending"]
        for row in (rows[0], rows[2]):
            assert row["ocr_engine"] == "text-import:pdf"
            parsed = repo.get_page_parse_result(conn, row["id"])["result"]
            assert parsed["source"]["page_no"] == row["page_no"]
            assert parsed["text"] == row["ocr_text"]
        assert conn.execute("SELECT count(*) FROM parse_requests").fetchone()[0] == 0


def test_header_watermark_broken_glyphs_and_scan_caption_are_not_body(tmp_path):
    source = tmp_path / "headers.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 31), "Annual proceedings of the historical society")
        doc.new_page().insert_text((72, 820), "A long running footer with page numbers")
        doc.new_page().insert_text((72, 375), "Do not distribute this reproduction")
        doc.new_page().insert_text((72, 375), "OCR text with ??? missing glyphs")
        doc.new_page().insert_text((72, 375), "这是缺少字符的□文字层")
        scan = doc.new_page()
        pixels = pymupdf.Pixmap(pymupdf.csGRAY, (0, 0, 50, 75))
        pixels.clear_with(128)
        scan.insert_image(scan.rect, pixmap=pixels)
        scan.insert_text((72, 125), "Library of local history")
        doc.save(source)
    assert not list(pdf.body_text_pages(source, range(1, 7)))


def test_mixed_pdf_only_sends_non_text_pages_in_scope(tmp_path, monkeypatch):
    app, tasks = setup(tmp_path, monkeypatch)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("NATIVE_TOKEN", "synthetic")
    source = make_pdf(tmp_path / "mixed.pdf", [
        "An excluded first chapter.", "Historic river transport records.", "Physical 3",
        "A different record of steamboat traffic.", "Physical 5",
    ])
    with server() as remote:
        result = import_pdf(app, tasks, source, options(remote, page_range="2-4"))
        assert result.state == "done", result.error
        assert (result.completed, result.total) == (3, 3)
        assert [job["values"] for job in remote["jobs"].values()] == [["Physical 3"]]
    with closing(connect(app.root / LIB_DB_NAME)) as conn:
        rows = conn.execute("SELECT * FROM pages ORDER BY page_no").fetchall()
        assert [r["ocr_status"] for r in rows] == ["pending", "done", "done", "done", "pending"]
        assert rows[1]["ocr_engine"] == rows[3]["ocr_engine"] == "text-import:pdf"
        assert rows[2]["ocr_text"] == "Physical 3" and "paddleocr" in rows[2]["ocr_engine"]
        assert conn.execute("SELECT source_pages_json FROM parse_requests").fetchone()[0] == "[3]"


def test_supplement_prefers_local_text_and_rerun_protects_corrections(tmp_path, monkeypatch):
    app, tasks = setup(tmp_path, monkeypatch)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("NATIVE_TOKEN", "synthetic")
    lines = ["First archival record.", "Second archival record.", "Physical 3"]
    source = make_pdf(tmp_path / "original.pdf", lines)
    assert import_pdf(app, tasks, source, None, "store").state == "done"
    with closing(connect(app.root / LIB_DB_NAME)) as conn:
        assert conn.execute("SELECT count(*) FROM pages WHERE ocr_status='pending'").fetchone()[0] == 3
        did = conn.execute("SELECT id FROM documents").fetchone()[0]
    edit_page_with_text(app.root, did, 1, "第一张的人工校对")
    with server() as remote:
        processing = options(remote)
        for scope in ("pending_only", "all"):
            receipt = submit_process(app, app.generation, [did], "ocr",
                                     processing | {"ocr_reprocess": {"scope": scope}}, uuid.uuid4().hex)
            assert receipt["accepted_count"] == 1
            assert finish(tasks).state == "done"
            with closing(connect(app.root / LIB_DB_NAME)) as conn:
                row = repo.get_page(conn, did, 1)
                assert (row["review_status"], row["ocr_text"]) == ("corrected", "第一张的人工校对")
                assert (repo.get_page(conn, did, 2)["ocr_engine"] == "text-import:pdf") == (scope == "pending_only")
        assert [job["values"] for job in remote["jobs"].values()] == [["Physical 3"], lines[1:]]


def test_force_mode_uses_parser_even_for_searchable_text(tmp_path, monkeypatch):
    app, tasks = setup(tmp_path, monkeypatch)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("NATIVE_TOKEN", "synthetic")
    lines = ["Direct transcription of a ledger."]
    source = make_pdf(tmp_path / "forced.pdf", lines)
    with server() as remote:
        result = import_pdf(app, tasks, source, options(remote, force=True))
        assert result.state == "done", result.error
        assert [batch["values"] for batch in remote["batches"].values()] == [lines]


def test_text_recovery_keeps_frozen_range_and_rechecks_manual_edits(tmp_path, monkeypatch):
    app, tasks = setup(tmp_path, monkeypatch)
    source = make_pdf(tmp_path / "recovery.pdf", [
        "Preserve the first page.", "Replace the second page.", "Read this final passage.",
    ])
    assert import_pdf(app, tasks, source, None, "store").state == "done"
    with closing(connect(app.root / LIB_DB_NAME)) as conn:
        fid, did = conn.execute("SELECT id, document_id FROM files").fetchone()
    read = pdf.body_text_pages
    checked = []

    def edit_after_read(path, numbers):
        for number, text in read(path, numbers):
            checked.append(number)
            if number == 2:
                assert edit_page_with_text(app.root, did, number, "读取后手工校对")["updated"]
            yield number, text

    monkeypatch.setattr(pdf, "body_text_pages", edit_after_read)
    snapshot = business.resolve_ingestion_config(options()["ingestion"])
    snapshot["source_page_range"] = "2-3"
    with closing(BusinessParser(app.root, snapshot)) as engine:
        result = process_registered_files(app.root, engine, file_ids=[fid])
    assert checked == [2, 3] and result["failed_pages"] == 1
    with closing(connect(app.root / LIB_DB_NAME)) as conn:
        assert repo.get_page(conn, did, 1)["ocr_status"] == "pending"
        assert repo.get_page(conn, did, 2)["ocr_text"] == "读取后手工校对"
        assert repo.get_page(conn, did, 3)["ocr_text"] == "Read this final passage."


def test_local_text_can_be_vectorized_without_requesting_cloud_ocr(tmp_path, monkeypatch):
    from test_document_imports import _vector_options
    app, tasks = setup(tmp_path, monkeypatch)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    source = make_pdf(tmp_path / "vector.pdf", ["This passage belongs in the local index."])
    with server() as remote:
        result = import_pdf(app, tasks, source, _vector_options(remote["url"] + "/v1"))
        assert result.state == "done", result.error
        assert [path for _, path, _ in remote["calls"]] == ["/v1/embeddings"]
        assert "passage" in remote["embedding"]["input"][0]


def test_cli_no_ocr_uses_text_layer_without_remote_consent(tmp_path, monkeypatch):
    from src import cli
    from test_cli_business import args
    app, _ = setup(tmp_path, monkeypatch)
    make_pdf(app.root / "consume" / "local.pdf", ["The central archives of Beijing.", None])
    cli.cmd_ingest(args(app.root, no_ocr=True))
    assert [row["page_no"] for row in search(app.root, "archives")] == [1]
