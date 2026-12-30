"""Exercise the prepared argv through independent CLI processes and a synthetic library."""
from contextlib import closing
import json
from pathlib import Path

import pytest

from src import catalogue_fields, item_time, reader, reader_drafts, repo
from src.db import LIB_DB_NAME, connect, init_library
from src.plugin_catalogue import prepare
from src.plugin_operations import run_cli as _run
from src.service_errors import ServiceError

TEXT = "𠮷铁路，铁路借款。"


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    root = tmp_path / "合成 资料"
    conn, _ = init_library(root)
    with closing(conn), conn:
        doc_id = repo.create_document(conn, "铁路档案")
        repo.apply_meta(conn, doc_id, {"author": "旧作者", "pub_year": "1990"}, "manual")
        field = catalogue_fields.save_definition(conn, {"name": "备注", "kind": "text"})
        catalogue_fields.set_values(conn, doc_id, {field: "原值"})
        item_time.set_item_time(conn, doc_id, "1936")
        rel = "storage/originals/报刊.txt"
        (root / rel).parent.mkdir(exist_ok=True, parents=True)
        (root / rel).write_text(TEXT, encoding="utf-8")
        fid = repo.add_file(conn, doc_id, "primary", rel, ".txt", reader.text_hash(TEXT))
        repo.ensure_page_placeholder(conn, doc_id, 1, fid)
        _fill(conn, doc_id, TEXT)
    return root, doc_id


def _fill(conn, doc_id, text):
    page = repo.get_page(conn, doc_id, 1)
    repo.fill_page(conn, page["id"], text=text, norm=text, seg=text, engine="manual", conf=1)


def test_entry_patch_preserves_other_values_and_detects_external_change(library):
    root, doc_id = library
    preview, argv = prepare(root, "entry_edit", {"doc_id": doc_id, "metadata": {"author": "新编者"}}, _run)
    assert preview["before"] == {"author": "旧作者"} and preview["after"] == {"author": "新编者"}
    assert str(root) not in str(preview)
    saved = _run(argv)
    assert saved["metadata"]["author"] == "新编者" and saved["metadata"]["pub_year"] == "1990"
    assert list(saved["custom"].values())[0]["value"] == "原值" and saved["itemTime"]["rawText"] == "1936"
    _, pending = prepare(root, "entry_edit", {"doc_id": doc_id, "metadata": {"title": "过期"}}, _run)
    with closing(connect(root / LIB_DB_NAME)) as conn, conn:
        assert repo.get_document(conn, doc_id)["isbn"] is None
        item_time.set_item_time(conn, doc_id, "1937")
    with pytest.raises(ServiceError) as err:
        _run(pending)
    assert err.value.code == "conflict"
    with closing(connect(root / LIB_DB_NAME)) as conn:
        assert repo.get_document(conn, doc_id)["title"] == "铁路档案"


def test_create_freezes_payload_and_idempotence(library):
    root, _ = library
    # More UTF-16 code units than a Windows command line. run_cli must use stdin.
    params = {"metadata": {**dict.fromkeys(catalogue_fields.META_LABELS, "𠮷" * 2000),
                            "title": " --title @file ", "author": "--allow-remote"}}
    preview, argv = prepare(root, "create_entry", params, _run)
    params["metadata"]["title"] = "变更"
    assert preview["metadata"]["title"] == "--title @file"
    assert "--allow-remote" not in argv
    result = _run(argv)
    assert _run(argv) == result
    assert _run(["entry", str(root), "get", str(result["id"])])["metadata"] == preview["metadata"]


