"""Bounded inference for one run. The owning thread alone touches SQLite."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager

from .model_access.contracts import ModelError, ProcessingCancelled


def batch_size(embedder):
    caps = embedder.service.get('capabilities') or {}
    limit = caps.get('max_batch', caps.get('max_batch_size', caps.get('batch_size', 1)))
    return max(1, min(64, int(limit)))


def stops_requests(error):
    return (isinstance(error, ProcessingCancelled) or getattr(error, 'temporarily_unavailable', False)
            or getattr(error, 'service_blocked', False))


class BatchEncoder:
    """Probe with useful work first, then fill only the available window.

    CloudHTTP still enforces process-wide quotas, backoff and cancellation.
    A source error blocks new submissions. Already returned results are handed
    back to the caller even when a sibling failed.
    """
    def __init__(self, embedder):
        self.embedder = embedder
        self.size = batch_size(embedder)
        caps = embedder.service.get('capabilities') or {}
        runtime = embedder.service.get('runtime') or caps.get('runtime_defaults') or {}
        provider = getattr(embedder, 'raw_provider', None)
        safe = getattr(getattr(provider, 'capabilities', None), 'thread_safe', False)
        self.limit = min(4, max(1, int(runtime.get('concurrency', 1)))) if safe else 1
        self.pool = None
        self.warm = False

    def close(self):
        if self.pool is not None:
            self.pool.shutdown(wait=True, cancel_futures=True)

    def _encode(self, batch):
        try:
            return self.embedder.embed_passages([row['text'] for row in batch]), None
        except ModelError as exc:
            return None, exc

    @contextmanager
    def responses(self, rows, *, stopped, checkpoint):
        pending = {}
        try:
            yield self._responses(rows, stopped, checkpoint, pending)
        finally:
            # Do not change the embedder's control callback or release the
            # source lease while another request for that source is running.
            for future in pending:
                future.cancel()
            if pending:
                wait(pending)

    def _responses(self, rows, stopped, checkpoint, pending):
        start = 0
        blocked = False
        while pending or (start < len(rows) and not blocked):
            if stopped():
                blocked = True
            if not blocked and not pending and (
                    not self.warm or self.limit == 1 or len(rows) - start <= self.size):
                if not checkpoint():
                    break
                batch = rows[start:start + self.size]
                start += len(batch)
                vectors, error = self._encode(batch)
                self.warm = error is None
                blocked = stops_requests(error)
                yield batch, vectors, error
                continue
            while not blocked and start < len(rows) and len(pending) < self.limit:
                if not checkpoint():
                    blocked = True
                    break
                if self.pool is None:
                    self.pool = ThreadPoolExecutor(max_workers=self.limit, thread_name_prefix='embedding')
                batch = rows[start:start + self.size]
                start += len(batch)
                pending[self.pool.submit(self._encode, batch)] = batch
            if not pending:
                break
            done, _ = wait(pending, timeout=.15, return_when=FIRST_COMPLETED)
            if not done:
                # A paused cloud worker cannot yield the document's slot.
                # Acknowledge the pause from the owning thread too.
                if not blocked and not checkpoint():
                    blocked = True
                continue
            for future in done:
                batch = pending.pop(future)
                vectors, error = future.result()
                if stops_requests(error):
                    blocked = True
                    self.warm = False
                yield batch, vectors, error
