"""Stage 2 tests: per-document item time parsing, persistence, locking, query, vector filter, CLI."""
from __future__ import annotations

from argparse import Namespace
from contextlib import closing
import json
import shutil

import pytest

from gui import catalogue_admin, catalogue_query, catalogue_service
from gui.desktop_service import DesktopService
from gui.tasks import TaskManager
from src import cite, editions, item_time, repo, vector_search
from src.cli import cmd_doctime
from src.db import LIB_DB_NAME, MIGRATIONS_DIR, connect, init_library, run_migrations


@pytest.mark.parametrize(
    ("raw", "cal", "prec", "s_iso", "e_iso"),
    [
        ("1936", "gregorian", "year", "1936", "1936"),
        ("一九三六年", "gregorian", "year", "1936", "1936"),
        ("1936-03", "gregorian", "month", "1936-03", "1936-03"),
        ("1936-03-18", "gregorian", "day", "1936-03-18", "1936-03-18"),
        ("1936-02-29", "gregorian", "day", "1936-02-29", "1936-02-29"),
        ("公元前221年", "gregorian", "year", "-0220", "-0220"),
        ("221 BCE", "gregorian", "year", "-0220", "-0220"),
        ("公元前1年", "gregorian", "year", "0000", "0000"),
        ("公元前221年至公元前206年", "gregorian", "range", "-0220", "-0205"),
        ("康熙元年", "unspecified", "year", "1662", "1662"),
        ("乾隆六十年", "unspecified", "year", "1795", "1795"),
        ("清光绪二十年", "unspecified", "year", "1894", "1894"),
        ("民国二十五年", "unspecified", "year", "1936", "1936"),
        ("民国一百一十五年", "unspecified", "year", "2026", "2026"),
        ("公历民国二十五年三月十八日", "gregorian", "day", "1936-03-18", "1936-03-18"),
        ("农历民国二十五年三月初八", "lunar", "year", "1936", "1936"),
        ("光绪二十年五月十二日", "unspecified", "year", "1894", "1894"),
        ("公历1936年农历三月", "unspecified", "year", "1936", "1936"),
        ("1936–1938", "gregorian", "range", "1936", "1938"),
        ("1936-1938", "gregorian", "range", "1936", "1938"),
        ("1936-03 至 1937-05", "gregorian", "range", "1936-03", "1937-05"),
        ("1936-03-01 至 1936-03-18", "gregorian", "range", "1936-03-01", "1936-03-18"),
        ("民国二十五年至二十七年", "unspecified", "range", "1936", "1938"),
    ],
)
def test_parse_item_time_valid_cases(raw, cal, prec, s_iso, e_iso):
    parsed = item_time.parse_item_time(raw)
    assert parsed.raw_text == raw
    assert parsed.calendar == cal
    assert parsed.precision == prec
    assert parsed.start_iso == s_iso
    assert parsed.end_iso == e_iso
    assert parsed.start_day <= parsed.end_day


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "清末",
        "民国初年",
        "约1930年前后",
        "十九世纪中叶",
        "不详",
        "光绪三十五年",
        "1900-02-29",
        "1947-02-29",
        "1936-13-01",
        "1938–1936",
        "1936-05 至 1936-03",
        "公元0年",
    ],
)
def test_parse_item_time_rejects_vague_invalid_and_inverted(raw):
    with pytest.raises(ValueError):
        item_time.parse_item_time(raw)


