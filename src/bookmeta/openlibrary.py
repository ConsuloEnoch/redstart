"""OpenLibrary 数据源（免 key，国际书为主，中文史料覆盖低）。

接口：https://openlibrary.org/search.json（GET）
- ISBN 查询：?isbn=<isbn>
- 书名查询：?title=<title>&author=<author>&limit=1
返回 docs[]：title / author_name[] / publisher[] / publish_place[] /
first_publish_year / isbn[]。
"""
from __future__ import annotations

from ..log import get_logger
from .base import BookMeta, BookMetaProvider

_log = get_logger()

_BASE = "https://openlibrary.org/search.json"


class OpenLibraryProvider(BookMetaProvider):
    name = "openlibrary"

    def __init__(self, *, timeout: float = 15.0, session=None) -> None:
        self.timeout = timeout
        if session is None:
            import requests
            session = requests.Session()
        self._session = session

    def fetch(self, *, isbn: str | None = None, title: str | None = None,
              author: str | None = None) -> BookMeta | None:
        params: dict[str, str] = {"limit": "1"}
        if isbn:
            params["isbn"] = isbn
        elif title:
            params["title"] = title
            if author:
                params["author"] = author
        else:
            return None
        try:
            resp = self._session.get(_BASE, params=params,
                                     timeout=self.timeout)
        except Exception as e:  # 网络失败 = 未命中，走多源回退
            _log.info("openlibrary 网络失败: %s", e)
            return None
        if resp.status_code != 200:
            _log.info("openlibrary HTTP %d", resp.status_code)
            return None
        docs = (resp.json() or {}).get("docs") or []
        if not docs:
            return None
        d = docs[0]
        authors = d.get("author_name") or []
        publishers = d.get("publisher") or []
        places = d.get("publish_place") or []
        return BookMeta(
            title=str(d.get("title") or ""),
            author=", ".join(str(a) for a in authors[:3]),
            publisher=str(publishers[0]) if publishers else "",
            pub_place=str(places[0]) if places else "",
            pub_year=str(d.get("first_publish_year") or ""),
            isbn=str(isbn or ""),
            source=self.name,
        )
