"""Benchmark ZIP ingestion, JSONL retrieval and optional snapshot roundtrip.

The only input is synthetic. There is deliberately no option for an existing
library. All data and service profiles live in one disposable run directory.
"""
from __future__ import annotations

import argparse
import base64
from contextlib import closing
import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.benchmark_reader import PipeClient
from src import bulk_ingest, doctor, reader, search, vector_search
from src.backup import backup, restore
from src.db import LIB_DB_NAME, connect, init_library
from src.snapshot_verify import verify_backup


def emit(event, **data):
    print(json.dumps({"event": event, **data}, ensure_ascii=False), flush=True)


def timed(event, function, *args, **kwargs):
    start = time.perf_counter()
    result = function(*args, **kwargs)
    emit(event, seconds=round(time.perf_counter() - start, 4))
    return result


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def build_zip(path, documents):
    base = ("船运日报本埠消息。会馆议定开办学堂，往来货船逐日登记，电报传至码头。"
            "各埠货价与漕运近况，摘录商会来文。南北诸路各设车站，秋收之后加开客车。")
    with zipfile.ZipFile(path, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=2) as archive:
        for i in range(1, documents + 1):
            parts = [f"# 合成期刊 {i:06d}"]
            for j in range(1, 17):
                parts.append(f"Page {j}")
                if i % 1000 == 0 or (j == 16 and i % 10 == 0):
                    continue
                hot = "关税。" * (1 + i % 3) if j % 3 == 0 else ""
                other = "江南制造局。" if j == 1 and i % 5 == 1 else ""
                rare = "火轮试航。uniquerare。" if i in (1, 501) and j == 3 else ""
                parts.append(f"{hot}{other}{rare}第{i}期{j}版。{base * 2} 本号{j}。journal word{i % 1000} stop")
            archive.writestr(f"报刊/{1880 + i % 100}-{i:06d}.txt", "\n".join(parts))


def ingest(lib, source, n, workers):
    init_library(lib)[0].close()
    recipe = {
        "page_marker_regex": r"^Page (\d+)$", "page_label_template": "第{1}版", "drop_preamble": True,
        "defaults": {"doc_type": "报纸", "pub_place": "上海", "source_archive": "合成资料", "tags": ["合成报刊"]},
        "rules": [{"name": "all", "regex": r"^(?P<year>\d+)-(?P<seq>\d+)\.txt$",
                   "title": "测试报纸 {seq}", "pub_year": "{year}", "identifier": "{seq}", "item_time": "{year}-01-03"}],
    }

    def progress(report):
        if report["docs_inserted"] % 1000 == 0:
            emit("progress", **report)

    options = dict(workers=workers, batch_docs=50, recipe_dict=recipe)
    result = timed("ingest", bulk_ingest.bulk_ingest, lib, source, progress_cb=progress, **options)
    require((result["docs_inserted"], result["pages_inserted"], result["failed_count"]) == (n, 16*n, 0), "ingest")
    repeat = timed("resume", bulk_ingest.bulk_ingest, lib, source, **options)
    require(repeat["skipped_dup"] == n and repeat["docs_inserted"] == 0 and not repeat["failed_count"], "dedup")
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        for table in ("files", "documents", "document_versions", "document_times"):
            require(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == n, table)
        for table in ("pages", "page_labels", "page_source_links", "page_parse_results", "edition_revisions", "pages_fts_docsize"):
            require(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 16*n, table)
        ids = {did: int(seq) for did, seq in conn.execute("SELECT id,identifier FROM documents")}
    require(set(ids.values()) == set(range(1, n+1)), "source-to-document mapping")
    emit("verified", documents=n, pages=16*n, database_bytes=(lib / LIB_DB_NAME).stat().st_size)
    return ids


