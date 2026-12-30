"""Tests for Zotero bridge core, Migration 13, CSL JSON export, and sidecar dispatch.

Uses an in-process mock Zotero plugin HTTP server and isolated synthetic SQLite libraries.
Never touches the user's real library or real Zotero instance.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time

import pytest

from src import repo
from src.cite import csl_json_entry, export_csl_json
from src.db import LIB_DB_NAME, connect, init_library
from src.zotero_bridge import (
    ZoteroBridgeClient,
    ZoteroBridgeError,
    ZoteroLinkService,
    map_document_to_zotero,
)
from gui.electron_sidecar import SidecarProtocol
from gui.tasks import TaskManager


def test_packaged_bridge_keeps_extension_identity_with_redstart_name(tmp_path):
    import runpy
    import zipfile

    script = Path(__file__).resolve().parents[1] / "integrations" / "zotero-bridge" / "build_xpi.py"
    build = runpy.run_path(str(script))["build_xpi"]
    package, _, _ = build(tmp_path / "bridge.xpi")
    with zipfile.ZipFile(package) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    assert manifest["name"] == "水渠桥接（Redstart Bridge）"
    assert manifest["applications"]["zotero"]["id"] == "shiliao-bridge@shiliao-kb.local"


class MockZoteroPluginServer:
    """In-process fake Zotero bridge plugin matching integrations/zotero-bridge/src/bridge.js."""

    def __init__(self, bridge_dir: Path, *, instance_id: str = "inst-001", zotero_version: str = "10.0.8") -> None:
        self.bridge_dir = bridge_dir
        self.bridge_dir.mkdir(parents=True, exist_ok=True)
        (self.bridge_dir / "status").mkdir(exist_ok=True)
        self.token = "tok-initial-0001"
        self.instance_id = instance_id
        self.zotero_version = zotero_version
        self.verified = True
        self.write_enabled = True
        self.collections_enabled = True
        self.folders = {
            ("user", None): [{"key": "SHANGHA8", "path": ["近代史", "上海", "报刊"]},
                             {"key": "NANJING8", "path": ["地方志", "报刊"]}],
            ("group", 9002): [{"key": "GRUP2222", "path": ["小组", "报刊"]}],
        }
        self.libraries = [
            {"type": "user", "name": "我的文库", "editable": True},
            {"type": "group", "groupID": 9001, "name": "只读组", "editable": False},
            {"type": "group", "groupID": 9002, "name": "可写组", "editable": True},
        ]
        # (lib_type, group_id, key) -> snapshot
        self.items: dict[tuple[str, int | None, str], dict] = {}
        self.drop_next_create = False
        self.create_even_when_dropped = False
        self.create_delay = 0.0
        self.opened: list[str] = []
        self.lock = threading.Lock()

        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def _send(self, code: int, payload: dict):
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=UTF-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                if "Origin" in self.headers:
                    return self._send(403, {"ok": False, "error": {"code": "origin_rejected", "message": "origin"}})
                if self.headers.get("X-Shiliao-Token") != server_ref.token:
                    return self._send(401, {"ok": False, "error": {"code": "bad_token", "message": "bad token"}})
                length = int(self.headers.get("Content-Length", "0"))
                data = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                route = self.path.removeprefix("/shiliao/v1/")
                if route == "status":
                    return self._send(200, {
                        "ok": True,
                        "schema": 1,
                        "pluginVersion": "0.1.0",
                        "zoteroVersion": server_ref.zotero_version,
                        "verified": server_ref.verified,
                        "writeEnabled": server_ref.write_enabled,
                        "collectionsEnabled": server_ref.collections_enabled,
                        "prefillEnabled": server_ref.verified,
                        "instanceId": server_ref.instance_id,
                        "libraries": server_ref.libraries,
                    })
                if route == "search":
                    lib = data.get("library") or {"type": "user"}
                    gid = lib.get("groupID") if lib.get("type") == "group" else None
                    q = (data.get("q") or "").lower()
                    isbn = (data.get("isbn") or "").lower()
                    found = []
                    with server_ref.lock:
                        for (lt, g, key), snap in server_ref.items.items():
                            if lt != lib.get("type", "user") or g != gid or snap.get("deleted"):
                                continue
                            d = snap["data"]
                            if isbn and isbn not in (d.get("ISBN") or "").lower():
                                continue
                            if q and q not in (d.get("title") or "").lower():
                                continue
                            found.append({
                                "key": key,
                                "itemType": snap["itemType"],
                                "title": d.get("title", ""),
                                "creators": d.get("creators", []),
                                "date": d.get("date", ""),
                                "dateModified": snap["dateModified"],
                            })
                    return self._send(200, {"ok": True, "total": len(found), "items": found})
                if route == "item/get":
                    lib = data.get("library") or {"type": "user"}
                    gid = lib.get("groupID") if lib.get("type") == "group" else None
                    with server_ref.lock:
                        snap = server_ref.items.get((lib.get("type", "user"), gid, data["key"]))
                    if not snap:
                        return self._send(404, {"ok": False, "error": {"code": "item_not_found", "message": "not found"}})
                    return self._send(200, {"ok": True, "item": snap})
                if route.startswith("collections/"):
                    lib = data["library"]
                    scope = (lib["type"], lib.get("groupID"))
                    folders = server_ref.folders.get(scope, [])
                    if route == "collections/list":
                        return self._send(200, {"ok": True, "instanceId": server_ref.instance_id,
                                                "library": lib, "collections": folders})
                    if data["collection"] not in folders:
                        return self._send(409, {"ok": False, "error": {"code": "collection_changed", "message": "分类已改变"}})
                    folder = data["collection"]["key"]
                    if route == "collections/check":
                        members = {}
                        for key in data["itemKeys"]:
                            entry = server_ref.items.get((*scope, key))
                            if not entry or entry["deleted"]:
                                members[key] = "missing"
                            else:
                                members[key] = "included" if folder in entry["data"].get("collections", []) else "available"
                        return self._send(200, {"ok": True, "collectionKey": folder, "members": members})
                    if route == "collections/add":
                        entry = server_ref.items[(*scope, data["key"])]
                        assigned = entry["data"].setdefault("collections", [])
                        added = folder not in assigned
                        if added:
                            assigned.append(folder)
                        return self._send(200, {"ok": True, "collectionKey": folder, "key": data["key"], "added": added})
                    if route == "collections/create-item":
                        data["fields"]["collections"] = [folder]
                if route in ("item/create", "collections/create-item"):
                    if not server_ref.verified:
                        return self._send(403, {"ok": False, "error": {"code": "version_unverified", "message": "unverified"}})
                    if not server_ref.write_enabled:
                        return self._send(403, {"ok": False, "error": {"code": "write_disabled", "message": "disabled"}})
                    if server_ref.create_delay:
                        time.sleep(server_ref.create_delay)
                    lib = data.get("library") or {"type": "user"}
                    gid = lib.get("groupID") if lib.get("type") == "group" else None
                    lib_meta = next((x for x in server_ref.libraries if x["type"] == lib["type"] and x.get("groupID") == gid), None)
                    if not lib_meta or not lib_meta["editable"]:
                        return self._send(403, {"ok": False, "error": {"code": "library_read_only", "message": "read only"}})
                    key = data["key"]
                    slot = (lib["type"], gid, key)
                    if server_ref.drop_next_create:
                        server_ref.drop_next_create = False
                        if server_ref.create_even_when_dropped:
                            server_ref.seed_item(key, data["itemType"], data.get("fields", {}), data.get("creators", []), lib_type=lib["type"], group_id=gid)
                        self.connection.close()
                        return
                    with server_ref.lock:
                        if slot in server_ref.items:
                            return self._send(200, {"ok": True, "created": False, "existing": True, "item": server_ref.items[slot]})
                        snap = server_ref._make_snap(key, data["itemType"], data.get("fields", {}), data.get("creators", []), lib_type=lib["type"], group_id=gid)
                        server_ref.items[slot] = snap
                    return self._send(200, {"ok": True, "created": True, "existing": False, "item": snap})
                if route == "item/update":
                    if not server_ref.verified:
                        return self._send(403, {"ok": False, "error": {"code": "version_unverified", "message": "unverified"}})
                    lib = data.get("library") or {"type": "user"}
                    gid = lib.get("groupID") if lib.get("type") == "group" else None
                    slot = (lib["type"], gid, data["key"])
                    with server_ref.lock:
                        snap = server_ref.items.get(slot)
                        if not snap:
                            return self._send(404, {"ok": False, "error": {"code": "item_not_found", "message": "not found"}})
                        expected_fields = (data.get("expected") or {}).get("fields") or {}
                        change_fields = (data.get("changes") or {}).get("fields") or {}
                        conflicts = []
                        for f in change_fields:
                            cur = snap["data"].get(f, "")
                            if cur != expected_fields.get(f, ""):
                                conflicts.append({"field": f, "expected": expected_fields.get(f, ""), "current": cur})
                        if conflicts:
                            return self._send(409, {"ok": False, "error": {"code": "conflict", "message": "conflict", "conflicts": conflicts, "item": snap}})
                        for f, v in change_fields.items():
                            snap["data"][f] = v
                        if "creators" in (data.get("changes") or {}):
                            snap["data"]["creators"] = data["changes"]["creators"]
                        snap["dateModified"] = f"2026-11-27 12:00:{int(time.time()) % 60:02d}"
                    return self._send(200, {"ok": True, "changed": True, "item": snap})
                if route == "item/open":
                    server_ref.opened.append(data["key"])
                    return self._send(200, {"ok": True, "opened": True})
                return self._send(404, {"ok": False, "error": {"code": "not_found", "message": "unknown"}})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.write_token()
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def _make_snap(self, key: str, item_type: str, fields: dict, creators: list, *, lib_type: str = "user", group_id: int | None = None) -> dict:
        return {
            "key": key,
            "library": {"type": lib_type, **({"groupID": group_id} if group_id else {})},
            "itemType": item_type,
            "version": 0,
            "synced": False,
            "deleted": False,
            "dateModified": "2026-11-27 10:00:00",
            "data": {"key": key, "itemType": item_type, "creators": creators, **fields},
        }

    def seed_item(self, key: str, item_type: str, fields: dict, creators: list | None = None, *, lib_type: str = "user", group_id: int | None = None) -> dict:
        snap = self._make_snap(key, item_type, fields, creators or [], lib_type=lib_type, group_id=group_id)
        with self.lock:
            self.items[(lib_type, group_id, key)] = snap
        return snap

    def write_token(self, new_token: str | None = None) -> None:
        if new_token:
            self.token = new_token
        (self.bridge_dir / "token.json").write_text(
            json.dumps({
                "schema": 1,
                "token": self.token,
                "instanceId": self.instance_id,
                "pluginVersion": "0.1.0",
                "zoteroVersion": self.zotero_version,
                "verified": self.verified,
                "port": self.port,
                "pid": 12345,
            }),
            encoding="utf-8",
        )

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def _make_library(tmp_path: Path) -> tuple[Path, list[int]]:
    lib = tmp_path / "lib"
    conn, ran = init_library(lib)
    assert 13 in ran
    try:
        d1 = repo.create_document(conn, "江南市镇史料汇编")
        repo.apply_meta(conn, d1, {
            "author": "张明远", "doc_type": "图书", "publisher": "中华书局",
            "pub_place": "北京", "pub_year": "1986", "isbn": "978-7-101-00001-0",
        }, "manual")
        d2 = repo.create_document(conn, "上海市工商业联合会筹备会议记录")
        repo.apply_meta(conn, d2, {
            "author": "上海市工商业联合会筹备委员会", "doc_type": "档案",
            "date_display": "1951-04-12", "source_archive": "上海市档案馆",
            "source_collection": "全宗 C48", "identifier": "C48-2-135",
        }, "manual")
        d3 = repo.create_document(conn, "江南市镇史料汇编")
        repo.apply_meta(conn, d3, {
            "author": "张明远", "doc_type": "图书", "publisher": "上海古籍出版社",
            "pub_place": "上海", "pub_year": "2004", "date_display": "光绪二十四年至宣统三年",
        }, "manual")
        conn.commit()
    finally:
        conn.close()
    return lib, [d1, d2, d3]


def test_migration_13_and_csl_json_export(tmp_path: Path) -> None:
    lib, ids = _make_library(tmp_path)
    conn = connect(lib / LIB_DB_NAME)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"zotero_links", "zotero_write_log"}.issubset(tables)
    finally:
        conn.close()

    entry = csl_json_entry(lib, ids[1])
    assert entry["type"] == "manuscript"
    assert entry["author"] == [{"literal": "上海市工商业联合会筹备委员会"}]
    assert entry["archive"] == "上海市档案馆"
    assert entry["call-number"] == "C48-2-135"

    out = Path(export_csl_json(lib, doc_ids=ids))
    data = json.loads(out.read_text(encoding="utf-8"))
    assert len(data) == 3
    assert data[2]["issued"] == {"raw": "光绪二十四年至宣统三年"}


def test_field_mapper_warnings_for_chinese_history_edge_cases() -> None:
    mapped = map_document_to_zotero({
        "title": "申报影印本",
        "author": "张三、李四 编著",
        "doc_type": "报纸",
        "date_display": "民国二十年腊月",
        "source_archive": "上海图书馆",
        "source_collection": "近代报刊库",
        "identifier": "NP-1931",
    })
    assert mapped["itemType"] == "document"
    assert mapped["creators"] == [{"creatorType": "author", "name": "张三、李四 编著"}]
    assert any("报刊" in w for w in mapped["warnings"])
    assert any("责任者" in w for w in mapped["warnings"])
    assert any("朝代" in w for w in mapped["warnings"])


def test_bind_create_conflict_update_unlink_and_token_rotation(tmp_path: Path) -> None:
    lib, ids = _make_library(tmp_path)
    mock = MockZoteroPluginServer(tmp_path / "bridge")
    try:
        client = ZoteroBridgeClient(tmp_path / "bridge")
        svc = ZoteroLinkService(client)

        # 1. Seed two same-title editions in Zotero -> search shows both separately
        mock.seed_item("ED222222", "book", {"title": "江南市镇史料汇编", "date": "1986", "publisher": "中华书局", "ISBN": "978-7-101-00001-0"})
        mock.seed_item("ED333333", "book", {"title": "江南市镇史料汇编", "date": "2004", "publisher": "上海古籍出版社"})
        found = svc.search_candidates(lib, ids[0])
        assert {c["key"] for c in found["candidates"]} == {"ED222222", "ED333333"}

        # 2. Bind existing -> relation only, Zotero item untouched
        bound = svc.bind_existing(lib, ids[0], zotero_library={"type": "user"}, item_key="ED222222")
        assert bound["link"]["itemKey"] == "ED222222"

        # 3. Rotate token (simulating Zotero restart) -> client refreshes token once automatically
        mock.write_token("tok-after-restart-0002")
        st = svc.bridge_status()
        assert st["connected"] is True

        # 4. Preview & commit create for d1 (already linked -> skip) + d2 (new archive)
        prev = svc.preview_create(lib, "gen-1", [ids[0], ids[1]], zotero_library={"type": "user"})
        assert prev["items"][0]["alreadyLinked"] is True
        assert prev["items"][1]["alreadyLinked"] is False
        committed = svc.commit_create(lib, "gen-1", prev["previewToken"])
        by_doc = {r["docId"]: r for r in committed["results"]}
        assert by_doc[ids[0]]["status"] == "skipped"
        assert by_doc[ids[1]]["status"] == "created"
        created_key = by_doc[ids[1]]["itemKey"]

        # Stale/reused preview token rejected
        with pytest.raises(ZoteroBridgeError) as exc_info:
            svc.commit_create(lib, "gen-1", prev["previewToken"])
        assert exc_info.value.code == "preview_expired"

        # 5. Simulate manual edit in Zotero -> preview_update marks conflict & leaves unchecked
        mock.items[("user", None, created_key)]["data"]["archive"] = "上海市档案馆（手改）"
        conn = connect(lib / LIB_DB_NAME)
        try:
            with conn:
                conn.execute("UPDATE documents SET identifier='C48-2-999' WHERE id=?", (ids[1],))
        finally:
            conn.close()
        uprev = svc.preview_update(lib, "gen-1", [ids[1]])
        diffs = {d["field"]: d for d in uprev["items"][0]["diffs"]}
        assert diffs["archive"]["conflict"] is True
        assert diffs["archive"]["selected"] is False
        assert diffs["callNumber"]["conflict"] is False
        assert diffs["callNumber"]["selected"] is True

        # Default commit updates callNumber and preserves manual edit on archive!
        ucomm = svc.commit_update(lib, "gen-1", uprev["previewToken"], selections={})
        assert ucomm["results"][0]["status"] == "updated"
        assert mock.items[("user", None, created_key)]["data"]["callNumber"] == "C48-2-999"
        assert mock.items[("user", None, created_key)]["data"]["archive"] == "上海市档案馆（手改）"

        # 6. Concurrent external edit AFTER preview -> 409 conflict
        uprev2 = svc.preview_update(lib, "gen-1", [ids[1]])
        mock.items[("user", None, created_key)]["data"]["archive"] = "上海市档案馆（再次手改）"
        ucomm2 = svc.commit_update(lib, "gen-1", uprev2["previewToken"], selections={str(ids[1]): ["archive"]})
        assert ucomm2["results"][0]["status"] == "conflict"
        assert mock.items[("user", None, created_key)]["data"]["archive"] == "上海市档案馆（再次手改）"

        # 7. Instance mismatch -> links report needs_review
        mock.instance_id = "inst-other-machine"
        mock.write_token("tok-other-0003")
        listed = svc.list_links(lib, [ids[0], ids[1]])
        assert listed["rows"][0]["status"] == "needs_review"
        assert listed["rows"][0]["reviewReason"] == "instance_mismatch"

        # Restore instance and unlink -> Zotero item remains intact
        mock.instance_id = "inst-001"
        mock.write_token("tok-restored-0004")
        unlinked = svc.unlink(lib, [ids[1]])
        assert unlinked["removed"] == 1
        assert ("user", None, created_key) in mock.items
    finally:
        mock.close()


def test_uncertain_create_reconciliation_and_batch_cancel(tmp_path: Path) -> None:
    lib, ids = _make_library(tmp_path)
    mock = MockZoteroPluginServer(tmp_path / "bridge")
    try:
        svc = ZoteroLinkService(ZoteroBridgeClient(tmp_path / "bridge"))

        # Drop connection AFTER server actually created item -> auto-verify finds pre-allocated key!
        mock.drop_next_create = True
        mock.create_even_when_dropped = True
        prev1 = svc.preview_create(lib, "gen-1", [ids[0]], zotero_library={"type": "user"})
        res1 = svc.commit_create(lib, "gen-1", prev1["previewToken"])
        assert res1["results"][0]["status"] == "created"
        assert res1["results"][0]["reusedExisting"] is True

        # Drop connection when server did NOT create AND pretend unreachable during verify -> uncertain, then reconcile!
        mock.drop_next_create = True
        mock.create_even_when_dropped = False
        prev2 = svc.preview_create(lib, "gen-1", [ids[1]], zotero_library={"type": "user"})
        # Intercept _try_verify_key to simulate prolonged disconnect
        orig_verify = svc._try_verify_key
        svc._try_verify_key = lambda *_a, **_kw: None  # type: ignore[method-assign]
        res2 = svc.commit_create(lib, "gen-1", prev2["previewToken"])
        svc._try_verify_key = orig_verify  # type: ignore[method-assign]
        assert res2["results"][0]["status"] == "uncertain"
        req_id = res2["results"][0]["requestId"]

        # Reconcile when item wasn't created -> marks failed cleanly
        rec = svc.reconcile_uncertain(lib, req_id)
        assert rec["found"] is False and rec["state"] == "failed"

        # Read-only group blocked at preview
        with pytest.raises(ZoteroBridgeError) as ro_exc:
            svc.preview_create(lib, "gen-1", [ids[1]], zotero_library={"type": "group", "groupID": 9001})
        assert ro_exc.value.code == "library_read_only"

        # Batch cancel stops remaining items
        cancel_ev = threading.Event()
        cancel_ev.set()
        prev3 = svc.preview_create(lib, "gen-1", [ids[1], ids[2]], zotero_library={"type": "user"})
        res3 = svc.commit_create(lib, "gen-1", prev3["previewToken"], cancel_event=cancel_ev)
        assert res3["cancelled"] is True
        assert all(r["status"] == "cancelled" for r in res3["results"])
    finally:
        mock.close()


def test_collection_mixed_batch_preserves_old_memberships_and_other_libraries(tmp_path: Path) -> None:
    lib, ids = _make_library(tmp_path)
    mock = MockZoteroPluginServer(tmp_path / "bridge")
    try:
        svc = ZoteroLinkService(ZoteroBridgeClient(tmp_path / "bridge"))
        personal = {"type": "user"}
        group = {"type": "group", "groupID": 9002}
        a, b = svc.list_collections(personal, mock.instance_id)["collections"]
        assert a["path"][-1] == b["path"][-1] and a["key"] != b["key"]
        other, = svc.list_collections(group, mock.instance_id)["collections"]
        for doc_id, target, folder in [(ids[0], personal, a), (ids[1], group, other)]:
            preview = svc.preview_create(lib, "gen", [doc_id], zotero_library=target, collection=folder)
            svc.commit_create(lib, "gen", preview["previewToken"], selected_ids=[doc_id])
        original = next(iter(mock.items.values()))["data"]
        original["title"] = "在 Zotero 中手改的题名"
        preview = svc.preview_create(lib, "gen", ids, collection=b)
        assert [row["membership"] for row in preview["items"]] == ["available", "other_library", None]
        result = svc.commit_create(lib, "gen", preview["previewToken"], selected_ids=ids)
        assert [r["status"] for r in result["results"]] == ["filed", "skipped", "created"]
        assert original["title"] == "在 Zotero 中手改的题名"
        assert original["collections"] == [a["key"], b["key"]]
        repeated = svc.preview_create(lib, "gen", ids, collection=b)
        assert [row["membership"] for row in repeated["items"]] == ["included", "other_library", "included"]
        assert len(mock.items) == 3
        with pytest.raises(ZoteroBridgeError, match="分类已改变"):
            svc.preview_create(lib, "gen", ids, zotero_library=group, collection=b)
    finally:
        mock.close()


def test_changed_collection_or_old_extension_never_falls_back_to_library_root(tmp_path: Path) -> None:
    lib, ids = _make_library(tmp_path)
    mock = MockZoteroPluginServer(tmp_path / "bridge")
    try:
        svc = ZoteroLinkService(ZoteroBridgeClient(tmp_path / "bridge"))
        folder = svc.list_collections({"type": "user"}, mock.instance_id)["collections"][0]
        preview = svc.preview_create(lib, "gen", ids, collection=folder)
        mock.folders[("user", None)][0]["path"][0] = "已移动"
        with pytest.raises(ZoteroBridgeError, match="分类已改变"):
            svc.commit_create(lib, "gen", preview["previewToken"], selected_ids=ids)
        mock.collections_enabled = False
        with pytest.raises(ZoteroBridgeError, match="更新水渠桥接"):
            svc.preview_create(lib, "gen", ids, collection=folder)
        assert not mock.items
        standard = svc.preview_create(lib, "gen", ids)
        assert not standard["collection"]
        assert len(svc.commit_create(lib, "gen", standard["previewToken"])["results"]) == 3
    finally:
        mock.close()


def test_batch_import_exact_subset_and_retry_after_partial_success(tmp_path: Path) -> None:
    lib, ids = _make_library(tmp_path)
    mock = MockZoteroPluginServer(tmp_path / "bridge")
    try:
        svc = ZoteroLinkService(ZoteroBridgeClient(tmp_path / "bridge"))
        group = {"type": "group", "groupID": 9002}
        preview = svc.preview_create(lib, "g", [ids[0], ids[1]], zotero_library=group)
        with pytest.raises(ZoteroBridgeError, match="超出本次预览"):
            svc.commit_create(lib, "g", preview["previewToken"], selected_ids=[ids[2]])
        assert not mock.items

        preview = svc.preview_create(lib, "g", ids, zotero_library=group)
        conn = connect(lib / LIB_DB_NAME)
        try:
            repo.apply_meta(conn, ids[1], {"title": "档案新题名"}, "manual")
        finally:
            conn.close()
        result = svc.commit_create(lib, "g", preview["previewToken"], selected_ids=ids[:2])
        assert [row["status"] for row in result["results"]] == ["created", "failed"]
        assert result["results"][1]["errorCode"] == "metadata_changed"
        assert len(mock.items) == 1
        assert list(mock.items)[0][:2] == ("group", 9002)
        assert next(iter(mock.items.values()))["data"]["ISBN"] == "978-7-101-00001-0"

        again = svc.preview_create(lib, "g", ids, zotero_library=group)
        assert again["items"][0]["alreadyLinked"]
        result = svc.commit_create(lib, "g", again["previewToken"], selected_ids=ids)
        assert [row["status"] for row in result["results"]] == ["skipped", "created", "created"]
        assert len(mock.items) == 3
        assert sorted(row["data"]["title"] for row in mock.items.values()) == sorted(
            ["江南市镇史料汇编", "档案新题名", "江南市镇史料汇编"])
    finally:
        mock.close()


def test_batch_skips_unresolved_and_foreign_links_without_blocking_others(tmp_path: Path) -> None:
    lib, ids = _make_library(tmp_path)
    mock = MockZoteroPluginServer(tmp_path / "bridge")
    try:
        svc = ZoteroLinkService(ZoteroBridgeClient(tmp_path / "bridge"))
        mock.seed_item("ED222222", "book", {"title": "已关联的旧版"})
        svc.bind_existing(lib, ids[0], zotero_library={"type": "user"}, item_key="ED222222")
        mock.instance_id = "other"
        mock.write_token("new-token")
        mock.drop_next_create = True
        first = svc.preview_create(lib, "g", [ids[1]])
        uncertain = svc.commit_create(lib, "g", first["previewToken"])
        assert uncertain["results"][0]["status"] == "uncertain"
        preview = svc.preview_create(lib, "g", ids)
        assert [bool(row["blockedReason"]) for row in preview["items"]] == [True, True, False]
        result = svc.commit_create(lib, "g", preview["previewToken"], selected_ids=ids)
        assert [row["status"] for row in result["results"]] == ["skipped", "skipped", "created"]
        assert len(mock.items) == 2
        records = svc.list_links(lib, ids)["rows"]
        assert records[0]["link"]["itemKey"] == "ED222222"
        assert records[1]["uncertainWrites"][0]["requestId"] == uncertain["results"][0]["requestId"]
        assert records[2]["status"] == "linked"
    finally:
        mock.close()


def test_batch_rechecks_inflight_writes_and_stops_between_documents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lib, ids = _make_library(tmp_path)
    mock = MockZoteroPluginServer(tmp_path / "bridge")
    try:
        svc = ZoteroLinkService(ZoteroBridgeClient(tmp_path / "bridge"))
        pending = svc.preview_create(lib, "g", ids)
        racing = svc.preview_create(lib, "g", [ids[0]])
        cancel = threading.Event()
        original = svc.client.create_item

        def create_once(**kwargs):
            concurrent = svc.commit_create(lib, "g", racing["previewToken"], selected_ids=[ids[0]])
            assert concurrent["results"][0]["status"] == "uncertain"
            cancel.set()
            return original(**kwargs)

        monkeypatch.setattr(svc.client, "create_item", create_once)
        result = svc.commit_create(lib, "g", pending["previewToken"], selected_ids=ids, cancel_event=cancel)
        assert result["cancelled"] and len(mock.items) == 1
        assert [row["status"] for row in result["results"]] == ["created", "cancelled", "cancelled"]
    finally:
        mock.close()


def test_batch_does_not_replay_into_new_instance_when_token_rotates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lib, ids = _make_library(tmp_path)
    mock = MockZoteroPluginServer(tmp_path / "bridge")
    try:
        svc = ZoteroLinkService(ZoteroBridgeClient(tmp_path / "bridge"))
        preview = svc.preview_create(lib, "g", ids)
        original = svc.client.create_item

        def switch_instance(**kwargs):
            mock.instance_id = "another-profile"
            mock.write_token("another-profile-token")
            return original(**kwargs)

        monkeypatch.setattr(svc.client, "create_item", switch_instance)
        result = svc.commit_create(lib, "g", preview["previewToken"], selected_ids=ids)
        assert result["interrupted"] and not mock.items
        assert result["results"][0]["errorCode"] == "instance_mismatch"
        assert [row["status"] for row in result["results"][1:]] == ["cancelled", "cancelled"]
    finally:
        mock.close()


def test_word_handoff_lifecycle_and_sidecar_dispatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lib, ids = _make_library(tmp_path)
    bridge_dir = tmp_path / "bridge"
    mock = MockZoteroPluginServer(bridge_dir)
    monkeypatch.setenv("SK_ZOTERO_BRIDGE_DIR", str(bridge_dir))
    try:
        mock.seed_item("WRDKEY22", "book", {"title": "江南市镇史料汇编"})
        svc = ZoteroLinkService(ZoteroBridgeClient(bridge_dir))
        svc.bind_existing(lib, ids[0], zotero_library={"type": "user"}, item_key="WRDKEY22")

        # Prepare -> supersede -> revoke -> expiry -> accepted timeout -> pending_verify
        p1 = svc.prepare_word_citation(lib, [ids[0]], ttl_seconds=600)
        assert p1["state"] == "pending"
        p2 = svc.prepare_word_citation(lib, [ids[0]], ttl_seconds=600)
        assert p2["supersededRequestId"] == p1["requestId"]
        assert svc.word_citation_status(p1["requestId"])["state"] == "superseded"

        # Simulate plugin writing accepted 60s ago without inserted -> pending_verify
        old_at = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat().replace("+00:00", "Z")
        (bridge_dir / "status" / f"{p2['requestId']}.json").write_text(
            json.dumps({"schema": 1, "requestId": p2["requestId"], "state": "accepted", "updatedAt": old_at, "history": []}),
            encoding="utf-8",
        )
        assert svc.word_citation_status(p2["requestId"])["state"] == "pending_verify"

        # Revoke fresh request
        p3 = svc.prepare_word_citation(lib, [ids[0]], ttl_seconds=600)
        rev = svc.revoke_word_citation(p3["requestId"])
        assert rev["revoked"] is True and rev["state"] == "revoked"

        # Sidecar JSONL protocol dispatch roundtrip
        proto = SidecarProtocol(TaskManager(step_delay=0.01, total=5), demo=False)
        try:
            open_resp = proto.handle({"v": 1, "id": "r1", "method": "library.open", "params": {"path": str(lib)}})
            assert open_resp["ok"] is True
            gen = open_resp["result"]["generation"]
            st_resp = proto.handle({"v": 1, "id": "r2", "method": "zotero.status", "params": {}})
            assert st_resp["ok"] is True and st_resp["result"]["connected"] is True
            links_resp = proto.handle({"v": 1, "id": "r3", "method": "zotero.links", "params": {"generation": gen, "ids": [ids[0]]}})
            assert links_resp["ok"] is True and links_resp["result"]["rows"][0]["status"] == "linked"
            exp_resp = proto.handle({"v": 1, "id": "r4", "method": "zotero.export", "params": {"generation": gen, "ids": [ids[0]], "format": "csl-json"}})
            assert exp_resp["ok"] is True and Path(exp_resp["result"]["path"]).is_file()
        finally:
            proto.close()
    finally:
        mock.close()
