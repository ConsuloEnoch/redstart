"""批量作业框架测试：预检报告、作业落库、进度计数、单页重试、取消标记。"""
from __future__ import annotations

from pathlib import Path

import pytest

from src import repo
from src.db import LIB_DB_NAME, connect, init_library
from src.ingest import ingest
from src.jobs import (cancel_job, create_job, finish_job, job_detail,
                      list_jobs, preflight, sync_job_counts)
from src.ocr.base import PageResult
from src.ocr.mock import MockEngine


@pytest.fixture()
def library(tmp_path: Path) -> Path:
    lib = tmp_path / "合成资料库"
    conn, ran = init_library(lib)
    conn.close()
    assert ran == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]
    return lib


def _drop(library: Path, rel: str, content: bytes | str) -> Path:
    p = library / "consume" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        p.write_bytes(content)
    else:
        p.write_text(content, encoding="utf-8")
    return p


def test_preflight_classifies_new_dup_unsupported(library: Path):
    _drop(library, "新史料_1.jpg", b"new-1")
    _drop(library, "舊史料_1.jpg", b"will-dup")
    ingest(library, MockEngine())
    # 已入库内容再放一份（不同文件名）→ 重复；.doc → 不支持
    _drop(library, "重複_1.jpg", b"will-dup")
    _drop(library, "不支持.doc", b"legacy")

    rep = preflight(library)
    s = rep.summary()
    assert s["new"] == 0
    assert s["duplicate"] == 1
    assert s["unsupported"] == 1
    assert s["pending_pages_in_library"] == 0
    assert rep.dup_files[0][0] == "重複_1"       # unit 标题
    assert rep.unsupported[0][1].endswith("不支持.doc")


def test_preflight_counts_pending_pages(library: Path):
    _drop(library, "待處理_1.jpg", b"pending-1")
    # 不跑 ingest，直接手放占位页模拟中断现场
    conn = connect(library / LIB_DB_NAME)
    with conn:
        did = conn.execute(
            "INSERT INTO documents(title) VALUES ('待處理_1')").lastrowid
        conn.execute(
            "INSERT INTO pages(document_id, page_no) VALUES (?, 1)", (did,))
    conn.close()
    rep = preflight(library)
    assert rep.summary()["pending_pages_in_library"] == 1


def test_ingest_records_job_items(library: Path):
    _drop(library, "甲史料_1.jpg", b"a-1")
    _drop(library, "乙史料_1.jpg", b"b-1")
    job_id = create_job(library, "ingest", engine="mock-1",
                        params={"engine": "mock"})
    summary = ingest(library, MockEngine(), job_id=job_id)
    assert summary["files_in"] == 2

    finish_job(library, job_id, "done")
    d = job_detail(library, job_id)
    j, items = d["job"], d["items"]
    assert j["status"] == "done"
    assert j["total_items"] == 2 and j["done_items"] == 2
    assert {it["status"] for it in items} == {"done"}
    # 成功项回填了 document_id
    assert all(it["document_id"] for it in items)
    # job list 可见
    assert list_jobs(library)[0]["id"] == job_id


def test_ingest_job_marks_dup_and_failed_items(library: Path):
    _drop(library, "丙史料_1.jpg", b"c-1")
    ingest(library, MockEngine())  # 第一次入库
    _drop(library, "丙史料_1.jpg", b"c-1")     # 重复
    _drop(library, "丁史料_1.doc", b"legacy")  # 不支持
    job_id = create_job(library, "ingest", engine="mock-1")
    ingest(library, MockEngine(), job_id=job_id)
    finish_job(library, job_id, "done")

    d = job_detail(library, job_id)
    by_status = {it["status"]: it for it in d["items"]}
    assert by_status["skipped"]["reason"] == "dup"
    assert "unsupported" in by_status["failed"]["reason"]
    assert d["job"]["skipped_items"] == 1 and d["job"]["failed_items"] == 1


def test_cancel_job_only_for_unfinished(library: Path):
    job_id = create_job(library, "ingest", engine="mock-1")
    r = cancel_job(library, job_id)
    assert r["cancelled"] is True
    # 已终态（cancelled）再取消 → 拒绝
    r2 = cancel_job(library, job_id)
    assert r2["cancelled"] is False
    # 不存在的作业
    assert cancel_job(library, 999)["cancelled"] is False


class FlakyEngine:
    """第一次 OCR 必失败，第二次成功——验证单页重试一次。"""
    name = "flaky-1"
    calls: dict[str, int] = {}

    def ocr_image(self, image_path: str) -> PageResult:
        self.calls[image_path] = self.calls.get(image_path, 0) + 1
        if self.calls[image_path] == 1:
            raise RuntimeError("模拟 OCR 抖动")
        return PageResult(text="重試後的成功文本", conf=0.99)


def test_page_retry_once_then_success(library: Path):
    _drop(library, "戊史料_1.jpg", b"e-1")
    summary = ingest(library, FlakyEngine())
    assert summary["files_in"] == 1
    conn = connect(library / LIB_DB_NAME)
    rows = conn.execute(
        "SELECT ocr_text, ocr_status FROM pages").fetchall()
    conn.close()
    assert rows[0]["ocr_status"] == "done"
    assert "重試後的成功文本" in rows[0]["ocr_text"]


class AlwaysFailEngine:
    name = "always-fail"

    def ocr_image(self, image_path: str) -> PageResult:
        raise RuntimeError("模拟永久失败")


def test_page_retry_exhausted_marks_failed(library: Path):
    _drop(library, "己史料_1.jpg", b"f-1")
    ingest(library, AlwaysFailEngine())
    conn = connect(library / LIB_DB_NAME)
    rows = conn.execute("SELECT ocr_status FROM pages").fetchall()
    conn.close()
    assert rows[0]["ocr_status"] == "failed"  # 失败隔离，不炸批次
