"""Isolated archive registration, replay, and supplemental-text acceptance."""
from contextlib import closing
import json
import os
import subprocess
import sys

from openpyxl import Workbook
import pytest

from src import archive_catalogue, archive_import, catalogue_fields, editions, item_time
from src.archive_import import import_archives
from src.db import LIB_DB_NAME, connect, init_library
from src.search import search_total


@pytest.fixture
def lib(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    root = tmp_path / "library"
    init_library(root)[0].close()
    return root


def source(tmp_path, code="A01-C02-0010-0001", body="", **options):
    folder = tmp_path / "batch" / "archives"
    folder.mkdir(parents=True, exist_ok=True)
    header = dict(archive_id=code, fonds="-".join(code.split("-")[:2]), title="合成同题",
                  extent="17", date="19520200-19520304", date_raw="原记", date_tc="否",
                  sender="合成责任方", recipient="收文单位", notes="质检噪声",
                  status="部分摘抄" if body else "仅编目", sources="甲.pdf (P4-P5)")
    header.update(options)
    lines = "\n".join(f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in header.items())
    text = f"---\n{lines}\n---\n# {code} 合成同题\n\n- **摘抄状态**：{header['status']}\n"
    if body:
        text += f"\n---\n\n{body}\n"
    path = folder / f"{code}_同题.md"
    path.write_text(text, encoding="utf-8-sig")
    return path


def cli(lib, action, src, *args):
    cp = subprocess.run([sys.executable, "-m", "src.cli", "import", str(lib), action, "--source",
                         str(src), *args, "--json"], capture_output=True, encoding="utf8", timeout=60,
                        env={**os.environ, "PYTHONUTF8": "1"})
    return cp.returncode, json.loads(cp.stdout)


def test_register_catalogue_dates_and_pages(lib, tmp_path):
    original = source(tmp_path)
    folder = original.parent.parent
    source(tmp_path, "A01-C02-0010-0002", "河道工人\n<!-- source: 甲.pdf#p5 -->\n工程建设",
           date="19530229", sources="乙.pdf (P7)；甲.pdf (P4-P5)")
    source(tmp_path, "B02-011-0042-0003", "**时间不明", title="", date="19540400",
           status="仅编目", autofill="时间(题名提取)")
    source(tmp_path, "B02-011-0042-0004", date="19550331-19550228")
    source(tmp_path, "B02-011-0042-0005", date="tc19530000", date_tc="是")
    raw = folder / "raw_by_pdf"
    raw.mkdir()
    (raw / "甲.md").write_text("<!-- source: 甲.pdf#p4 -->\n河道工人\n<!-- source: 甲.pdf#p5 -->\n工程建设", encoding="utf8")
    (folder / "印.pdf").write_bytes(b"ignored")
    (folder / "qa_report.md").write_text("unwanted", encoding="utf8")
    (folder / "catalog_latest.xlsx").write_bytes(b"ignored")
    db = lib / LIB_DB_NAME
    before = db.read_bytes()
    report = import_archives(lib, folder, dry_run=True, archive="示范馆")
    assert db.read_bytes() == before and report["committed"] == 0
    assert report["actions"] == {"create": 5} and report["pages"] == 2 and report["labelled_pages"] == 2
    assert report["inferred_labels"] == 1 and not report["different_pages"]
    assert report["issues"] == {"日期区间倒置": 1, "时间待核": 1, "日期格式待核": 1, "题名缺失": 1,
                                "题名推定时间": 1, "排除时间说明": 1}
    result = import_archives(lib, folder, batch_docs=2, archive="示范馆", expect_plan=report["plan_hash"])
    assert result["committed"] == 5 and result["item_times"] == 1
    assert import_archives(lib, folder, archive="示范馆")["actions"] == {"skip": 5}
    with closing(connect(db)) as conn:
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        doc = conn.execute("SELECT * FROM documents WHERE id=1").fetchone()
        assert doc["page_count"] == 0 and doc["author"] == "合成责任方" and doc["entry_origin"] == "manual"
        assert doc["source_archive"] == "示范馆" and doc["doc_type"] == "档案" and doc["pub_year"] is None
        assert item_time.get_item_time(conn, 1)["precision"] == "range"
        assert conn.execute("SELECT count(*) FROM document_versions").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM edition_revisions").fetchone()[0] == 2
        assert conn.execute("SELECT count(*) FROM page_source_links").fetchone()[0] == 2
        assert [r[0] for r in conn.execute("SELECT book_page_label FROM adopted_page_labels ORDER BY scan_page_no")] == [
            "抄本 甲.pdf P4", "抄本 甲.pdf P5"]
        assert [r[0] for r in conn.execute("SELECT confidence FROM adopted_page_labels ORDER BY scan_page_no")] == [
            "pending", "confirmed"]
        view = archive_catalogue.browse(conn, {"trail": ["A01", "C02", "0010"]})
        assert len(view["rows"]) == 2
        saved = lib / conn.execute("SELECT file_path FROM files WHERE document_id=1").fetchone()[0]
        assert saved.read_bytes() == original.read_bytes() and not saved.samefile(original)
    assert search_total(lib, "质检噪声") == search_total(lib, "合成同题") == 0
    assert search_total(lib, "河道工人") == 1
    saved.write_text("corrupt", encoding="utf8")
    assert import_archives(lib, folder)["status"] == "blocked"


def test_backfill_and_protect_edited_version(lib, tmp_path):
    original = source(tmp_path)
    assert import_archives(lib, original.parent)["committed"] == 1
    fill = tmp_path / "补录"
    fill.mkdir()
    file = fill / "A01-C02-0010-0001.txt"
    file.write_text("<!-- page: 甲一 -->\n棉花市场\f物价统计", encoding="utf8")
    assert import_archives(lib, fill, text_only=True)["actions"] == {"fill": 1}
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        doc = conn.execute("SELECT * FROM documents").fetchone()
        adopted = conn.execute("SELECT * FROM document_versions").fetchone()
        assert doc["page_count"] == 2 and adopted["is_adopted"]
        conn.execute("UPDATE documents SET title='人工改题' WHERE id=1")
    assert import_archives(lib, original.parent)["actions"] == {"skip": 1}
    assert import_archives(lib, fill, text_only=True)["actions"] == {"skip": 1}
    file.write_text("<!-- page: 手稿一 -->\n替补书稿", encoding="utf8")
    assert import_archives(lib, fill, text_only=True)["status"] == "blocked"
    assert import_archives(lib, fill, text_only=True, new_edition=True)["actions"] == {"candidate": 1}
    assert search_total(lib, "替补书稿") == 0 and search_total(lib, "棉花市场") == 1
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        assert conn.execute("SELECT title FROM documents").fetchone()[0] == "人工改题"
        assert conn.execute("SELECT book_page_label FROM adopted_page_labels").fetchone()[0] == "甲一"
        candidate = conn.execute("SELECT * FROM document_versions WHERE is_adopted=0").fetchone()
        editions.adopt(conn, 1, candidate, adopted["version_uuid"])
        assert conn.execute("SELECT book_page_label FROM adopted_page_labels").fetchone()[0] == "手稿一"
    assert search_total(lib, "替补书稿") == 1 and search_total(lib, "棉花市场") == 0


def test_multi_source_excerpt_no_separator_page(lib, tmp_path):
    body = """## 正文片段（来源：甲.pdf (P4-P5)）

手写材料
<!-- source: 甲.pdf#p5 -->

---

## 补录片段（来源：乙.pdf (P1)）

后补材料"""
    original = source(tmp_path, body=body, sources="甲.pdf (P4-P5)；乙.pdf (P1)")
    report = import_archives(lib, original.parent)
    assert report["committed"] == 1 and report["issues"] == {"摘抄页待核": 1}
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        assert [r[0] for r in conn.execute("SELECT ocr_text FROM adopted_pages ORDER BY page_no")] == ["手写材料", "后补材料"]
        assert conn.execute("SELECT book_page_label FROM page_labels").fetchone()[0] == "抄本 乙.pdf P1"


@pytest.mark.parametrize("variant", ["different", "missing", "duplicate", "formula", "ok"])
def test_register_with_catalogue(lib, tmp_path, variant):
    folder = source(tmp_path).parent.parent
    book = Workbook()
    sheet = book.active
    sheet.title = "档案总编目"
    sheet.append(["档号", "题名", "缺字数", "序号"])
    row = ["A01-C02-0010-0001", "不同" if variant=="different" else "合成同题", "=1+1" if variant=="formula" else 0, 1]
    sheet.append(row)
    if variant == "duplicate":
        sheet.append(row)
    if variant == "missing":
        sheet.append(["B01-001-0002-0004", "未配对", 1, 2])
    book.create_sheet("统计概览").append(["统计"])
    book.save(folder / "catalog.xlsx")
    if variant in ("duplicate", "formula"):
        with pytest.raises(ValueError):
            import_archives(lib, folder)
    else:
        result = import_archives(lib, folder)
        assert result["status"] == ("done" if variant == "ok" else "blocked")
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        assert conn.execute("SELECT count(*) FROM documents").fetchone()[0] == int(variant == "ok")
        if variant == "ok":
            assert conn.execute("SELECT value FROM catalogue_values v JOIN catalogue_fields f ON v.field_id=f.id WHERE f.name='缺字数'").fetchone()[0] == "0"


def test_conflicts_and_changed_plan_no_write(lib, tmp_path):
    path = source(tmp_path)
    planned = import_archives(lib, path.parent, dry_run=True)
    path.write_bytes(path.read_bytes().replace(b"19520200", b"19520100"))
    with pytest.raises(ValueError, match="预检"):
        import_archives(lib, path.parent, expect_plan=planned["plan_hash"])
    other = path.with_name("A01-C02-0010-0001_重复.md")
    other.write_bytes(path.read_bytes())
    assert import_archives(lib, path.parent)["status"] == "blocked"
    other.unlink()
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        catalogue_fields.save_definition(conn, {"name": "文献量", "kind": "text"})
    assert import_archives(lib, path.parent)["status"] == "blocked"
    assert not any((lib / "storage").rglob("*.md"))


def test_rollback_resume_and_no_unregistered_files(lib, tmp_path, monkeypatch):
    for n in range(4):
        folder = source(tmp_path, f"A01-C02-0010-{n:04d}").parent
    write = archive_import._write
    def fail(*args):
        write(*args)
        if args[3].code.endswith("0003"):
            raise OSError("injected")
    with monkeypatch.context() as context:
        context.setattr(archive_import, "_write", fail)
        report = import_archives(lib, folder, batch_docs=2)
    assert report["status"] == "partial" and report["committed"] == 2
    assert len(list((lib / "storage").rglob("*.md"))) == 2
    resumed = import_archives(lib, folder)
    assert resumed["actions"] == {"skip": 2, "create": 2} and resumed["committed"] == 2
    assert len(list((lib / "storage").rglob("*.md"))) == 4


def test_interrupt_after_commit_leaves_valid_original(lib, tmp_path):
    folder = source(tmp_path).parent
    source(tmp_path, "A01-C02-0010-0002")
    calls = []

    def interrupt(stage, done, total):
        calls.append((stage, done, total))
        if stage == "已提交":
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        import_archives(lib, folder, batch_docs=1, progress=interrupt)
    assert calls == [("预检", 2, 2), ("已提交", 1, 2)]
    assert import_archives(lib, folder)["actions"] == {"skip": 1, "create": 1}


def test_cli_text_only_missing_then_success(lib, tmp_path):
    path = source(tmp_path)
    fill = tmp_path / "supplement"
    fill.mkdir()
    (fill / "A01-C02-0010-0001.md").write_text("独立正文", encoding="utf8")
    rc, result = cli(lib, "archive-text", fill)
    assert rc == 2 and result["status"] == "blocked"
    rc, plan = cli(lib, "archives", path.parent, "--dry-run")
    assert rc == 0 and plan["status"] == "ready"
    rc, result = cli(lib, "archives", path.parent, "--expect-plan", plan["plan_hash"])
    assert rc == 0 and result["committed"] == 1
    rc, result = cli(lib, "archive-text", fill)
    assert rc == 0 and result["actions"] == {"fill": 1}
    assert search_total(lib, "独立正文") == 1


def test_changed_evidence_and_raw_difference(lib, tmp_path):
    folder = source(tmp_path, body="<!-- source: 甲.pdf#p4 -->\n逐件摘抄").parent.parent
    volumes = folder / "raw_by_pdf"
    volumes.mkdir()
    raw = volumes / "甲.md"
    raw.write_text("<!-- source: 甲.pdf#p4 -->\n逐件摘抄", encoding="utf8")
    first = import_archives(lib, folder, dry_run=True)
    raw.write_text("<!-- source: 甲.pdf#p4 -->\n合抄异文", encoding="utf8")
    with pytest.raises(ValueError, match="预检"):
        import_archives(lib, folder, expect_plan=first["plan_hash"])
    result = import_archives(lib, folder)
    assert result["different_pages"] == 1 and result["issues"] == {"合抄文字有异": 1}
    assert search_total(lib, "合抄异文") == 0 and search_total(lib, "逐件摘抄") == 1


def test_unmatched_repeated_and_ambiguous_targets(lib, tmp_path):
    path = source(tmp_path)
    import_archives(lib, path.parent)
    directory = tmp_path / "body"
    directory.mkdir()
    one = directory / "A01-C02-0010-0001.txt"
    other = directory / "B01-C02-0010-0001.txt"
    one.write_text("拟补稿", encoding="utf8")
    other.write_text("无此档号", encoding="utf8")
    result = import_archives(lib, directory, text_only=True)
    assert not result["committed"] and result["error_count"] == 1
    other.write_bytes(one.read_bytes())
    assert "相同原件" in import_archives(lib, directory, text_only=True)["errors"][0]["message"]
    other.unlink()
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        catalogue_fields.create_entry(conn, "ambiguous", {"title": "另一件", "identifier": one.stem}, {})
    assert "不唯一" in import_archives(lib, directory, text_only=True)["errors"][0]["message"]
    assert not search_total(lib, "拟补稿")


@pytest.mark.parametrize("body", ["", "  ", "重复\f", "<!-- page: 一 -->", "---\narchive_id: X\n---\n头",
                                  "<!-- source: 甲.pdf#p4 -->\n无页码", "\0"])
def test_reject_empty_or_unparsed_supplements(lib, tmp_path, body):
    path = source(tmp_path)
    import_archives(lib, path.parent)
    directory = tmp_path / "body"
    directory.mkdir()
    (directory / "A01-C02-0010-0001.md").write_text(body, encoding="utf8")
    assert import_archives(lib, directory, text_only=True)["status"] == "blocked"


def test_reject_incompatible_schema_without_migration(lib, tmp_path):
    path = source(tmp_path)
    with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
        conn.execute("INSERT INTO schema_migrations(version) VALUES (10000)")
    with pytest.raises(ValueError, match="版本"):
        import_archives(lib, path.parent)
    assert not any((lib / "storage").rglob("*.md"))


def test_assisted_batch_preview_backup_and_candidate(lib, tmp_path, monkeypatch):
    from scripts import archive_batch
    from src.reader import library_uuid
    from src.snapshot_verify import verify_backup
    path = source(tmp_path)
    texts = tmp_path / "texts"
    texts.mkdir()
    body = texts / "A01-C02-0010-0001.txt"
    body.write_text("补录首版", encoding="utf8")
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        uid = library_uuid(conn)
    args = [str(lib), "--items", str(path.parent), "--texts", str(texts), "--archive-name", "示范馆"]
    with pytest.raises(ValueError, match="身份"):
        archive_batch.main([*args, "--library-uuid", "wrong"])
    args += ["--library-uuid", uid]
    answers = iter(["3", "", "3", "Y", "1", "Y", "1", "1", "2", "Y"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert archive_batch.main(args) == 0  # Preview only
    assert not list(lib.rglob("*.zip"))
    assert archive_batch.main(args) == archive_batch.main(args) == 0
    assert archive_batch.main(args) == 0  # Replay
    body.write_text("后续稿本", encoding="utf8")
    assert archive_batch.main(args) == 2  # Existing version protected
    assert archive_batch.main(args) == 0
    snapshots = list(lib.rglob("*.zip"))
    assert len(snapshots) == 3 and all(verify_backup(f)["valid"] for f in snapshots)
    assert search_total(lib, "补录首版") == 1 and search_total(lib, "后续稿本") == 0


def test_workbook_supplement_skips_blanks_and_retains_identity(lib, tmp_path):
    directory = source(tmp_path).parent
    source(tmp_path, "A01-C02-0010-0002")
    import_archives(lib, directory)
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        uid = conn.execute("SELECT uuid FROM documents WHERE id=2").fetchone()[0]
    path = tmp_path / "补录.xlsx"
    book = Workbook()
    sheet = book.active
    sheet["B2"] = "档案补录"
    sheet["B3"] = "正文补录"
    sheet.append([])
    sheet.append([None, "档号", "题名", "正文", "文献 UUID"])
    sheet.append([None, "A01-C02-0010-0001", "合成同题", None, None])
    sheet.append([None, "A01-C02-0010-0002", "合成同题", None, uid])
    book.save(path)
    assert import_archives(lib, path, text_only=True)["blank_rows"] == 2
    sheet["D7"] = "<!-- page: 一 -->\n" + "补录" * 5000 + "\n<!-- page: 二 -->\n新篇章"
    sheet["E7"] = "0" * 32
    book.save(path)
    assert import_archives(lib, path, text_only=True)["status"] == "blocked"
    sheet["E7"] = uid
    book.save(path)
    plan = import_archives(lib, path, text_only=True, dry_run=True)
    assert plan["blank_rows"] == 1 and plan["actions"] == {"fill": 1}
    result = import_archives(lib, path, text_only=True, expect_plan=plan["plan_hash"])
    assert result["committed"] == 1 and result["pages"] == 2
    assert search_total(lib, "新篇章", doc_ids=[2]) == 1
    assert import_archives(lib, path, text_only=True)["actions"] == {"skip": 1}


@pytest.mark.parametrize("ext,delim", [("csv", ","), ("tsv", "\t")])
def test_table_rejects_duplicates_and_omitted_header(lib, tmp_path, ext, delim):
    path = tmp_path / ("batch." + ext)
    original = source(tmp_path)
    import_archives(lib, original.parent)
    header = "档号" + delim + "正文\n"
    row = "A01-C02-0010-0001" + delim + '"正文开头\n另起一行"\n'
    path.write_text(row, encoding="utf8")
    with pytest.raises(ValueError, match="表头"):
        import_archives(lib, path, text_only=True)
    path.write_text(header + row + row, encoding="utf8")
    with pytest.raises(ValueError, match="重复"):
        import_archives(lib, path, text_only=True)
    path.write_text(header + row, encoding="utf-8-sig")
    assert import_archives(lib, path, text_only=True)["committed"] == 1
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        assert conn.execute("SELECT ocr_text FROM pages").fetchone()[0] == "正文开头\n另起一行"
