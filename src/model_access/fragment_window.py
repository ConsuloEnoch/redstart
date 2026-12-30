"""Bound the prepared uploads and response bodies of a selected OCR source."""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import FIRST_COMPLETED, wait
from contextlib import suppress
import json
from pathlib import Path
import shutil

from .contracts import ModelError, ParserDeferred, ProcessingCancelled

# Per parser. One unsplit trial file may transiently be larger. Download,
# decoding and the original are independent of this upload budget.
UPLOAD_WINDOW_BYTES = 256 * 1024 * 1024
RESERVE_BYTES = 32 * 1024 * 1024


def remove_fragment(part):
    # Never unlink an image original or a remote-only recovery descriptor.
    if part.get('temporary'):
        with suppress(OSError):
            Path(part['path']).unlink(missing_ok=True)


def _failure(error):
    # A retained exception traceback could hold every source, response and
    # future in this window. Preserve the public exception type and fields.
    if isinstance(error, ModelError):
        clean = Exception.__new__(type(error))
        Exception.__init__(clean, *error.args)
        clean.__dict__.update(error.__dict__)
        return clean
    return ModelError(f'读取解析分片失败（{type(error).__name__}）。')


class FragmentWindow:
    """Single producer (the document runner), multiple bounded HTTP workers."""

    def __init__(self, parser, source, wanted, cached, parts):
        self.parser = parser
        self.source = source
        self.wanted = set(wanted)
        self.records = cached  # physical page -> persistent request id
        self.errors = {}
        self.local_failures = []
        self.parts = parts
        self.active = {}
        self.buffer = OrderedDict()
        self.upload_bytes = 0
        self.exhausted = False
        self.deferred = None
        self.peak_files = self.peak_bytes = 0

    def _remember(self, request, values):
        self.buffer[request] = values
        self.buffer.move_to_end(request)
        while len(self.buffer) > self.parser.parallelism:
            self.buffer.popitem(last=False)

    def _run(self, part, row):
        try:
            return self.parser._execute(self.source,part,row)
        finally:
            remove_fragment(part)

    def _stop(self, exc):
        self.deferred = _failure(exc)
        self.exhausted = True
        self.parts.close()

    def fill(self):
        """Reserve a worst-case next upload, back off until another is released."""
        while not self.exhausted and len(self.active) < self.parser.parallelism:
            if self.active and self.upload_bytes + self.parser.max_bytes > UPLOAD_WINDOW_BYTES:
                break
            try:
                self.parser.check_control(self.source)
                part, row = next(self.parts)
            except StopIteration:
                self.exhausted = True
                break
            except ProcessingCancelled:
                raise
            except OSError:
                self._stop(ParserDeferred('读取原件或写入分片失败，请核对磁盘和文件后继续原任务。'))
                break
            except Exception as exc:
                self._stop(exc)
                break
            if 'error' in part:
                self.errors.update((n, ModelError(part['error'])) for n in part['source_pages'])
                self.local_failures.extend(part['source_pages'])
                # Yield the failed page as promptly as a completed future.
                break
            try:
                future = self.parser._pool.submit(self._run,part,row)
            except BaseException:
                remove_fragment(part)
                raise
            size = part.get('bytes',0) if part.get('temporary') else 0
            # A recovered remote batch may include pages outside the current
            # selection. Decode the original mapping, publish only what we own.
            self.active[future] = (row['id'],part.get('selected_pages',part['source_pages']),size)
            self.upload_bytes += size
            self.peak_files = max(self.peak_files, len(self.active))
            self.peak_bytes = max(self.peak_bytes, self.upload_bytes)

    def _collect(self, future):
        key, pages, size = self.active.pop(future)
        self.upload_bytes -= size
        try:
            values = future.result()
        except ProcessingCancelled:
            raise
        except ParserDeferred as exc:
            self._stop(exc)
        except Exception as exc:
            clean = _failure(exc)
            self.errors.update((n,clean) for n in pages if n in self.wanted and n not in self.records)
        else:
            self._remember(key,values)
            self.records.update((n,key) for n in pages if n in self.wanted and n not in self.records)
        return pages

    def _ready(self, *, cooperative=False):
        if not self.active:
            return ()
        while True:
            done,_ = wait(self.active,timeout=.2,return_when=FIRST_COMPLETED)
            if done:
                return done
            # A pending request must not keep the document from pausing.
            self.parser.check_control(self.source, wait_only=not cooperative)

    def ready(self, pages):
        remaining = set(pages).intersection(self.wanted)
        for number in sorted(remaining.intersection(self.records)):
            remaining.remove(number)
            yield number
        while remaining:
            self.fill()
            while self.local_failures:
                number=self.local_failures.pop()
                if number in remaining:
                    remaining.remove(number)
                    yield number
            if not self.active:
                if not self.exhausted:
                    continue
                if remaining and self.deferred:
                    raise _failure(self.deferred)
                break
            for future in self._ready(cooperative=True):
                for number in self._collect(future):
                    if number in remaining and (number in self.records or number in self.errors):
                        remaining.remove(number)
                        yield number
        yield from sorted(remaining)

    def get(self, page):
        if page not in self.wanted:
            raise ModelError('该物理页不在本次选定解析范围内。')
        while page not in self.records and page not in self.errors:
            # A submitted sibling can finish while the requested fragment
            # is polling. Do not block delivery of that in-flight response
            # on the pause gate for a future, unsubmitted fragment.
            if not any(page in item[1] for item in self.active.values()):
                self.fill()
            if page in self.errors:
                break
            if not self.active:
                if not self.exhausted:
                    continue
                if self.deferred:
                    raise _failure(self.deferred)
                raise ModelError('解析分片未覆盖选定物理页。')
            for future in self._ready():
                self._collect(future)
        if page in self.errors:
            raise _failure(self.errors[page])
        key = self.records[page]
        if key not in self.buffer:
            row = self.parser.store.get(key)
            if not row or row['state'] != 'done' or not row['result_json']:
                raise ModelError('解析结果缺失，请核对历史任务。')
            self._remember(key, json.loads(row['result_json']))
        values = self.buffer[key]
        if str(page) not in values:
            raise ModelError('解析结果缺少选定物理页。')
        return self.parser._page_result(values[str(page)],self.source,page)

    def close(self):
        self.parts.close()
        self.buffer.clear()
        self.active.clear()


def reserve_temp(directory, max_bytes):
    if shutil.disk_usage(directory).free < RESERVE_BYTES + max_bytes:
        raise ParserDeferred('解析临时目录的可用空间不足，已停止准备新分片。释放空间后继续原任务。')
