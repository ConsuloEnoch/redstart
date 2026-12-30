"""Isolated read-only coverage, candidate identity, and inbox reconciliation."""
from contextlib import closing
import json

import pytest

from src import catalogue_fields, editions
from src.archive_status import archive_status
from src.db import LIB_DB_NAME, connect, init_library


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    root = tmp_path / "library"
    with closing(init_library(root)[0]) as c, c:
        review = catalogue_fields.save_definition(c, {"name": "入库复核", "kind": "text"})
        for n, (code, archive) in enumerate([
            ("A-0001", "甲馆"), ("A-0002", "甲馆"), ("A-0001", "乙馆"), ("B-0001", "甲馆"),
            ("C-0001", "甲馆"),
        ], 1):
            meta = {"title": "同题", "identifier": code, "source_archive": archive,
                    "source_collection": "合成全宗", "doc_type": "档案" if n != 5 else "图书"}
            catalogue_fields.create_entry(c, f"request-{n}", meta, {review: "时间待核"} if n == 3 else {})
        editions.new_manual(c, 2, "版本甲", [{"text": "不应返回正文", "label": "原页一"}, {"text": "次页"}])
        editions.new_manual(c, 2, "版本乙", [{"text": "其他候选", "label": "另页"}])
        editions.new_manual(c, 4, "版本丙", [{"text": "演示", "label": "第一叶"}])
        c.execute("UPDATE page_labels SET confidence='pending' WHERE scope_key<>0 OR document_id=4")
        # Simulate an outdated cache and an unfinished edition with no actual pages.
        c.execute("UPDATE documents SET page_count=99")
        editions._new_version(c, 1, "manual", "尚无正文")
        editions._new_version(c, 2, "manual", "空版本")
    return root


def test_archive_status_scope_cursor_and_metadata(library):
    before = (library / LIB_DB_NAME).read_bytes()
    page = archive_status(library, limit=2)
    assert page["counts"] == {"all": 4, "missing": 2, "text": 2, "candidate": 1, "review": 2}
    assert page["total"] == 4 and page["more"] and page["next_after"] == 2
    first, second = page["rows"]
    assert first["pages"] == 0 and second["pages"] == 2
    assert first["archive"] == "甲馆" and first["fonds"] == "合成全宗"
    assert second["pending_labels"] == 0 and second["candidate_count"] == 1
    assert second["adopted_version_uuid"] not in second["candidate_version_uuids"]
    assert len(second["candidate_version_uuids"]) == 1
    public = json.dumps(page, ensure_ascii=False)
    assert "不应返回正文" not in public and "其他候选" not in public and str(library.name) not in public
    end = archive_status(library, limit=2, after=page["next_after"])
    assert end["total"] == 4 and end["counts"] == page["counts"]
    assert end["more"] is False and end["next_after"] is None
    assert [r["doc_id"] for r in end["rows"]] == [3, 4]
    assert end["rows"][0]["review"] == "时间待核" and end["rows"][1]["pending_labels"] == 1
    assert (library / LIB_DB_NAME).read_bytes() == before


@pytest.mark.parametrize("state, ids", [
    ("missing", [1, 3]), ("text", [2, 4]), ("candidate", [2]), ("review", [3, 4]),
])
def test_selected_state_counts_without_limiting_scope(library, state, ids):
    report = archive_status(library, state=state)
    assert [r["doc_id"] for r in report["rows"]] == ids
    assert report["total"] == len(ids) and report["counts"]["all"] == 4
    assert archive_status(library, state=state, after=ids[-1])["rows"] == []


def test_identifiers_independent_of_page_and_state(library):
    codes = ["A-0001", "B-0001", "C-0001", "A-00", "未知"]
    scoped = archive_status(library, identifiers=codes, state="text", after=3)
    assert scoped["counts"]["all"] == 3 and scoped["rows"][0]["doc_id"] == 4
    assert scoped["ambiguous"] == ["A-0001"] and scoped["not_found"] == codes[2:]
    resolved = archive_status(library, identifiers=codes, archive="乙馆")
    assert resolved["total"] == 1 and resolved["not_found"] == codes[1:]
    assert not resolved["ambiguous"] and resolved["rows"][0]["doc_id"] == 3
    empty = archive_status(library, identifiers=["不存在"])
    assert empty["total"] == 0 and not empty["rows"] and empty["not_found"] == ["不存在"]


def test_candidate_list_is_bounded_and_changes_with_adoption(library):
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        for n in range(7):
            vid = editions.new_manual(conn, 4, "稿" + str(n), [{"text": "候选资料"}])
        target = conn.execute("SELECT * FROM document_versions WHERE id=?", (vid,)).fetchone()
    before = archive_status(library, identifiers=["B-0001"])["rows"][0]
    assert before["candidate_count"] == 7 and len(before["candidate_version_uuids"]) == 5
    assert before["candidate_version_uuids"][0] == target["version_uuid"]
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        editions.adopt(conn, 4, target, before["adopted_version_uuid"])
    after = archive_status(library, identifiers=["B-0001"])["rows"][0]
    assert after["candidate_count"] == 7 and after["adopted_version_uuid"] == target["version_uuid"]
    assert target["version_uuid"] not in after["candidate_version_uuids"]
    assert after["pending_labels"] == 0


@pytest.mark.parametrize("bad", [
    {"state": "unknown"}, {"after": -1}, {"after": True}, {"after": 2**63},
    {"limit": False}, {"limit": 0}, {"limit": 101}, {"limit": 3.5},
    {"identifiers": "A-0001"}, {"identifiers": []}, {"identifiers": [1]},
    {"identifiers": ["A", "A"]}, {"identifiers": [" "]}, {"identifiers": ["\0"]},
    {"identifiers": [str(i) for i in range(101)]}, {"archive": "  "}, {"archive": 0},
])
def test_invalid_request_rejected_before_opening(tmp_path, bad):
    with pytest.raises(ValueError):
        archive_status(tmp_path / "absent", **bad)
    assert not (tmp_path / "absent").exists()


def test_stops_and_does_not_upgrade(library):
    def stop():
        raise InterruptedError("stop")
    with pytest.raises(InterruptedError):
        archive_status(library, cancel=stop)
    with closing(connect(library / LIB_DB_NAME)) as c, c:
        c.execute("DELETE FROM schema_migrations WHERE version=(SELECT MAX(version) FROM schema_migrations)")
    before = (library / LIB_DB_NAME).read_bytes()
    with pytest.raises(ValueError, match="升级"):
        archive_status(library)
    assert (library / LIB_DB_NAME).read_bytes() == before
