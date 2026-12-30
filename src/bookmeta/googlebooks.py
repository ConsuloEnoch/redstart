"""Google Books 数据源（免费 key 可选；中文出版书覆盖较好，无出版地字段）。

接口：https://www.googleapis.com/books/v1/volumes?q=<query>[&key=<key>]
- ISBN：q=isbn:<isbn>
- 书名：q=intitle:<title>+inauthor:<author>
返回 items[0].volumeInfo：title / authors[] / publisher / publishedDate。
注意：GoogleBooks **不返回出版地**——pub_place 恒空，由用户或他源补。
"""
from __future__ import annotations

from ..log import get_logger
from .base import BookMeta, BookMetaProvider

_log = get_logger()

_BASE = "https://www.googleapis.com/books/v1/volumes"


class GoogleBooksProvider(BookMetaProvider):
    name = "googlebooks"

    def __init__(self, *, api_key: str = "", timeout: float = 15.0,
                 session=None) -> None:
        self.api_key = (api_key or "").strip()
        self.timeout = timeout
        if session is None:
            import requests
            session = requests.Session()
        self._session = session

    def fetch(self, *, isbn: str | None = None, title: str | None = None,
              author: str | None = None) -> BookMeta | None:
        if isbn:
            q = f"isbn:{isbn}"
        elif title:
            q = f"intitle:{title}"
            if author:
                q += f"+inauthor:{author}"
        else:
            return None
        params = {"q": q, "maxResults": "1", "country": "US"}
        if self.api_key:
            params["key"] = self.api_key
        try:
            resp = self._session.get(_BASE, params=params,
                                     timeout=self.timeout)
        except Exception as e:
            _log.info("googlebooks 网络失败: %s", e)
            return None
        if resp.status_code != 200:
            # 403 常见 = key 无效或配额尽；无 key 低配额也可能 429
            _log.info("googlebooks HTTP %d", resp.status_code)
            return None
        items = (resp.json() or {}).get("items") or []
        if not items:
            return None
        info = items[0].get("volumeInfo") or {}
        authors = info.get("authors") or []
        return BookMeta(
            title=str(info.get("title") or ""),
            author=", ".join(str(a) for a in authors[:3]),
            publisher=str(info.get("publisher") or ""),
            pub_place="",  # GoogleBooks 无出版地字段
            pub_year=str(info.get("publishedDate") or "")[:4],
            isbn=str(isbn or ""),
            source=self.name,
        )
