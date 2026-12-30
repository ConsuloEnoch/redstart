"""Model interfaces; importing contracts never loads an inference SDK."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Protocol


class ModelError(ValueError):
    pass


class ProcessingCancelled(ModelError):
    pass


class ParserDeferred(ModelError):
    """Not sent. Remains eligible for explicit continuation, not a bad page."""


@dataclass(frozen=True)
class Capabilities:
    parse_image: bool = False
    file_pages: bool = False
    blocks: bool = False
    embed_documents: bool = False
    embed_query: bool = False
    full_text: bool = False
    thread_safe: bool = False
    cancellation: bool = False
    retry_safe: bool = True

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict | None) -> 'Capabilities':
        fields = cls.__dataclass_fields__
        return cls(**{key: item for key, item in (value or {}).items()
                      if key in fields and type(item) is bool})


@dataclass
class ParseResult:
    # Keep these first three fields compatible with the existing PageResult.
    text: str
    conf: float | None = None
    blocks: list[dict] = field(default_factory=list)
    engine: str | None = None
    source: dict | None = None
    page_size: list[float] | None = None
    metadata: dict = field(default_factory=dict)
    status: str = 'done'
    error: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class ParseRequest:
    path: str
    pages: list[int] = field(default_factory=lambda:[1])
    image_path: str | None = None
    source: dict = field(default_factory=dict)


@dataclass
class EmbeddingResult:
    vectors: list[list[float]]
    dim: int
    space_id: str
    source: dict = field(default_factory=dict)
    metadata: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


class Parser(Protocol):
    name: str
    capabilities: Capabilities

    def parse_image(self, image_path: str) -> ParseResult: ...
    def close(self) -> None: ...


class RawEmbedding(Protocol):
    capabilities: Capabilities

    def raw(self, texts: list[str], query: bool = False): ...
    def close(self) -> None: ...
