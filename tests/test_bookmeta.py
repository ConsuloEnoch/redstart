"""bookmeta 元数据源测试（FakeSession 注入，零网络）。

覆盖：两源解析 / 404 / 网络异常走回退 / 多源顺序 / 全源空结果 /
GoogleBooks 无 key 可用性 / 未知源名报错 / BookMeta 字段映射。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.bookmeta import fetch_meta, get_providers
from src.bookmeta.base import BookMeta, BookMetaError
from src.bookmeta.googlebooks import GoogleBooksProvider
from src.bookmeta.openlibrary import OpenLibraryProvider


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload  # None = 非 JSON body

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeSession:
    """按序返回预录响应；记录请求 URL/params。"""

    def __init__(self, responses):
        self._it = iter(responses)
        self.calls: list[dict] = []

    def get(self, url, params=None, timeout=None):
        self.calls.append({"url": url, "params": dict(params or {})})
        item = next(self._it)
        if isinstance(item, Exception):
            raise item
        return item


_OL_HIT = {"docs": [{
    "title": "Modern Shanghai", "author_name": ["Zhang, San", "Li, Si"],
    "publisher": ["Commercial Press", "Zhonghua Book Company"],
    "publish_place": ["Shanghai"], "first_publish_year": 1936,
    "isbn": ["9787532716654"]}]}

_GB_HIT = {"items": [{"volumeInfo": {
    "title": "晚清上海", "authors": ["李长莉"],
    "publisher": "中华书局", "publishedDate": "1996-12"}}]}


# ---------- OpenLibrary ----------

def test_openlibrary_isbn_hit():
    s = FakeSession([FakeResponse(payload=_OL_HIT)])
    m = OpenLibraryProvider(session=s).fetch(isbn="9787532716654")
    assert m.title == "Modern Shanghai"
    assert m.author == "Zhang, San, Li, Si"
    assert m.publisher == "Commercial Press"
    assert m.pub_place == "Shanghai"
    assert m.pub_year == "1936"
    assert m.source == "openlibrary"
    assert s.calls[0]["params"]["isbn"] == "9787532716654"


def test_openlibrary_title_query_params():
    s = FakeSession([FakeResponse(payload={"docs": []})])
    assert OpenLibraryProvider(session=s).fetch(title="晚清上海", author="李长莉") is None
    p = s.calls[0]["params"]
    assert p["title"] == "晚清上海" and p["author"] == "李长莉"


def test_openlibrary_404_and_network_error_return_none():
    assert OpenLibraryProvider(
        session=FakeSession([FakeResponse(404)])).fetch(isbn="x") is None
    assert OpenLibraryProvider(
        session=FakeSession([ConnectionError("boom")])).fetch(isbn="x") is None


def test_openlibrary_no_criteria_returns_none():
    assert OpenLibraryProvider(session=FakeSession([])).fetch() is None


# ---------- GoogleBooks ----------

def test_googlebooks_hit_no_key():
    s = FakeSession([FakeResponse(payload=_GB_HIT)])
    m = GoogleBooksProvider(session=s).fetch(isbn="9787532716654")
    assert m.title == "晚清上海"
    assert m.author == "李长莉"
    assert m.publisher == "中华书局"
    assert m.pub_year == "1996"
    assert m.pub_place == ""  # GoogleBooks 无出版地字段
    assert "key" not in s.calls[0]["params"]  # 无 key 不带参数


def test_googlebooks_key_attached():
    s = FakeSession([FakeResponse(payload={"items": []})])
    GoogleBooksProvider(api_key="AIza-test",
                        session=s).fetch(title="书名")
    assert s.calls[0]["params"]["key"] == "AIza-test"
    assert s.calls[0]["params"]["q"] == "intitle:书名"


def test_googlebooks_403_returns_none():
    assert GoogleBooksProvider(
        session=FakeSession([FakeResponse(403)])).fetch(isbn="x") is None


# ---------- 工厂与多源回退 ----------

def test_get_providers_default_order(tmp_path: Path):
    ps = get_providers(tmp_path)
    assert [p.name for p in ps] == ["openlibrary", "googlebooks"]


def test_get_providers_unknown_source_raises(tmp_path: Path):
    (tmp_path / "config.toml").write_text(
        '[bookmeta]\nsources = ["douban"]\n', encoding="utf-8")
    with pytest.raises(BookMetaError, match="未知元数据源"):
        get_providers(tmp_path)


def test_fetch_meta_fallback_first_miss(tmp_path: Path, monkeypatch):
    """openlibrary 未命中 → 回退 googlebooks 命中；tried 记录两源。"""
    import src.bookmeta as bm
    monkeypatch.setattr(bm, "get_providers", lambda lib: [
        OpenLibraryProvider(session=FakeSession([FakeResponse(payload={"docs": []})])),
        GoogleBooksProvider(session=FakeSession([FakeResponse(payload=_GB_HIT)])),
    ])
    meta, tried = fetch_meta(tmp_path, isbn="9787532716654")
    assert meta is not None and meta.title == "晚清上海"
    assert tried == ["openlibrary", "googlebooks"]


def test_fetch_meta_all_miss_returns_none_with_tried(tmp_path: Path, monkeypatch):
    """全源未命中：返回 (None, tried)——--fetch 的空结果提示依赖 tried。"""
    import src.bookmeta as bm
    monkeypatch.setattr(bm, "get_providers", lambda lib: [
        OpenLibraryProvider(session=FakeSession([FakeResponse(payload={"docs": []})])),
        GoogleBooksProvider(session=FakeSession([FakeResponse(payload={"items": []})])),
    ])
    meta, tried = fetch_meta(tmp_path, title="某内部资料汇编")
    assert meta is None
    assert tried == ["openlibrary", "googlebooks"]


# ---------- BookMeta 字段 ----------

def test_bookmeta_filled_fields_skips_empty():
    m = BookMeta(title="T", author="A", pub_year="1996")
    assert m.filled_fields() == {"title": "T", "author": "A", "pub_year": "1996"}
