"""图书元数据源抽象：ISBN / 书名查询出版信息（v0.3.2 自动注入用）。

定位与预期（计划 §9 已向用户明示）：OpenLibrary / GoogleBooks 对民国出版物、
内部资料、档案汇编、政协文史资料等主力史料类型**基本查不到**——本层是
"能查到就赚"的辅助，`sk meta --manual` 手动向导才是主路径。

结构仿 src/llm/：Protocol + 具体源 + 注册表工厂，未来可挂豆瓣/国图等。
所有源接受 session= 注入（测试零网络），带超时；单源失败返回 None 不抛出
（多源回退由调用方编排），只有配置错误才抛 BookMetaError。
"""
from __future__ import annotations

from dataclasses import dataclass


class BookMetaError(RuntimeError):
    """配置/构造错误（如未知源名）；网络失败不算——返回 None 走回退。"""


@dataclass
class BookMeta:
    """对齐 documents 元数据列（author/publisher/pub_place/pub_year/isbn）。"""
    title: str = ""
    author: str = ""        # 逗号分隔文本（与 documents.author 同形）
    publisher: str = ""
    pub_place: str = ""
    pub_year: str = ""      # 文本（"1996" / "1996-12"），入 documents.pub_year
    isbn: str = ""
    source: str = ""        # 来源名（写 documents.meta_source）

    def filled_fields(self) -> dict:
        """非空字段（回填时跳过空值；title 恒非空由源保证）。"""
        return {k: v for k, v in {
            "title": self.title, "author": self.author,
            "publisher": self.publisher, "pub_place": self.pub_place,
            "pub_year": self.pub_year, "isbn": self.isbn,
        }.items() if v}


class BookMetaProvider:
    """元数据源协议。fetch 返回 None = 未命中（不抛错），由调用方换源。"""

    name: str

    def fetch(self, *, isbn: str | None = None, title: str | None = None,
              author: str | None = None) -> BookMeta | None:
        raise NotImplementedError