def test_add_note_requires_exact_version_position_and_page_identity(library):
    root, doc_id = library
    params = dict(doc_id=doc_id, page_no=1, start=4, quote="铁路", note="第二处", expected_text_version=reader.text_hash(TEXT))
    with pytest.raises(ServiceError) as err:
        prepare(root, "add_note", dict(params, expected_text_version="b" * 64), _run)
    assert err.value.code == "text_version_stale"
    # An otherwise unique quote at the wrong offset must not be relocated.
    with pytest.raises(ServiceError, match="摘录"):
        prepare(root, "add_note", dict(params, quote="借款"), _run)
    preview, argv = prepare(root, "add_note", params, _run)
    assert preview["start"] == 4
    assert json.loads(argv[-1])["page_uuid"]
    mark = _run(argv)["row"]
    assert mark["ranges"] == [{"start": 4, "end": 6}] and mark["note"] == "第二处"
    assert mark["kind"] == "note" and mark["exact"] == "铁路"
    _, stale = prepare(root, "add_note", dict(params, note="过期"), _run)
    with closing(connect(root / LIB_DB_NAME)) as conn, conn:
        _fill(conn, doc_id, TEXT + "更新")
    result = _run(stale)
    assert result["conflict"] and not result["saved"]


def test_delete_preserves_original_hides_token_and_blocks_drafts(library):
    root, doc_id = library
    params = {"doc_id": doc_id}
    preview, argv = prepare(root, "delete_document", params, _run)
    assert preview == {"title": "铁路档案", "doc_id": doc_id, "pages": 1, "file_rows": 1, "keep_files": True}
    assert "--purge-files" not in argv
    with closing(connect(root / LIB_DB_NAME)) as conn:
        identity = reader.page_identity(conn, doc_id, 1) | {"docId": doc_id}
    reader_drafts.put(identity, root, "draft", 1, TEXT, reader.text_hash(TEXT))
    with pytest.raises(ServiceError):
        _run(argv)
    with pytest.raises(ServiceError, match="草稿"):
        prepare(root, "delete_document", params, _run)
    reader_drafts.discard(identity["libraryUuid"], root, "draft", 1)
    _, argv = prepare(root, "delete_document", params, _run)
    result = _run(argv)
    assert result["deleted"] and result["keep_files"] and Path(result["recovery_database"]).is_file()
    assert (root / "storage/originals/报刊.txt").read_text(encoding="utf-8") == TEXT
    with pytest.raises(ServiceError):
        _run(argv)


def test_tag_add_validates_identity_and_rejects_batch(library):
    root, doc_id = library
    preview, argv = prepare(root, "tag_add", {"doc_id": doc_id, "tag": "待核"}, _run)
    assert preview["tag"] == "待核"
    with pytest.raises(ServiceError) as err:
        _run([*argv[:-1], "--uuid=wrong"])
    assert err.value.code == "conflict"
    with pytest.raises(ServiceError):
        _run([*argv, "--docs", str(doc_id)])
    assert _run(["tag", str(root), "list", str(doc_id)])["tags"] == []
    assert _run(argv)["doc_ids"] == [doc_id]
    assert _run(["tag", str(root), "list", str(doc_id)])["tags"] == ["待核"]


@pytest.mark.parametrize("action, params", [
    ("entry_edit", {"doc_id": True, "metadata": {"title": "x"}}),
    ("entry_edit", {"doc_id": 3, "metadata": {"uuid": "x"}}),
    ("entry_edit", {"doc_id": 3, "metadata": {"title": ""}}),
    ("entry_edit", {"doc_id": 3, "metadata": {"author": 1}}),
    ("create_entry", {"metadata": {"author": "x"}}),
    ("create_entry", {"metadata": {"title": "  "}}),
    ("tag_add", {"doc_id": 3, "tag": " --docs=1,2"}),
    ("tag_add", {"doc_id": 3, "tag": "a\n--json"}),
    ("delete_document", {"doc_id": 3, "purge_files": True}),
    ("delete_document", {"doc_id": 0}),
    ("delete_document", {"doc_id": "1"}),
    ("delete_document", {"doc_id": 2**63}),
    ("add_note", {"doc_id": 1, "page_no": 1, "note": "x", "start": 0, "quote": "a"}),
    ("other", {}),
])
def test_invalid_operation_never_reaches_cli(action, params, tmp_path):
    with pytest.raises(ServiceError) as err:
        prepare(tmp_path, action, params, lambda argv: pytest.fail(str(argv)))
    assert err.value.code == "invalid_input"
