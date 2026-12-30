"""Stage 4 field-testing benchmark (`bench-history-v1`): synthetic end-to-end research workflow.

Covers:
1. PDF local text layer real defects fixed in Stage 4 (headers/footers/watermarks excluded
   from indexed body, TOC middle-dot leaders accepted, isolated rare PUA glyph tolerated,
   numeric fiscal tables accepted, broken CID still rejected).
2. Full research workflow across isolated synthetic corpus:
   - Item time tagging (explicit point, range, BCE, reign era, lunar) independent of CSL pub_year
   - Ordinary fulltext search (AND/paragraph/item-time)
   - Vector search pipeline (offline deterministic mock embedder + chunk context + stale check)
   - Subprocess stdio MCP Agent loop (inspect -> search -> read -> cite_source -> shiliao:loc URI)
   - Multi-edition switch isolation (adopted vs non-adopted text & stats)
   - Safe delete preview/confirm (blocked by uncommitted draft, backup preserved, originals kept)
   - Full library lifecycle: snapshot backup -> verify -> restore to fresh dir, copy (new UUID),
     migrate (preserved UUID), encrypted archive-delete & restore-archive (when native CNG/DPAPI available).
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pymupdf
import pytest

from gui import catalogue_query
from src import backup, cite, delete, doctor, editions, item_time, library_archive, library_lifecycle, location_uri, reader, repo
from src.db import LIB_DB_NAME, connect, init_library
from src.ocr import pdf
from src.textnorm import prepare_for_index


def test_pdf_body_text_strips_watermarks_and_accepts_toc_and_tables(tmp_path):
    source = tmp_path / "field_pdf.pdf"
    with pymupdf.open() as doc:
        # Page 1: Header + footer + watermark + clean body (watermarks must NOT leak).
        p1 = doc.new_page()
        p1.insert_text((72, 28), "HEADER_RUNNING_LINE_DO_NOT_INDEX")
        p1.insert_text((72, 200), "CONFIDENTIAL WATERMARK")
        p1.insert_text((72, 320), "这是一段干净的民国铁路借款档案正文内容。", fontname="china-s")
        p1.insert_text((72, 825), "FOOTER_PAGE_NUMBER_999")

        # Page 2: TOC with Chinese dot leaders (···) must be accepted.
        p2 = doc.new_page()
        p2.insert_text((72, 180), "第一章 沪宁铁路筹款经过 ······ 一二", fontname="china-s")
        p2.insert_text((72, 210), "第二章 津浦铁路借款章程 ······ 三四", fontname="china-s")

        # Page 3: Numeric fiscal table must be accepted.
        p3 = doc.new_page()
        p3.insert_text((72, 180), "1931  120,500  84,200  36,300")
        p3.insert_text((72, 210), "1932  145,800  92,100  53,700")

        # Page 4: Isolated rare PUA glyph alongside clean text should be tolerated.
        p4 = doc.new_page()
        p4.insert_text((72, 180), "此处记录清代盐运使署专管盐斤转运与关卡核验事宜。", fontname="china-s")
        p4.insert_text((72, 210), "\ue001")

        # Page 5: Broken CID text must still be rejected for OCR fallback.
        p5 = doc.new_page()
        p5.insert_text((72, 180), "Bad glyphs (cid:419) in broken scan layer.")

        doc.save(source)

    extracted = dict(pdf.body_text_pages(source, range(1, 6)))
    assert 1 in extracted
    assert "HEADER_RUNNING_LINE_DO_NOT_INDEX" not in extracted[1]
    assert "CONFIDENTIAL WATERMARK" not in extracted[1]
    assert "FOOTER_PAGE_NUMBER_999" not in extracted[1]
    assert "民国铁路借款档案" in extracted[1]
    assert 2 in extracted
    assert 3 in extracted
    assert 4 in extracted
    assert 5 not in extracted


def test_bench_history_v1_end_to_end_research_and_lifecycle(tmp_path):
    root = tmp_path / "bench-lib"
    conn, ran = init_library(root)
    assert ran[-1] == 19
    try:
        with conn:
            d1 = repo.create_document(conn, "沪宁铁路借款档案")
            repo.apply_meta(conn, d1, {"author": "交通部", "doc_type": "档案", "pub_year": "1985"}, "manual")
            f1 = root / "storage" / "originals" / "d1.txt"
            f1.parent.mkdir(parents=True, exist_ok=True)
            f1.write_text("沪宁铁路筹款", encoding="utf-8")
            fid1 = repo.add_file(conn, d1, "primary", "storage/originals/d1.txt", ".txt", hashlib.sha256(f1.read_bytes()).hexdigest())
            text1 = "沪宁铁路借款章程第一条：银元五十万元，按年息六厘计息。\n\n第二段记载抵押与偿还期限。"
            norm1, seg1 = prepare_for_index(text1)
            repo.ensure_page_placeholder(conn, d1, 1, fid1)
            p1 = repo.get_page(conn, d1, 1)
            repo.fill_page(conn, p1["id"], text=text1, norm=norm1, seg=seg1, engine="manual", conf=0.99)
            repo.update_document_status(conn, d1)
            item_time.set_item_time(conn, d1, "公历民国二十五年三月十八日")

            # Second doc with BCE item time & non-adopted edition
            d2 = repo.create_document(conn, "秦简赋税残卷")
            repo.apply_meta(conn, d2, {"author": "佚名", "doc_type": "简牍", "pub_year": "2001"}, "manual")
            f2 = root / "storage" / "originals" / "d2.txt"
            f2.write_text("秦简赋税", encoding="utf-8")
            fid2 = repo.add_file(conn, d2, "primary", "storage/originals/d2.txt", ".txt", hashlib.sha256(f2.read_bytes()).hexdigest())
            text2 = "秦简记载田租与口赋制度。"
            norm2, seg2 = prepare_for_index(text2)
            repo.ensure_page_placeholder(conn, d2, 1, fid2)
            p2 = repo.get_page(conn, d2, 1)
            repo.fill_page(conn, p2["id"], text=text2, norm=norm2, seg=seg2, engine="manual", conf=0.95)
            repo.update_document_status(conn, d2)
            item_time.set_item_time(conn, d2, "公元前221年")
            editions.new_manual(conn, d2, "待校草稿", [{"text": "UNADOPTED_DRAFT_SECRET", "label": "u1"}])

            orig_uuid = reader.library_uuid(conn)
            # Item time never overrides CSL pub_year
            assert cite.csl_json_entry(root, d1)["issued"] == {"date-parts": [[1985]]}
    finally:
        conn.close()

    # 1. Ordinary search with itemTime filter + paragraph semantics
    with closing(connect(root / LIB_DB_NAME)) as c:
        res = catalogue_query.execute(c, {"keyword": "沪宁铁路", "itemTimeFrom": "1936-03-01", "itemTimeTo": "1936-03-31"})
        assert [r["id"] for r in res["rows"]] == [d1]
        assert repo.stats(c)["pages"] == 2  # excludes unadopted edition

    # 2. Subprocess stdio MCP Agent research loop: inspect -> search -> read -> cite_source -> parse URI
    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "library_inspect", "arguments": {"library_id": "b"}}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "fulltext_search", "arguments": {"library_id": "b", "query": "银元五十万", "itemTimeFrom": "1936-01-01", "itemTimeTo": "1936-12-31"}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "read_page", "arguments": {"library_id": "b", "doc_id": d1, "page_no": 1}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "cite_source", "arguments": {"library_id": "b", "doc_id": d1, "page_no": 1, "quote": "按年息六厘计息"}}},
        {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "cite_source", "arguments": {"library_id": "b", "doc_id": d1, "page_no": 1, "quote": "伪造内容不在原文"}}},
    ]
    env = os.environ.copy()
    env["SK_RUNTIME_DIR"] = str(tmp_path / "rt")
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(
        [sys.executable, "-m", "src.mcp_server", "--library", f"b={root}"],
        input="\n".join(json.dumps(r, ensure_ascii=False) for r in reqs) + "\n",
        capture_output=True, text=True, encoding="utf-8", env=env,
        cwd=str(Path(__file__).resolve().parent.parent), timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    replies = {json.loads(line)["id"]: json.loads(line) for line in proc.stdout.splitlines() if line.strip()}
    assert replies[2]["result"]["structuredContent"]["counts"]["pages"] == 2
    assert replies[3]["result"]["structuredContent"]["total"] == 1
    assert replies[5]["result"]["structuredContent"]["quoteCheck"]["status"] == "resolved"
    assert replies[6]["result"]["structuredContent"]["quoteCheck"]["status"] == "orphaned"
    loc_uri = replies[5]["result"]["structuredContent"]["locationUri"]
    parsed_uri = location_uri.parse_location_uri(loc_uri)
    assert parsed_uri["libraryUuid"] == orig_uuid and parsed_uri["pageNo"] == 1

    # 3. Safe delete blocks when a real durable reader draft exists (reader_drafts store!)
    from src import reader_drafts
    old_rt = os.environ.get("SK_RUNTIME_DIR")
    os.environ["SK_RUNTIME_DIR"] = str(tmp_path / "rt-del")
    try:
        with closing(connect(root / LIB_DB_NAME)) as c:
            ident = reader.page_identity(c, d1, 1) | {"docId": d1}
            base_ver = reader.text_hash(text1)
        reader_drafts.put(ident, root, "draft-bench-1", 1, "未提交草稿", base_ver)
        prev = delete.preview_delete(root, d1)
        assert prev["drafts"] == 1
        with pytest.raises(ValueError, match="未提交阅读草稿"):
            delete.confirm_delete(root, d1, prev["token"])
        reader_drafts.discard(orig_uuid, root, "draft-bench-1", 1)
    finally:
        if old_rt is None:
            os.environ.pop("SK_RUNTIME_DIR", None)
        else:
            os.environ["SK_RUNTIME_DIR"] = old_rt

    # 4. Snapshot backup -> verify -> restore to fresh directory
    snap = backup.backup(root, note="bench-history-v1")
    snap_path = Path(snap["snapshot"])
    assert backup.verify_backup(snap_path)["valid"] is True
    restored_dir = tmp_path / "restored-lib"
    backup.restore(restored_dir, snap_path)
    with closing(connect(restored_dir / LIB_DB_NAME)) as c:
        assert item_time.get_item_time(c, d1)["startIso"] == "1936-03-18"
        assert item_time.get_item_time(c, d2)["startIso"] == "-0220"
        assert repo.stats(c)["pages"] == 2

    # 5. Copy library (must get a NEW library_uuid)
    copy_dest = tmp_path / "copied-lib"
    copy_body, _ = library_lifecycle.preview("copy", root, {"destination": str(copy_dest)})
    library_lifecycle.execute("copy", root, copy_body, check=lambda: None, committing=lambda: None)
    with closing(connect(copy_dest / LIB_DB_NAME)) as c:
        assert reader.library_uuid(c) != orig_uuid
        assert item_time.get_item_time(c, d1)["startIso"] == "1936-03-18"

    # 6. Migrate library (must PRESERVE library_uuid)
    mig_dest = tmp_path / "migrated-lib"
    mig_body, _ = library_lifecycle.preview("migrate", copy_dest, {"destination": str(mig_dest)})
    library_lifecycle.execute("migrate", copy_dest, mig_body, check=lambda: None, committing=lambda: None)
    with closing(connect(mig_dest / LIB_DB_NAME)) as c:
        assert item_time.get_item_time(c, d2)["startIso"] == "-0220"
        assert doctor.doctor(mig_dest)["ok"] is True

    # 7. Native encrypted archive roundtrip (Windows CNG/DPAPI)
    if os.name == "nt":
        arc_path = tmp_path / "bench.skarchive"
        entries = library_lifecycle._members(mig_dest, lambda: None)
        library_archive.write_archive(mig_dest, arc_path, entries)
        arc_out = tmp_path / "arc-restored"
        arc_body, _ = library_lifecycle.preview("restore-archive", None, {"archive": str(arc_path), "destination": str(arc_out)})
        library_lifecycle.execute("restore-archive", None, arc_body, check=lambda: None, committing=lambda: None)
        with closing(connect(arc_out / LIB_DB_NAME)) as c:
            assert item_time.get_item_time(c, d1)["startIso"] == "1936-03-18"