def query(lib, runtime, ids):
    expected = {did: 5*(1 + i % 3) for did, i in ids.items() if i % 1000}
    n = len(ids)
    status = timed("coverage", vector_search.inspect_vector_status, lib)
    nonempty = 16*n - 15*(n // 1000) - n // 10
    require(status["coverage"]["eligiblePages"] == nonempty, "eligible pages")
    require(status["coverage"]["uncoveredDocs"] == len(expected), "eligible documents")
    host = PipeClient(runtime)
    try:
        opened = timed("open", host.rpc, "library.open", {"path": str(lib)}, timeout=20)
        generation = opened["generation"]
        params = dict(generation=generation, query={"keyword": "关税"}, limit=50)
        first = timed("first", host.rpc, "catalogue.query", params, timeout=20)
        require(set(first["ids"]) == expected.keys() and first["totalHits"] == 5*len(expected), "page addresses")
        annual = timed("year-filter", host.rpc, "catalogue.query", {
            **params, "query": {"keyword": "关税", "pubFrom": "1935", "pubTo": "1935"},
        }, timeout=20)
        require(set(annual["ids"]) == {d for d, i in ids.items() if i % 100 == 55}, "year filter")
        state = first["statistics"]
        if "pendingMask" in state:
            bits = base64.b64decode(state["pendingMask"])
            pending = [d for i, d in enumerate(first["ids"]) if bits[i//8] & (1 << (i % 8))]
        else:
            pending = state["pendingIds"]
        require(len(pending) == len(expected), "statistic targets")
        times, counts = [], {}
        for offset in range(0, len(pending), 250):
            start = time.perf_counter()
            batch = host.rpc("reader.analysis", {
                "generation": generation, "query": params["query"], "epoch": state["epoch"],
                "doc_ids": pending[offset:offset+250], "operation": "batch-summary",
            }, timeout=120)
            times.append(time.perf_counter() - start)
            counts.update({int(d): item["count"] for d, item in batch["counts"].items()})
        require(counts == expected, "per-document counts")
        emit("counts", batches=len(times), seconds=round(sum(times), 4),
             median_ms=round(statistics.median(times)*1000, 2), occurrences=sum(counts.values()))
        for desc in (True, False):
            result = timed("descending" if desc else "ascending", host.rpc, "catalogue.query",
                           {**params, "sort": "occurrences", "descending": desc}, timeout=20)
            ordered = sorted(sorted(expected), key=expected.get, reverse=desc)
            require(result["ids"] == ordered, "full order")
            require(result["statistics"]["totalOccurrences"] == sum(expected.values()), "global total")
    finally:
        host.close()


def catalogue_sorts(lib, runtime, ids):
    """Check the first unfiltered read and complete order against the ZIP recipe."""
    from src.catalogue_service import SORTS

    # The six-digit titles sort in source order. Every book has 16 recognized
    # pages and no vectors. Only all-blank books need no vectors at all.
    year = lambda did: ids[did] % 100
    metrics = {
        'id': lambda did: did, 'title': ids.__getitem__, 'year': year, 'itemTime': year,
        'vector': lambda did: ids[did] % 1000 == 0,
    }
    # All other fields are equal or absent, including result-only metrics
    # when restoring the sort with no search expression.
    order = sorted(ids)
    host = PipeClient(runtime)
    try:
        generation = host.rpc('library.open', {'path': str(lib)}, timeout=20)['generation']
        for key in ['ocr', 'pages', 'vector', *sorted(SORTS - {'ocr', 'pages', 'vector'})]:
            for desc in (True, False):
                expected = sorted(order, key=metrics[key], reverse=desc) if key in metrics else order
                params = dict(generation=generation, query={}, limit=100, sort=key, descending=desc,
                              sort_progress=True)
                durations, completed = [], 0
                while True:
                    start = time.perf_counter()
                    result = host.rpc('catalogue.query', params, timeout=20)
                    durations.append(time.perf_counter() - start)
                    if 'sortPending' not in result:
                        break
                    pending = result['sortPending']
                    require(not result['rows'] and not result['ids'], 'partial sort was published')
                    require(completed < pending['completed'] < pending['total'] == len(ids), 'sort progress')
                    completed = pending['completed']
                require(result['ids'] == expected and result['total'] == len(ids), f'{key} global order')
                require([doc['id'] for doc in result['rows']] == expected[:100], f'{key} first page')
                emit('catalogue-sort', key=key, descending=desc, parts=len(durations),
                     seconds=round(sum(durations), 4), max_request=round(max(durations), 4))
    finally:
        host.close()


def lifecycle(work, lib, n):
    for quick in (True, False):
        result = timed("quick" if quick else "deep", doctor.doctor, lib, quick=quick)
        require(result["ok"], result["errors"])
    snap = timed("backup", backup, lib, out_dir=work / "snapshots")
    require(snap["verified"], "snapshot self-check")
    require(timed("verify", verify_backup, snap["snapshot"])["valid"], "independent snapshot check")
    target = work / "restored"
    require(timed("restore", restore, target, snap["snapshot"])["restored"], "restore")
    with closing(connect(lib / LIB_DB_NAME)) as original, closing(connect(target / LIB_DB_NAME)) as restored:
        require(reader.library_uuid(original) == reader.library_uuid(restored), "library identity")
        for sql in ("SELECT id,uuid,identifier FROM documents ORDER BY id",
                    "SELECT id,uuid,head_revision_id,version_id,page_no FROM pages ORDER BY id"):
            from itertools import zip_longest
            require(all(a == b for a, b in zip_longest(original.execute(sql), restored.execute(sql))), "restored identity")
    require(search.search_total(target, "关税") == (n - n//1000)*5, "restored hits")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--documents", type=int, default=1000)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--maintenance", action="store_true")
    parser.add_argument("--sorts", action="store_true", help="核对全目全部内置排序的升降序、首页和完整 ID 顺序")
    args = parser.parse_args()
    if not 1 <= args.documents <= 200_000 or not 1 <= args.workers <= 32:
        parser.error("请使用 1–200000 篇和 1–32 个工作进程")
    scratch = ROOT / ".tmp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="corpus-", dir=scratch) as temp:
        work = Path(temp)
        runtime = work / "runtime"
        runtime.mkdir()
        os.environ.update(SK_RUNTIME_DIR=str(runtime), SK_TEMP_DIR=str(runtime), TMP=str(runtime), TEMP=str(runtime))
        source, lib = work / "corpus.zip", work / "lib"
        timed("build", build_zip, source, args.documents)
        ids = ingest(lib, source, args.documents, args.workers)
        query(lib, runtime, ids)
        if args.sorts:
            catalogue_sorts(lib, runtime, ids)
        if args.maintenance:
            lifecycle(work, lib, args.documents)
    emit("completed", verified=True)


if __name__ == "__main__":
    main()
