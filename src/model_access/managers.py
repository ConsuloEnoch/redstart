"""Stable parsing and page-embedding operations over engine/protocol adapters."""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from .contracts import Capabilities, EmbeddingResult, ModelError, ParseRequest, ParseResult, ProcessingCancelled
from .normalizers import normalize_result
from .registry import capabilities_for, descriptor


class ParserManager:
    def __init__(self, settings: dict, adapter):
        self.settings = settings
        self.adapter = adapter
        self.capabilities = capabilities_for(settings['adapter'], 'vision')
        self.name = adapter.name
        self.device = getattr(adapter, 'device', 'remote')
        self.render_dpi = settings.get('render_dpi', 300)
        self.retry_safe = self.capabilities.retry_safe
        self.diagnostics = getattr(adapter, 'diagnostics', {})
        self._source = None
        self._control = None

    def supports(self, format: str) -> bool:
        format = format.lower().lstrip('.')
        return self.capabilities.file_pages or self.capabilities.parse_image if format == 'pdf' else self.capabilities.parse_image if format in {'image', 'png', 'jpg', 'jpeg', 'tif', 'tiff', 'bmp', 'webp'} else False

    def parse_image(self, image_path):
        if not self.capabilities.parse_image:
            raise ModelError('所选解析器不支持图片。')
        self._image_path = image_path
        return normalize_result(self.adapter.ocr_image(image_path), engine=self.name)

    ocr_image = parse_image

    def ocr_file_page(self, file, page):
        if not self.capabilities.file_pages:
            raise ModelError('所选解析器不支持整文件分页解析。')
        return normalize_result(self.adapter.ocr_file_page(file, page), engine=self.name)

    def prepare_pages(self, file, pages):
        if self.capabilities.file_pages:
            self.adapter.configure_file(file, pages)

    configure_file = prepare_pages

    def set_control(self, callback):
        self._control = callback
        if self.capabilities.cancellation and hasattr(self.adapter, 'set_control'):
            if callback is None:self.adapter.set_control(None);return
            def original(args):return self._source or (args[0] if args else getattr(self, '_image_path', None))
            def gate(*args):return callback(original(args))
            cancel_only=getattr(callback,'cancel_only',callback)
            gate.cancel_only=lambda *args:cancel_only(original(args))
            self.adapter.set_control(gate)

    def bind_source(self, source):
        """Bind rendered images to their original file's pause/cancel checkpoint."""
        self._source = source

    def close(self):
        self.adapter.close()

    def parse(self, request:ParseRequest, snapshot=None, control=None):
        """Stream source pages, rendering PDFs for image-only adapters as needed."""
        if not isinstance(request,ParseRequest) or not isinstance(request.pages,(list,tuple)) or not request.pages or any(type(page) is not int or page<1 for page in request.pages):
            raise ModelError('解析请求须提供路径与正整数源页号。')
        if len(set(request.pages))!=len(request.pages):raise ModelError('解析请求不得重复声明源页号。')
        if not isinstance(request.path,(str,Path)) or not str(request.path):raise ModelError('解析请求须提供有效源路径。')
        if not isinstance(request.source,dict):raise ModelError('解析请求来源必须是对象。')
        self.bind_source(request.path)
        if control is not None:
            gate=lambda source:bool(control())
            gate.cancel_only=lambda source:bool(getattr(control,'cancel_only',control)())
            self.set_control(gate)
        if request.image_path and len(request.pages)!=1:
            raise ModelError('外部已渲染图片仅能对应一个源页。')
        is_pdf=Path(request.path).suffix.lower()=='.pdf'
        if not is_pdf and not self.capabilities.file_pages and len(request.pages)!=1:
            raise ModelError('图片解析请求仅支持一个已渲染源页。')

        def stamp(result,page):
            result.source=dict(result.source or {})|dict(request.source)|{'page_no':page}
            if snapshot is not None:result.metadata['profile_snapshot']=snapshot.get('id') if isinstance(snapshot,dict) else str(snapshot)
            return result

        def failure(page,exc):
            message=str(exc) if isinstance(exc,ModelError) else f'解析失败（{type(exc).__name__}），请检查模型环境与请求。'
            return stamp(ParseResult('',engine=self.name,status='error',error=message),page)

        def stopped(page):
            return stamp(ParseResult('',engine=self.name,status='cancelled'),page)

        def parse_page(page,image=None):
            try:
                result=self.parse_image(image) if image is not None else self.ocr_file_page(request.path,page)
                return stamp(result,page)
            except ProcessingCancelled:
                return stopped(page)
            except Exception as exc:
                return failure(page,exc)

        # Honor cancellation before opening, rendering or uploading the source.
        try:
            if control is not None and not control():
                yield stopped(request.pages[0]);return
        except Exception as exc:
            for page in request.pages:yield failure(page,exc)
            return

        total=None
        if is_pdf:
            from ..ocr.pdf import page_count
            try:total=page_count(request.path)
            except Exception as exc:
                for page in request.pages:yield failure(page,exc)
                return

        if is_pdf and not request.image_path and not self.capabilities.file_pages:
            from ..ocr.pdf import render_pages
            try:renderer=render_pages(request.path,dpi=self.render_dpi)
            except Exception as exc:
                for page in request.pages:yield failure(page,exc)
                return
            render_error=None
            try:
                # The renderer streams in physical-page order. Unrequested
                # pages are never sent to the model, and images remain valid
                # until their page result has been consumed.
                for page in sorted(request.pages):
                    try:
                        if control is not None and not control():yield stopped(page);return
                        if page>total:
                            yield failure(page,ModelError('请求源页号超出 PDF 页面范围。'));continue
                        if render_error is not None:
                            yield failure(page,render_error);continue
                        while True:
                            if control is not None and not control():yield stopped(page);return
                            physical,image=next(renderer)
                            if physical==page:break
                        yield parse_page(page,image)
                    except Exception as exc:
                        render_error=exc
                        yield failure(page,exc)
            finally:
                renderer.close()
            return

        if self.capabilities.file_pages and not request.image_path:
            try:
                wanted=[page for page in request.pages if total is None or page<=total]
                if wanted:self.prepare_pages(request.path,wanted)
                if control is not None:self.set_control(lambda file:bool(control()))
            except Exception as exc:
                for page in request.pages:yield failure(page,exc)
                return
        for page in request.pages:
            try:
                if control is not None and not control():yield stopped(page);return
                if total is not None and page>total:
                    yield failure(page,ModelError('请求源页号超出 PDF 页面范围。'));continue
                image=request.image_path or (request.path if not self.capabilities.file_pages else None)
                yield parse_page(page,image)
            except Exception as exc:
                yield failure(page,exc)