def test_schema_16_to_17_upgrade_and_item_time_isolation(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for path in MIGRATIONS_DIR.glob("*.sql"):
        if int(path.name[:3]) <= 16:
            shutil.copy2(path, scripts / path.name)
    root = tmp_path / "lib"
    root.mkdir()
    db = root / LIB_DB_NAME
    with closing(connect(db)) as conn:
        run_migrations(conn, scripts)
        with conn:
            doc_id = repo.create_document(conn, "沪宁档案")
            repo.apply_meta(conn, doc_id, {"pub_year": "1985", "date_display": ""}, "manual")
        assert run_migrations(conn) == [17, 18, 19]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

    # Set, update, verify independent of pub_year/date_display, survive edition switch, clear.
    with closing(connect(db)) as conn:
        rev0 = conn.execute("SELECT delete_revision FROM documents WHERE id=?", (doc_id,)).fetchone()[0]
        with conn:
            saved = item_time.set_item_time(conn, doc_id, "公历民国二十五年三月十八日")
        rev1 = conn.execute("SELECT delete_revision FROM documents WHERE id=?", (doc_id,)).fetchone()[0]
        assert saved["startIso"] == "1936-03-18" and saved["calendar"] == "gregorian"
        assert rev1 > rev0

        # CSL JSON still uses pub_year (1985), never overridden by item time.
        doc_row = repo.get_document(conn, doc_id)
        assert doc_row["date_display"] == ""
        csl = cite.csl_json_entry(root, doc_id)
        assert csl["issued"] == {"date-parts": [[1985]]}

        # Creating and adopting another edition does not alter item time.
        with conn:
            v_id = editions.new_manual(conn, doc_id, "手录稿", [{"text": "正文", "label": "1"}])
            target = conn.execute("SELECT * FROM document_versions WHERE id=?", (v_id,)).fetchone()
            old_adopted = conn.execute("SELECT version_uuid FROM document_versions WHERE document_id=? AND is_adopted=1", (doc_id,)).fetchone()
            editions.adopt(conn, doc_id, target, old_adopted[0] if old_adopted else None)
        assert item_time.get_item_time(conn, doc_id)["rawText"] == "公历民国二十五年三月十八日"

        # Update replaces old value atomically; reader summary exposes it.
        with conn:
            updated = item_time.set_item_time(conn, doc_id, "1937–1939")
        assert updated["startIso"] == "1937" and updated["endIso"] == "1939"
        summary = catalogue_service.reader_document_summary(conn, doc_id)
        assert summary["itemTime"]["rawText"] == "1937–1939"

        # Clear deletes row cleanly and bumps delete_revision.
        rev2 = conn.execute("SELECT delete_revision FROM documents WHERE id=?", (doc_id,)).fetchone()[0]
        with conn:
            item_time.clear_item_time(conn, doc_id)
        rev3 = conn.execute("SELECT delete_revision FROM documents WHERE id=?", (doc_id,)).fetchone()[0]
        assert rev3 > rev2
        assert item_time.get_item_time(conn, doc_id) is None

    # Reopen persists cleared state.
    with closing(connect(db)) as conn:
        assert item_time.get_item_time(conn, doc_id) is None


def test_catalogue_admin_optimistic_lock_query_sort_and_vector_filter(tmp_path):
    root = tmp_path / "lib"
    conn, _ = init_library(root)
    conn.close()
    tasks = TaskManager()
    service = DesktopService(tasks)
    opened = service.open(str(root))
    gen = opened["generation"]
    d1 = catalogue_admin.action(service, gen, "create", {
        "requestId": "req-item-time-1",
        "metadata": {"title": "秦代简牍"},
        "itemTime": "公元前221年",
    })
    d2 = catalogue_admin.action(service, gen, "create", {
        "requestId": "req-item-time-2",
        "metadata": {"title": "民国铁路档"},
        "itemTime": "1936-03-18",
    })
    d3 = catalogue_admin.action(service, gen, "create", {
        "requestId": "req-item-time-3",
        "metadata": {"title": "未标时间卷"},
    })

    rec2 = catalogue_admin.action(service, gen, "read", {"id": d2["id"]})
    assert rec2["itemTime"]["startIso"] == "1936-03-18"
    old_ver = rec2["version"]

    # Update item time -> version changes; stale version rejected.
    rec2_new = catalogue_admin.action(service, gen, "edit", {
        "id": d2["id"],
        "uuid": rec2["uuid"],
        "expected": old_ver,
        "metadata": rec2["metadata"],
        "itemTime": "1936-05",
    })
    assert rec2_new["itemTime"]["startIso"] == "1936-05"
    assert rec2_new["version"] != old_ver
    with pytest.raises(ValueError, match="其他操作更新"):
        catalogue_admin.action(service, gen, "edit", {
            "id": d2["id"],
            "uuid": rec2["uuid"],
            "expected": old_ver,
            "metadata": rec2["metadata"],
            "itemTime": "1937",
        })

    with closing(connect(root / LIB_DB_NAME)) as c:
        asc = catalogue_query.execute(c, {}, sort="itemTime", descending=False)
        assert [r["id"] for r in asc["rows"]] == [d1["id"], d2["id"], d3["id"]]
        desc = catalogue_query.execute(c, {}, sort="itemTime", descending=True)
        # Unannotated doc stays LAST in both ascending and descending sort.
        assert [r["id"] for r in desc["rows"]] == [d2["id"], d1["id"], d3["id"]]

        filtered = catalogue_query.execute(c, {"itemTimeFrom": "公元前225年", "itemTimeTo": "公元前210年"})
        assert [r["id"] for r in filtered["rows"]] == [d1["id"]]

        norm, _ = vector_search.validate_filters({"itemTimeFrom": "1936-05-01", "itemTimeTo": "1936-05-31"})
        assert vector_search.resolve_filtered_doc_ids(c, norm, None) == [d2["id"]]
        with pytest.raises(vector_search.VectorSearchError):
            vector_search.validate_filters({"itemTimeFrom": "1940", "itemTimeTo": "1930"})
        with pytest.raises(vector_search.VectorSearchError):
            vector_search.validate_filters({"itemTimeFrom": "清末"})


def test_cli_doctime_json_roundtrip(tmp_path, capsys):
    root = tmp_path / "cli-lib"
    conn, _ = init_library(root)
    with closing(conn), conn:
        doc_id = repo.create_document(conn, "命令行条目")

    cmd_doctime(Namespace(library=str(root), action="set", doc_id=doc_id, value="1936-03-18", json=True))
    out = json.loads(capsys.readouterr().out)
    assert out["item_time"]["startIso"] == "1936-03-18"

    cmd_doctime(Namespace(library=str(root), action="get", doc_id=doc_id, value=None, json=True))
    out = json.loads(capsys.readouterr().out)
    assert out["item_time"]["rawText"] == "1936-03-18"

    with pytest.raises(SystemExit) as ei:
        cmd_doctime(Namespace(library=str(root), action="set", doc_id=doc_id, value="清末", json=True))
    assert ei.value.code == 2
    assert "error" in json.loads(capsys.readouterr().out)

    cmd_doctime(Namespace(library=str(root), action="clear", doc_id=doc_id, value=None, json=True))
    out = json.loads(capsys.readouterr().out)
    assert out["item_time"] is None
