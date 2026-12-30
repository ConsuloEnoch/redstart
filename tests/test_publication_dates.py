"""Synthetic newspaper chronology and local, transactional CSV corrections."""
from contextlib import closing
import json
import subprocess
import sys

import pytest

from src import catalogue_fields, item_time
from src.db import LIB_DB_NAME, connect, init_library
from src.publication_dates import import_publication_dates, parse_pub_date, publication_values
from src.service_errors import ServiceError


@pytest.fixture
def lib(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    root = tmp_path / "library"
    with closing(init_library(root)[0]) as conn, conn:
        for i, (title, display) in enumerate([
            ("晨报 1912 年第10期（原編總號：００８８）", "1912-02-29"),
            ("晨报 总第9号", "1912-02"),
            ("晚报 第2期", "1912-02-28 至 1912-03-01"),
            ("晚报 1912（123456）", "1912-02-30"),
            ("原编总号 101", "1912-03-01"),
            ("晚报 第3期至第5期", "1912年3月2日"),
            ("文稿 总第1章", "1912-03-03"),
        ], 1):
            meta = dict(title=title, pub_year="1912", date_display=display, identifier=f"X{i:03}",
                        doc_type="档案" if i == 7 else "报纸")
            catalogue_fields.create_entry(conn, f"synthetic-{i}", meta, {})
        item_time.set_item_time(conn, 1, "1900-01-01")
    return root


def manifest(lib, text):
    path = lib.parent / "issues.csv"
    path.write_text(text, encoding="utf-8-sig")
    return path


def cli(lib, *extra, rc=0):
    command = [sys.executable, "-m", "src.cli", "import", str(lib), "publication-dates",
               "--manifest", str(lib.parent / "issues.csv"), *extra, "--json"]
    result = subprocess.run(command, capture_output=True, encoding="utf-8", timeout=30)
    assert result.returncode == rc, result.stderr + result.stdout
    return json.loads(result.stdout)


def test_exact_display_and_explicit_issue_markers(lib):
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        assert publication_values(conn) == {
            1: {"pub_date": "1912-02-29", "pub_date_source": "date_display",
                "issue_no": 88, "issue_source": "title"},
            2: {"issue_no": 9, "issue_source": "title"},
            3: {"issue_no": 2, "issue_source": "title"},
            5: {"pub_date": "1912-03-01", "pub_date_source": "date_display",
                "issue_no": 101, "issue_source": "title"},
        }
        assert publication_values(conn, []) == {}
        serial = catalogue_fields.save_definition(conn, {"name": "原编总号", "kind": "text"})
        catalogue_fields.set_values(conn, 3, {serial: "00034"})
        assert publication_values(conn, [3]) == {3: {"issue_no": 34, "issue_source": "原编总号"}}
        other = catalogue_fields.save_definition(conn, {"name": "原編總號", "kind": "number"})
        catalogue_fields.set_values(conn, 3, {other: "35"})
        assert publication_values(conn, [3]) == {}
        def cancel():
            raise InterruptedError()

        with pytest.raises(InterruptedError):
            publication_values(conn, check_cancel=cancel)


@pytest.mark.parametrize("raw", ["1900-02-29", "1912-02-3", "1912-01", "1912", "19120228",
                                 "1912-W01-1", "0000-01-01", "", None, False, 1912])
def test_invalid_publication_dates(raw):
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        parse_pub_date(raw)


def test_typed_values_preserve_precision_and_calendar(lib):
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        key = catalogue_fields.save_definition(conn, {"name": "pub_date", "kind": "date"})
        for did, value in enumerate(("1912-02", "1912年2月29日", "前3年2月1日", "1-1-1", "9999-12-31"), 1):
            catalogue_fields.set_values(conn, did, {key: value})
        known = publication_values(conn)
        assert {i: v["pub_date"] for i, v in known.items() if "pub_date" in v} == {
            2: "1912-02-29", 4: "0001-01-01", 5: "9999-12-31"}


def test_cli_review_commit_and_typed_lookup(lib):
    db = lib / LIB_DB_NAME
    before = db.read_bytes()
    manifest(lib, "doc_id,pub_date,issue_no\n1,1912-02-28,00077\n2,1912-03-01,\n4,,112\n")
    preview = cli(lib)
    assert preview["dry_run"] and preview["changes"] == 3 and preview["committed"] == 0
    assert preview["new_fields"] == ["pub_date", "issue_no"] and db.read_bytes() == before
    assert cli(lib, "--dry-run") == preview
    assert "error" in cli(lib, "--dry-run", "--expect-plan", preview["plan_hash"], rc=2)
    assert "error" in cli(lib, "--limit", "1", "--expect-plan", preview["plan_hash"], rc=2)
    assert db.read_bytes() == before
    assert cli(lib, "--expect-plan", preview["plan_hash"])["committed"] == 3
    assert cli(lib)["changes"] == 0
    with closing(connect(db)) as conn:
        values = publication_values(conn, [1, 2, 4])
        assert values[1] == {"pub_date": "1912-02-28", "pub_date_source": "pub_date",
                             "issue_no": 77, "issue_source": "issue_no"}
        assert values[2]["pub_date"] == "1912-03-01" and values[2]["issue_source"] == "title"
        assert values[4] == {"issue_no": 112, "issue_source": "issue_no"}
        fields = {f["name"]: f for f in catalogue_fields.definitions(conn)}
        assert fields["issue_no"]["kind"] == "number" and fields["pub_date"]["kind"] == "date"
        assert catalogue_fields.matching_ids(conn, [
            {"fieldId": fields["pub_date"]["id"], "op": "range", "min": "1912-02-29", "max": "1912-03-01"}
        ]) == {2}
        doc = conn.execute("SELECT date_display,pub_year,identifier FROM documents WHERE id=1").fetchone()
        assert tuple(doc) == ("1912-02-29", "1912", "X001")
        assert item_time.get_item_time(conn, 1)["rawText"] == "1900-01-01"


@pytest.mark.parametrize("bad", [
    "doc_id,pub_date\n1,1912-02-28\n01,1912-02-29\n",
    "doc_id,issue_no\n1,20\n80000,2\n",
    "doc_id,issue_no,uuid\n1,20,wrong\n",
    "doc_id,pub_date\n1,1912-02-28\n2,1912-02-30\n",
    "doc_id,issue_no\n1,0\n",
    "doc_id,issue_no\n1,1.5\n",
    "doc_id,issue_no\n1,\n",
    "doc_id,pub_date,pub_date\n1,1912-02-28,1912-02-29\n",
    "doc_id,issue_no,expected_pub_date\n1,2,1912-02-29\n",
    "doc_id,issue_no,title\n1,2,改题\n",
    "doc_id,issue_no\n1,2,3\n",
])
def test_refuse_invalid_mapping_before_write(lib, bad):
    with pytest.raises(ValueError):
        import_publication_dates(lib, manifest(lib, bad))
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        assert not catalogue_fields.definitions(conn)


def test_plan_requires_same_csv_target_and_expected_old_value(lib):
    path = manifest(lib, "doc_id,pub_date\n1,1912-02-28\n")
    preview = import_publication_dates(lib, path)
    manifest(lib, "doc_id,pub_date\n1,1912-02-27\n")
    with pytest.raises(ServiceError, match="重新预检"):
        import_publication_dates(lib, path, expect_plan=preview["plan_hash"])
    second = import_publication_dates(lib, path)
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        assert not catalogue_fields.definitions(conn)
        conn.execute("UPDATE documents SET title='校订题名' WHERE id=1")
    with pytest.raises(ServiceError, match="重新预检"):
        import_publication_dates(lib, path, expect_plan=second["plan_hash"])
    third = import_publication_dates(lib, path)
    import_publication_dates(lib, path, expect_plan=third["plan_hash"])
    manifest(lib, "doc_id,pub_date\n1,1912-02-29\n")
    with pytest.raises(ValueError, match="expected_pub_date"):
        import_publication_dates(lib, path)
    manifest(lib, "doc_id,pub_date,expected_pub_date\n1,1912-02-29,1912-02-28\n")
    with pytest.raises(ValueError, match="原值"):
        import_publication_dates(lib, path)
    manifest(lib, "doc_id,pub_date,expected_pub_date\n1,1912-02-29,1912-02-27\n")
    fourth = import_publication_dates(lib, path)
    assert import_publication_dates(lib, path, expect_plan=fourth["plan_hash"])["committed"] == 1
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        assert publication_values(conn, [1])[1]["pub_date"] == "1912-02-29"


def test_roll_back_all_rows_and_created_fields_on_failure(lib, monkeypatch):
    path = manifest(lib, "doc_id,pub_date\n1,1912-02-28\n2,1912-02-29\n")
    preview = import_publication_dates(lib, path)
    original = catalogue_fields.set_values

    def fail_second(conn, did, *args, **kwargs):
        if did == 2:
            raise ValueError("synthetic failure")
        return original(conn, did, *args, **kwargs)

    monkeypatch.setattr(catalogue_fields, "set_values", fail_second)
    with pytest.raises(ValueError, match="synthetic failure"):
        import_publication_dates(lib, path, expect_plan=preview["plan_hash"])
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        assert not catalogue_fields.definitions(conn)
        assert not conn.execute("SELECT * FROM catalogue_values").fetchall()


def test_incompatible_existing_field_is_preserved(lib):
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        field = catalogue_fields.save_definition(conn, {"name": "pub_date", "kind": "text"})
        catalogue_fields.set_values(conn, 3, {field: "旧字段"})
        assert "pub_date" not in publication_values(conn, [3])[3]
    with pytest.raises(ValueError, match="自定义字段"):
        import_publication_dates(lib, manifest(lib, "doc_id,pub_date\n3,1912-02-28\n"))