def chunks(text: str, max_tokens: int, *, overhead: int = 16) -> list[str]:
    # UTF-8 bytes conservatively bound byte/BPE/WordPiece tokens. Prefixes and
    # model prompts use the same budget; no adapter may silently discard a tail.
    budget = max_tokens - overhead
    if budget < 4:
        raise ModelError('查询／文档提示词占满模型输入上限，请增大上限或缩短提示词。')
    result, part, size = [], [], 0
    for char in text:
        length = len(char.encode('utf-8'))
        if part and size + length > budget:
            result.append(''.join(part)); part = []; size = 0
        part.append(char); size += length
    if part:
        result.append(''.join(part))
    return result


class EmbeddingManager:
    full_text = True
    capabilities = Capabilities(embed_documents=True, embed_query=True,
                                full_text=True, thread_safe=True, cancellation=True)

    def __init__(self, settings: dict, raw_provider):
        from ..processing import vector_space
        self.s = settings
        self.raw_provider = raw_provider
        self.dim = settings['dim']
        self.name = vector_space(settings)
        self.device = getattr(raw_provider, 'device', 'remote')
        self.diagnostics = getattr(raw_provider, 'diagnostics', {})
        self._cancel = None

    def _page(self, text, query=False):
        from ..processing import validate_vectors
        prefix = self.s.get('query_prefix' if query else 'document_prefix', '')
        options = self.s.get('options', {})
        prompt = options.get('query_prompt' if query else 'document_prompt', '')
        prompt_bytes = getattr(self.raw_provider, 'prompt_bytes', {}).get('query' if query else 'document', len(prompt.encode('utf-8')))
        limit = min(self.s['max_tokens'], getattr(self.raw_provider, 'max_tokens', self.s['max_tokens']))
        parts = chunks(text, limit, overhead=16 + len(prefix.encode('utf-8')) + prompt_bytes)
        if not parts:
            raise ModelError('空正文不生成向量。')
        batch = self.s.get('batch_size', 16)
        concurrency = self.s.get('concurrency', 1)
        batches = [parts[index:index + batch] for index in range(0, len(parts), batch)]
        ordered = {}

        def cancelled():
            callback=getattr(self._cancel,'cancel_only',self._cancel)
            return bool(callback and callback())

        def raw(items):
            return self.raw_provider.raw([prefix + item for item in items], query=query)

        if descriptor(self.s['adapter'], 'embedding')['execution'] == 'python' or concurrency == 1:
            for index, items in enumerate(batches):
                if cancelled():
                    raise ProcessingCancelled('向量化已取消，未提交当前页不完整向量。')
                ordered[index] = raw(items)
        else:
            with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix='sk-embedding') as executor:
                iterator = iter(enumerate(batches)); pending = {}
                while True:
                    if cancelled():
                        for future in pending:
                            future.cancel()
                        raise ProcessingCancelled('向量化已取消，未提交当前页不完整向量。')
                    while len(pending) < concurrency:
                        try:
                            index, items = next(iterator)
                        except StopIteration:
                            break
                        pending[executor.submit(raw, items)] = index
                    if not pending:
                        break
                    completed, _ = wait(pending, timeout=.1, return_when=FIRST_COMPLETED)
                    for future in completed:
                        ordered[pending.pop(future)] = future.result()
        values = [v for index in sorted(ordered) for v in ordered[index]]
        checked = validate_vectors(values, len(parts), self.dim)
        import numpy as np
        return validate_vectors([checked.mean(axis=0, dtype=np.float64)], 1, self.dim)[0]

    def embed_documents(self, texts):
        return [self._page(text) for text in texts]

    embed_passages = embed_documents

    def embed_query(self, text):
        return self._page(text, True)

    def close(self):
        self.raw_provider.close()

    def set_cancel(self, callback):
        self._cancel = callback
        if hasattr(self.raw_provider, 'set_control'):
            gate=lambda *args:not bool(callback and callback())
            cancel_only=getattr(callback,'cancel_only',callback)
            gate.cancel_only=lambda *args:not bool(cancel_only and cancel_only())
            self.raw_provider.set_control(gate)

    def encode_documents(self,texts)->EmbeddingResult:
        values=self.embed_documents(texts)
        return EmbeddingResult([value.tolist() for value in values],self.dim,self.name,
                               {'adapter':self.s['adapter'],'model':self.s['model']},{'input':'document'})

    def encode_query(self,text)->EmbeddingResult:
        value=self.embed_query(text)
        return EmbeddingResult([value.tolist()],self.dim,self.name,
                               {'adapter':self.s['adapter'],'model':self.s['model']},{'input':'query'})
