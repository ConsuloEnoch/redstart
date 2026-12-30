"""Tests for CJK compat normalization, marker-based text paging, bulk corpus
ingestion, batch metadata updates, CLI search filter forwarding, MCP newspaper
citations, SQL json_each scaling, and large-library staging tempdirs.
"""
from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from src import (
    bulk_ingest,
    catalogue_fields,
    cite,
    doctor,
    edition_scope,
    editions,
    item_time,
    mcp_server,
    reader,
    repo,
    search,
    search_expression,
    textnorm,
    vector_search,
)
from src.db import LIB_DB_NAME, connect, ensure_performance_indexes, init_library
from src.ingest import split_text_pages, split_text_pages_with_markers
from src.snapshot_verify import verify_backup
from src.backup import backup

PY = sys.executable


def _run_sk(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [PY, "-m", "src.cli", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(Path(__file__).resolve().parent.parent),
    )


# 1. CJK Compatibility Ideographs normalization & length invariance


def test_cjk_compatibility_ideographs_normalize_1to1():
    samples = [
        ("裏", "里"),       # U+F9E7 -> 裏 -> 里
        ("郎", "郎"),       # U+F92C -> 郎
        ("滇", "滇"),       # U+2F90C -> 滇
        ("精", "精"),       # U+FA1D -> 精
        ("諸", "诸"),       # U+FA22 -> 諸 -> 诸
        ("館", "馆"),       # U+FA2C -> 館 -> 馆
        ("陸", "陆"),       # U+F9D3 -> 陸 -> 陆
        ("社", "社"),       # U+FA4C -> 社
        ("令", "令"),       # U+F9A8 -> 令
        ("虧", "亏"),       # U+2F9B5 -> 虧 -> 亏
    ]
    for raw, expected in samples:
        got = textnorm.normalize(raw)
        assert got == expected, f"{raw!r} -> {got!r} != {expected!r}"
        assert len(got) == len(raw)

    sentence = "本館精印諸書，侍郎在裏面查看滇省陸運社令。"
    norm = textnorm.normalize(sentence)
    assert len(norm) == len(sentence)
    assert "本馆精印" in norm
    assert "侍郎" in norm
    assert "里面" in norm
    assert "滇省" in norm
    assert "陆运" in norm
    assert "社令" in norm
    ranges = textnorm.find_ranges(sentence, ["本馆", "侍郎", "滇省"])
    assert len(ranges) == 3
    for a, b in ranges:
        assert 0 <= a < b <= len(sentence)


# 2. Configurable text page-marker splitting


def test_split_text_pages_with_markers_preserves_default_and_handles_markers():
    # Default unchanged
    assert split_text_pages("a\fb\fc") == ["a", "b", "c"]
    assert split_text_pages_with_markers("a\fb\fc") == [("a", None), ("b", None), ("c", None)]

    raw = (
        "# 1915 - 106 - 4915156\n\n"
        "Page 1\n\n第一版正文含意外換頁\x0c不拆頁。\n\n"
        "Page 2\n\n第二版正文。\n\n"
        "Page 4\n\n跳過第三版的第四版正文。\n"
    )
    pages = split_text_pages_with_markers(
        raw,
        page_marker_regex=r"^\s*Page\s+(\d+)\s*$",
        page_label_template="第{1}版",
        drop_preamble=True,
    )
    assert len(pages) == 3
    assert pages[0][1] == "第1版"
    assert "\x0c" in pages[0][0]
    assert pages[1][1] == "第2版"
    assert pages[2][1] == "第4版"
    assert "跳過第三版" in pages[2][0]

    # Without drop_preamble, non-empty preamble is kept as page 1 with None label
    kept = split_text_pages_with_markers(
        raw,
        page_marker_regex=r"^\s*Page\s+(\d+)\s*$",
        drop_preamble=False,
    )
    assert len(kept) == 4
    assert kept[0][1] is None
    assert "# 1915" in kept[0][0]
    assert kept[3][1] == "4"


# 3. Bulk corpus ingest (ZIP & directory), recipe rules, custom fields, item_time, resume, dry-run


def _make_sample_corpus_zip(zip_path: Path) -> Path:
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("corpus/README.md", "# Sample corpus\n")
        zf.writestr(
            "corpus/txt/1880-1-4902399.txt",
            "# 1880 - 1 - 4902399\n\nPage 1\n\n[精印琴條] 本館在上海出售。\n\nPage 2\n\n江蘇巡撫奏報鐵路工程。\n",
        )
        zf.writestr(
            "corpus/txt/1938 March to December Version 2-91 3.1-4980001 HONG KONG.txt",
            "# 1938 HK\n\nPage 1\n\n香港版抗戰社論，論滇緬公路運輸。\n\nPage 3\n\n金融市況。\n",
        )
        zf.writestr(
            "corpus/txt/1948-9-590-4961263.txt",
            "# 1948-9 - 590 - 4961263\n\nPage 1\n\n滬杭甬路全線打通，蘇州河北肅清。\n",
        )
    return zip_path


def _sample_recipe(path: Path) -> Path:
    path.write_text(
        r"""
include_glob = "*.txt"
page_marker_regex = '^\s*Page\s+(\d+)\s*$'
page_label_template = "第{1}版"
drop_preamble = true

[defaults]
doc_type = "报纸"
publisher = "申报馆"
pub_place = "上海"
source_archive = "申报"
tags = ["申报"]

[[custom_fields]]
name = "版别"
kind = "choice"
options = ["上海版", "汉口版", "香港版"]

[[custom_fields]]
name = "原始编号"
kind = "number"

[[rules]]
name = "hk_1938"
regex = '^(?P<pub_year>\d{4})\s+March to December Version 2-(?P<seq>\d+)\s+(?P<month>\d+)\.(?P<day>\d+)-(?P<identifier>\d+)\s+HONG KONG\.txt$'
title = "申报 {pub_year}年香港版第{seq}期（{month}月{day}日）"
pub_year = "{pub_year}"
pub_place = "香港"
date_display = "{pub_year}-{month:0>2}-{day:0>2}"
identifier = "{identifier}"
item_time = "{pub_year}-{month:0>2}-{day:0>2}"
tags = ["香港版"]
[rules.custom_fields]
"版别" = "香港版"
"原始编号" = "{identifier}"

[[rules]]
name = "span_1948_1949"
regex = '^1948-9-(?P<seq>\d+)-(?P<identifier>\d+)\.txt$'
title = "申报 1948–1949年第{seq}期（{identifier}）"
pub_year = "1948"
date_display = "1948–1949"
identifier = "{identifier}"
item_time = "1948–1949"
[rules.custom_fields]
"版别" = "上海版"
"原始编号" = "{identifier}"

[[rules]]
name = "standard"
regex = '^(?P<pub_year>\d{4})-(?P<seq>\d+)-(?P<identifier>\d+)\.txt$'
title = "申报 {pub_year}年第{seq}期（{identifier}）"
pub_year = "{pub_year}"
date_display = "{pub_year}"
identifier = "{identifier}"
item_time = "{pub_year}"
[rules.custom_fields]
"版别" = "上海版"
"原始编号" = "{identifier}"

[[enrich]]
field = "pub_year"
min = 1880
max = 1911
add_tags = ["晚清"]

[[enrich]]
field = "pub_year"
min = 1937
max = 1945
add_tags = ["抗战时期"]
""",
        encoding="utf-8",
    )
    return path


def test_bulk_ingest_zip_dry_run_ingest_resume_and_query(tmp_path):
    lib = tmp_path / "shenbao_test"
    conn, _ = init_library(lib)
    conn.close()

    zpath = _make_sample_corpus_zip(tmp_path / "corpus.zip")
    recipe = _sample_recipe(tmp_path / "recipe.toml")

    # Preflight via CLI
    pf = _run_sk("import", str(lib), "preflight", "--path", str(zpath), "--include-glob", "*.txt", "--json")
    assert pf.returncode == 0, pf.stderr + pf.stdout
    pf_data = json.loads(pf.stdout)
    assert pf_data["sourceKind"] == "zip"
    assert pf_data["totalFiles"] == 3
    assert pf_data["excludedCount"] == 1  # README.md excluded by include_glob

    # Dry-run via CLI
    dr = _run_sk("import", str(lib), "bulk", "--source", str(zpath), "--recipe", str(recipe), "--dry-run", "--json")
    assert dr.returncode == 0, dr.stderr + dr.stdout
    dr_data = json.loads(dr.stdout)
    assert dr_data["dry_run"] is True
    assert dr_data["new_files"] == 3
    assert dr_data["estimated_pages"] == 5
    assert dr_data["unmatched_count"] == 0
    assert dr_data["validation_errors"] == []

    # Actual ingest via CLI (workers=1 for fast unit test)
    run = _run_sk("import", str(lib), "bulk", "--source", str(zpath), "--recipe", str(recipe), "--workers", "1", "--json")
    assert run.returncode == 0, run.stderr + run.stdout
    res = json.loads(run.stdout)
    assert res["status"] == "done"
    assert res["docs_inserted"] == 3
    assert res["pages_inserted"] == 5
    assert res["skipped_dup"] == 0
    assert res["failed_count"] == 0

    # Idempotent resume: re-running skips all 3 duplicates
    res2 = bulk_ingest.bulk_ingest(lib, zpath, recipe_path=recipe, workers=1)
    assert res2["docs_inserted"] == 0
    assert res2["skipped_dup"] == 3

    # Deep doctor passes 100% (SQLite integrity, FTS5 consistency, SHA-256 of storage files)
    doc_rep = doctor.doctor(lib, quick=False)
    assert doc_rep["ok"] is True, doc_rep["errors"]
    assert doc_rep["checks"]["fts_consistent"] is True
    assert doc_rep["checks"]["counts"]["documents"] == 3
    assert doc_rep["checks"]["counts"]["pages"] == 5
    assert doc_rep["checks"]["missing_storage"] == []
    assert doc_rep["checks"]["mismatched_storage"] == []

    # CJK compatibility ideographs searchable via simplified Chinese!
    hits_guan = search.search(lib, "精印 AND 本馆")
    assert len(hits_guan) == 1
    assert hits_guan[0]["page_label"] == "第1版"

    hits_dian = search.search(lib, "滇缅公路")
    assert len(hits_dian) == 1
    assert hits_dian[0]["page_no"] == 1

    # Skipped page numbering preserved in page_labels (Page 3 -> scan page 2, label 第3版)
    hits_fin = search.search(lib, "金融市况")
    assert len(hits_fin) == 1
    assert hits_fin[0]["page_no"] == 2
    assert hits_fin[0]["page_label"] == "第3版"

    # CLI advanced search combining --pub-place / --pub-year with --item-time-from & --sort!
    adv = _run_sk(
        "search", str(lib), "滇缅",
        "--pub-place", "香港",
        "--pub-year", "1938",
        "--item-time-from", "1938-03-01",
        "--item-time-to", "1938-03-31",
        "--sort", "itemTime",
        "--json",
    )
    assert adv.returncode == 0, adv.stderr + adv.stdout
    adv_data = json.loads(adv.stdout)
    assert adv_data["total"] == 1
    assert adv_data["rows"][0]["place"] == "香港"
    assert adv_data["rows"][0]["itemTime"]["startIso"] == "1938-03-01"

    # Combining --pub-place 上海 excludes the 香港版 hit (proving old field flag wasn't dropped!)
    adv_miss = _run_sk(
        "search", str(lib), "滇缅",
        "--pub-place", "上海",
        "--item-time-from", "1938-01-01",
        "--json",
    )
    assert adv_miss.returncode == 0
    assert json.loads(adv_miss.stdout)["total"] == 0

    # Custom field filter + enrich tags verified
    with connect(lib / LIB_DB_NAME) as conn:
        fields = {f["name"]: f for f in catalogue_fields.definitions(conn)}
        assert "版别" in fields and "原始编号" in fields
        hk_opt = next(o["id"] for o in fields["版别"]["options"] if o["name"] == "香港版")
        matched_ids = catalogue_fields.matching_ids(conn, [{"fieldId": fields["版别"]["id"], "op": "eq", "value": hk_opt}])
        assert len(matched_ids) == 1
        hk_id = next(iter(matched_ids))
        tags = [r["name"] for r in repo.list_tags(conn, hk_id)]
        assert "申报" in tags and "香港版" in tags and "抗战时期" in tags

        # Reader + edition_history work seamlessly on bulk-ingested docs
        ident = reader.identity(conn, hk_id)
        assert ident["total"] == 2
        assert len(ident["pages"][0]["sourceRefs"]) == 1

    # MCP citation parity: newspaper cites as [N], matching src/cite.py
    with connect(lib / LIB_DB_NAME) as conn:
        cli_cit = cite.citation(lib, hk_id, 2, style="gb")
        mcp_cit = mcp_server._format_citation_ro(conn, lib, hk_id, 2, "gb")
    assert "[N]" in cli_cit
    assert cli_cit == mcp_cit
    assert "第3版" in mcp_cit
    assert "第 第3版 页" not in mcp_cit

    # Bulk metadata update via CLI meta-batch
    patch_file = tmp_path / "patch.jsonl"
    patch_file.write_text(
        json.dumps({"identifier": "4902399", "author": "点石斋主", "tags": ["点石斋"]}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    mb = _run_sk("import", str(lib), "meta-batch", "--manifest", str(patch_file), "--json")
    assert mb.returncode == 0, mb.stderr + mb.stdout
    mb_data = json.loads(mb.stdout)
    assert mb_data["updated"] == 1
    with connect(lib / LIB_DB_NAME) as conn:
        row = conn.execute("SELECT id, author FROM documents WHERE identifier='4902399'").fetchone()
        assert row["author"] == "点石斋主"
        assert "点石斋" in [r["name"] for r in repo.list_tags(conn, row["id"])]


def test_classical_chinese_cross_boundary_recall_without_false_positives(tmp_path):
    lib = tmp_path / "classical_lib"
    conn, _ = init_library(lib)
    src_dir = tmp_path / "texts"
    src_dir.mkdir()
    (src_dir / "doc1.txt").write_text(
        "Page 1\n\n點石齋主美查啓，精印琴條出售。海關稅則與選錄京報。\n",
        encoding="utf-8",
    )
    (src_dir / "doc2.txt").write_text(
        "Page 1\n\n此處只有點石二字，後文另有石齋二字，但非連寫。\n",
        encoding="utf-8",
    )
    conn.close()
    res = bulk_ingest.bulk_ingest(
        lib, src_dir, page_marker_regex=r"^\s*Page\s+(\d+)\s*$", drop_preamble=True, workers=1
    )
    assert res["docs_inserted"] == 2

    # All cross-boundary classical queries match doc1 only!
    for q in ("点石斋", "精印", "琴条", "关税", "京报"):
        hits = search.search(lib, q)
        assert len(hits) == 1, f"query={q!r} got {len(hits)}"
        assert hits[0]["title"] == "doc1"


def test_bulk_ingest_multiprocess_and_backup_verify(tmp_path):
    lib = tmp_path / "mp_lib"
    conn, _ = init_library(lib)
    conn.close()
    src_dir = tmp_path / "src_dir"
    src_dir.mkdir()
    for i in range(6):
        (src_dir / f"1900-{i+1}-{4900000+i}.txt").write_text(
            f"# 1900 - {i+1}\n\nPage 1\n\n光緒二十六年新聞第{i+1}條，本館報導。\n",
            encoding="utf-8",
        )
    res = bulk_ingest.bulk_ingest(
        lib,
        src_dir,
        page_marker_regex=r"^\s*Page\s+(\d+)\s*$",
        page_label_template="第{1}版",
        drop_preamble=True,
        workers=2,
        batch_docs=2,
    )
    assert res["docs_inserted"] == 6
    assert res["pages_inserted"] == 6
    assert res["failed_count"] == 0

    # Verify backup & verify_backup with SK_TEMP_DIR staging override
    snap = backup(lib, note="bulk test")
    assert snap["verified"] is True
    v = verify_backup(snap["snapshot"])
    assert v["valid"] is True
    assert doctor.doctor(lib, quick=False)["ok"] is True


def test_cli_reader_and_mark_parity_routes(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    lib = tmp_path / "reader_mark_lib"
    conn, _ = init_library(lib)
    conn.close()
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "issue1.txt").write_text("Page 1\n\n江南製造局開辦情形與本館評論。\n", encoding="utf-8")
    res = bulk_ingest.bulk_ingest(
        lib, src_dir, page_marker_regex=r"^\s*Page\s+(\d+)\s*$", page_label_template="第{1}版", drop_preamble=True, workers=1
    )
    assert res["docs_inserted"] == 1

    # reader read
    r_read = _run_sk("reader", str(lib), "read", "--payload-json", json.dumps({"docId": 1, "pageNo": 1}), "--json")
    assert r_read.returncode == 0, r_read.stderr + r_read.stdout
    page_data = json.loads(r_read.stdout)
    joined_text = "".join(seg["text"] for seg in page_data["segments"])
    assert "江南製造局" in joined_text
    assert page_data["label"] == "第1版"

    # reader drafts, sources & outline (supporting both camelCase and snake_case)
    r_drafts = _run_sk("reader", str(lib), "drafts", "--payload-json", json.dumps({"docId": 1}), "--json")
    assert r_drafts.returncode == 0, r_drafts.stderr + r_drafts.stdout
    r_sources = _run_sk("reader", str(lib), "sources", "--payload-json", json.dumps({"docId": 1}), "--json")
    assert r_sources.returncode == 0, r_sources.stderr + r_sources.stdout
    r_outline = _run_sk("reader", str(lib), "outline", "--payload-json", json.dumps({"docId": 1}), "--json")
    assert r_outline.returncode == 0, r_outline.stderr + r_outline.stdout

    # mark upsert -> list -> remove
    pos = joined_text.index("江南製造局")
    upsert_payload = {
        "docId": 1,
        "pageNo": 1,
        "annotation": {
            "textVersion": page_data["textVersion"],
            "kind": "highlight",
            "ranges": [{"start": pos, "end": pos + 5}],
            "exact": "江南製造局",
            "note": "测试批注",
        },
    }
    m_up = _run_sk("mark", str(lib), "upsert", "--payload-json", json.dumps(upsert_payload, ensure_ascii=False), "--json")
    assert m_up.returncode == 0, m_up.stderr + m_up.stdout
    up_data = json.loads(m_up.stdout)
    assert up_data["saved"] is True
    ann_id = up_data["row"]["id"]

    m_ls = _run_sk("mark", str(lib), "list", "--payload-json", json.dumps({"docId": 1, "pageNo": 1}), "--json")
    assert m_ls.returncode == 0, m_ls.stderr + m_ls.stdout
    ls_data = json.loads(m_ls.stdout)
    assert any(a["id"] == ann_id for a in ls_data["rows"])

    m_rm = _run_sk(
        "mark", str(lib), "remove", "--payload-json",
        json.dumps({"docId": 1, "pageNo": 1, "id": ann_id, "expectedVersion": page_data["textVersion"]}),
        "--json",
    )
    assert m_rm.returncode == 0, m_rm.stderr + m_rm.stdout
    m_ls2 = _run_sk("mark", str(lib), "list", "--payload-json", json.dumps({"docId": 1, "pageNo": 1}), "--json")
    assert json.loads(m_ls2.stdout)["rows"] == []


def test_covering_indexes_flat_adopted_scope_and_large_in_scaling(tmp_path):
    lib = tmp_path / "scale_scope_lib"
    conn, _ = init_library(lib)
    ensure_performance_indexes(conn)
    idx_names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert "idx_pages_meta" in idx_names and "idx_pages_id_doc" in idx_names

    # Create a doc with adopted original edition + unadopted manual edition
    conn.close()
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "docA.txt").write_text("Page 1\n\n原版正文含江南製造局。\n", encoding="utf-8")
    bulk_ingest.bulk_ingest(lib, src_dir, page_marker_regex=r"^\s*Page\s+(\d+)\s*$", drop_preamble=True, workers=1)

    with connect(lib / LIB_DB_NAME) as conn:
        with conn:
            editions.new_manual(conn, 1, "未采用校勘稿", [{"text": "未采用版本特有词条甲乙丙", "label": "稿1"}])
        # Non-adopted edition must NOT leak into stats, search_grouped, or search_total
        st = repo.stats(conn)
        assert st["documents"] == 1 and st["pages"] == 1
        assert search.search_total(lib, "未采用版本特有词条甲乙丙") == 0
        rows_none, total_none = search.search_grouped(lib, "未采用版本特有词条甲乙丙")
        assert rows_none == [] and total_none == 0
        assert search.search_total(lib, "江南制造局") == 1

        # json_each handles > 1000 doc_ids without hitting SQLITE_MAX_VARIABLE_NUMBER
        huge_ids = list(range(1, 1505))
        grouped_rows, grouped_total = search.search_grouped(lib, "江南制造局", doc_ids=huge_ids)
        assert grouped_total == 1 and len(grouped_rows) == 1 and grouped_rows[0]["doc_id"] == 1
        assert search.search_total(lib, "江南制造局", doc_ids=huge_ids) == 1

        # Query expression compound CJK bigram branch stays backward compatible with legacy un-bigrammed rows
        fts_expr = search_expression.compile_expression("江南制造局")
        assert search_expression.literal_filter("江南制造局") is not None
        assert "江南" in fts_expr and "南制" in fts_expr


def test_vector_coverage_large_library_fast_path_and_staging_parent(tmp_path, monkeypatch):
    lib = tmp_path / "fast_vec_lib"
    conn, _ = init_library(lib)
    conn.close()
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    for i in range(4):
        (src_dir / f"d{i}.txt").write_text(f"Page 1\n\n测试正文第{i}篇。\n", encoding="utf-8")
    bulk_ingest.bulk_ingest(lib, src_dir, page_marker_regex=r"^\s*Page\s+(\d+)\s*$", drop_preamble=True, workers=1)

    # Lower cap to trigger fast path on 4-doc unindexed library
    monkeypatch.setattr(vector_search, "MAX_EMBED_ACTION_IDS", 2)
    status = vector_search.inspect_vector_status(lib)
    cov = status["coverage"]
    assert status["state"] == "no_index"
    assert cov["totalDocs"] == 4
    assert cov["eligiblePages"] == 4
    assert cov["uncoveredDocs"] == 4
    assert len(cov["embedCandidateIds"]) == 2
    assert cov["embedCandidatesTruncated"] is True

    # Test staging directory selection with SK_TEMP_DIR and fallback
    custom_tmp = tmp_path / "custom_staging"
    custom_tmp.mkdir()
    monkeypatch.setenv("SK_TEMP_DIR", str(custom_tmp))
    picked = doctor._pick_staging_parent(1024, fallback_parent=tmp_path)
    assert picked == custom_tmp

    # When required_bytes exceeds every drive's free space, returns None gracefully
    monkeypatch.delenv("SK_TEMP_DIR", raising=False)
    assert doctor._pick_staging_parent(10**18, fallback_parent=tmp_path) is None

    # Large-DB quick doctor uses pages_fts_docsize + index-covered pages FK check + verified_dirs cache
    monkeypatch.setattr(doctor, "_LARGE_DB_QUICK_THRESHOLD_BYTES", 1)
    qrep = doctor.doctor(lib, quick=True)
    assert qrep["ok"] is True, qrep["errors"]
    assert qrep["checks"]["integrity"] == "skipped_large_db"
    assert qrep["checks"]["foreign_key_violations"] == 0
    assert qrep["checks"]["counts"]["fts"] == 4
    assert "full_btree_quick_check" in qrep["not_checked"]
    assert "full_table_fk_scan" in qrep["not_checked"]
    assert qrep["checks"]["missing_storage"] == []
    assert qrep["checks"]["orphan_storage"] == []
