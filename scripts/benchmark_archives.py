"""Exercise both offline archive paths in a disposable synthetic workspace."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sys
import tempfile
import time

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from src.archive_import import archive_receipt, import_archives
from src.archive_status import archive_status
from src.db import LIB_DB_NAME, connect, init_library
from src.search import search_total


def run(work, count, pages):
    os.environ["SK_RUNTIME_DIR"] = str(work / "runtime")
    lib, items, texts = work / "library", work / "items", work / "texts"
    init_library(lib)[0].close()
    items.mkdir()
    texts.mkdir()
    for i in range(count):
        code = f"X01-003-{i // 10:05d}-{i % 10:04d}"
        (items / (code + ".md")).write_text(
            f'---\narchive_id: "{code}"\nfonds: "X01-003"\ntitle: "同名合成档案"\n'
            'date: "19360200"\nstatus: "仅编目"\nextent: 12\n---\n', encoding="utf8")
        (texts / (code + ".txt")).write_text("\f".join(
            f"<!-- page: 手录{p+1} -->\n合成档案第{i}件第{p+1}页，商会公报记录棉花价格。"
            for p in range(pages)), encoding="utf8")

    for src, text_only, action in [(items, False, "create"), (texts, True, "fill")]:
        for phase in ("plan", "apply", "replay"):
            start = time.perf_counter()
            result = import_archives(lib, src, text_only=text_only, batch_docs=100,
                                     dry_run=phase=="plan", expect_plan=plan if phase=="apply" else None)
            elapsed = time.perf_counter() - start
            if phase == "plan":
                plan = result["plan_hash"]
                submission = result["submission_id"]
            expected = {"skip" if phase == "replay" else action: count}
            if (result["actions"] != expected or result["error_count"]
                    or result["committed"] != (count if phase == "apply" else 0)):
                raise RuntimeError(result)
            emit({"action": action, "phase": phase, "documents": count, "seconds": round(elapsed, 2)})
        with closing(connect(lib / LIB_DB_NAME)) as conn:
            for table, expected in [
                ("documents", count), ("document_times", count), ("files", count * (1 + text_only)),
                ("document_versions", count * text_only), ("adopted_pages", count * pages * text_only),
                ("page_source_links", count * pages * text_only), ("edition_revisions", count * pages * text_only),
                ("adopted_page_labels", count * pages * text_only),
            ]:
                actual = conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                if actual != expected:
                    raise RuntimeError((table, actual, expected))
            if conn.execute("PRAGMA foreign_key_check").fetchone():
                raise RuntimeError("foreign_key_check")
        if search_total(lib, "棉花价格") != count * pages * text_only or search_total(lib, "同名合成档案"):
            raise RuntimeError("unexpected full-text matches")
        state = archive_status(lib, state="text" if text_only else "missing")
        if state["total"] != count:
            raise RuntimeError(state["counts"])
        after = 0
        documents = set()
        while True:
            receipt = archive_receipt(lib, submission_id=submission, after=after, limit=100)
            if receipt["status"] != "done" or receipt["committed"] != count:
                raise RuntimeError("incomplete archive receipt")
            for row in receipt["rows"]:
                if row["action"] != action or row["pages"] != pages * text_only:
                    raise RuntimeError("unexpected archive action")
                documents.add(row["uuid"])
            if not receipt["more"]:
                break
            after = receipt["next_after"]
        if len(documents) != count:
            raise RuntimeError("unexpected receipt coverage")
    emit({"verified": True, "pages": count * pages, "database_bytes": (lib / LIB_DB_NAME).stat().st_size})


def emit(data):
    try:
        import psutil
        mem = psutil.Process().memory_info()
        data["peak_working_set"] = getattr(mem, "peak_wset", None)
    except ImportError:
        pass
    print(json.dumps(data), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--documents", type=int, default=100)
    parser.add_argument("--pages", type=int, default=3)
    args = parser.parse_args()
    if args.documents < 1 or args.pages < 1:
        parser.error("documents and pages must be positive")
    scratch = PROJECT / ".tmp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch, prefix="archive-scale-") as folder:
        run(Path(folder), args.documents, args.pages)
