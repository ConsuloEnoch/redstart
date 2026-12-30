"""Shared, trusted model contracts and engine/protocol registry."""
from .contracts import Capabilities, EmbeddingResult, ModelError, ParseRequest, ParseResult, ProcessingCancelled

__all__ = ['Capabilities', 'EmbeddingResult', 'ModelError', 'ParseRequest', 'ParseResult', 'ProcessingCancelled']
