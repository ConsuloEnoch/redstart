"""元数据源工厂：按 config [bookmeta].sources 顺序构建（多源回退）。

注册表 dict 留扩展位——未来豆瓣/国图等源实现 BookMetaProvider 后
注册进来即可，无需改调用方。
"""
from __future__ import annotations

from .base import BookMeta, BookMetaError, BookMetaProvider
from .googlebooks import GoogleBooksProvider
from .openlibrary import OpenLibraryProvider

_REGISTRY: dict[str, type] = {
    "openlibrary": OpenLibraryProvider,
    "googlebooks": GoogleBooksProvider,
}


def get_providers(library) -> list[BookMetaProvider]:
    """按配置顺序构建源列表；未知源名抛 BookMetaError（配置错误要暴露）。"""
    from ..config import load_config
    cfg = load_config(library).get("bookmeta") or {}
    names = cfg.get("sources") or ["openlibrary", "googlebooks"]
    providers: list[BookMetaProvider] = []
    for n in names:
        cls = _REGISTRY.get(n)
        if cls is None:
            raise BookMetaError(
                f"未知元数据源: {n}（可选: {'、'.join(_REGISTRY)}）")
        if n == "googlebooks":
            providers.append(GoogleBooksProvider(
                api_key=cfg.get("google_books_api_key", "")))
        else:
            providers.append(cls())
    return providers


def fetch_meta(library, *, isbn: str | None = None, title: str | None = None,
               author: str | None = None) -> tuple[BookMeta | None, list[str]]:
    """多源回退查询。返回 (命中结果或 None, 试过的源名列表)。

    源名列表无论命中与否都返回——--fetch 的空结果提示要展示"试过哪些源"。
    """
    tried: list[str] = []
    for p in get_providers(library):
        tried.append(p.name)
        meta = p.fetch(isbn=isbn, title=title, author=author)
        if meta is not None and meta.title:
            return meta, tried
    return None, tried
