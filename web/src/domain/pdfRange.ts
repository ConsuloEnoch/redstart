import { PDFDataRangeTransport } from 'pdfjs-dist'

// PDF.js validates the last page on open. Flat page trees scatter small page
// dictionaries between scan images; smaller local ranges avoid fetching most
// of every image just to read those dictionaries.
export const DEFAULT_PDF_RANGE_CHUNK_SIZE = 16 * 1024

export interface PdfRangeOptions {
  signal?: AbortSignal
  /** Later range failures must destroy the caller's PDF loading task. */
  onError: (error: Error) => void
}

function cancelled() { return new DOMException('PDF 原件读取已取消。', 'AbortError') }
function asError(value: unknown) { return value instanceof Error ? value : new Error(String(value)) }
function decimal(value: string | null) { return value && /^\d+$/.test(value.trim()) ? Number(value) : NaN }

/**
 * PDF.js's built-in URL stream enables byte ranges only for http(s). Keep its
 * mature parser/range manager while fetching the host's authorized app:// URL
 * through its public PDFDataRangeTransport instead of full-file XHR buffers.
 * Source: pdfjs-dist 6.x display/api.js and display/transport_stream.js.
 */
export async function createPdfRangeTransport(url: string, options: PdfRangeOptions): Promise<PDFDataRangeTransport> {
  let stopped = false, ready = false
  let transport: PDFDataRangeTransport | undefined
  const controllers = new Set<AbortController>()
  let queued: Array<{ begin: number; data: Uint8Array }> = []
  const stop = () => {
    if (stopped) return
    stopped = true
    options.signal?.removeEventListener('abort', externalAbort)
    for (const controller of controllers) controller.abort()
    controllers.clear()
    queued = []
  }
  const externalAbort = () => { if (transport) transport.abort(); else stop() }
  const check = () => { if (stopped || options.signal?.aborted) throw cancelled() }
  options.signal?.addEventListener('abort', externalAbort, { once: true })

  async function fetchPart<T>(init: RequestInit, consume: (response: Response) => Promise<T>): Promise<T> {
    check()
    const controller = new AbortController()
    controllers.add(controller)
    let response: Response | undefined
    try {
      response = await fetch(url, { cache: 'no-store', credentials: 'same-origin', redirect: 'error', ...init, signal: controller.signal })
      check()
      return await consume(response)
    } catch (error) {
      if (response?.body && !response.bodyUsed) await response.body.cancel().catch(() => {})
      controller.abort()
      if (stopped || options.signal?.aborted) throw cancelled()
      throw error
    } finally { controllers.delete(controller) }
  }

  try {
    check()
    const identity = await fetchPart({ method: 'HEAD' }, async response => {
      if (response.status !== 200) throw new Error(`PDF 原件元信息读取失败（状态 ${response.status}）。`)
      const length = decimal(response.headers.get('Content-Length'))
      if (!Number.isSafeInteger(length) || length <= 0) throw new Error('PDF 原件长度无效或为空。')
      const etag = response.headers.get('ETag')?.trim() || ''
      const strong = /^"[^"\r\n]+"$/.test(etag)
      const weak = /^W\/"[^"\r\n]+"$/.test(etag)
      if ((!strong && !weak) || (/^app:/i.test(url) && !strong)) throw new Error('PDF 原件缺少可验证的版本标识。')
      if (response.headers.get('Accept-Ranges')?.toLowerCase() !== 'bytes') throw new Error('PDF 原件服务未提供分段读取。')
      const encoding = response.headers.get('Content-Encoding')
      if (encoding && encoding.toLowerCase() !== 'identity') throw new Error('PDF 原件传输编码不支持精确分段。')
      return { length, etag, strong }
    })

    async function range(begin: number, end: number) {
      return fetchPart({ headers: { Range: `bytes=${begin}-${end - 1}`, ...(identity.strong ? { 'If-Range': identity.etag } : {}) } }, async response => {
        if (response.status !== 206) throw new Error(`PDF 原件分段读取失败（状态 ${response.status}）；未接收整份文件。`)
        if (response.headers.get('ETag')?.trim() !== identity.etag) throw new Error('PDF 原件版本已改变，未拼接不同版本。')
        const contentRange = /^bytes (\d+)-(\d+)\/(\d+)$/i.exec(response.headers.get('Content-Range')?.trim() || '')
        if (!contentRange || Number(contentRange[1]) !== begin || Number(contentRange[2]) !== end - 1 || Number(contentRange[3]) !== identity.length) throw new Error('PDF 原件返回的分段范围或总长度不一致。')
        const expected = end - begin, headerLength = response.headers.get('Content-Length')
        if (headerLength !== null && decimal(headerLength) !== expected) throw new Error('PDF 原件分段长度不一致。')
        const encoding = response.headers.get('Content-Encoding')
        if (encoding && encoding.toLowerCase() !== 'identity') throw new Error('PDF 原件分段编码已改变。')
        if (!response.body) throw new Error('PDF 原件分段没有返回内容。')
        const reader = response.body.getReader(), data = new Uint8Array(expected)
        let offset = 0
        try {
          while (true) {
            check()
            const result = await reader.read()
            check()
            if (result.done) break
            if (offset + result.value.byteLength > expected) throw new Error('PDF 原件分段超出请求长度。')
            data.set(result.value, offset); offset += result.value.byteLength
          }
          if (offset !== expected) throw new Error('PDF 原件分段未完整接收。')
          return data
        } catch (error) { await reader.cancel().catch(() => {}); throw error }
        finally { reader.releaseLock() }
      })
    }

    const first = await range(0, Math.min(DEFAULT_PDF_RANGE_CHUNK_SIZE, identity.length))
    check()
    const fail = (reason: unknown) => {
      if (stopped) return
      const error = asError(reason)
      transport?.abort()
      try { options.onError(error) } catch (callbackError) { console.error('PDF 分段读取错误处理异常', callbackError) }
    }
    class AuthorizedPdfRangeTransport extends PDFDataRangeTransport {
      constructor(initial: Uint8Array) {
        // There is no progressive whole-file stream. PDF.js consumes initialData
        // and asks for missing ranges after its own transportReady(listener).
        super(identity.length, initial, true)
      }
      override transportReady(listener: any) {
        super.transportReady(stopped ? () => {} : listener)
        if (stopped) return
        ready = true
        for (const item of queued) this.onDataRange(item.begin, item.data)
        queued = []
      }
      override requestDataRange(begin: number, end: number) {
        if (stopped) return
        if (!Number.isSafeInteger(begin) || !Number.isSafeInteger(end) || begin < 0 || end <= begin || end > identity.length) {
          fail(new Error('PDF 请求的分段范围无效。')); return
        }
        void range(begin, end).then(data => {
          if (stopped) return
          if (ready) this.onDataRange(begin, data)
          else queued.push({ begin, data })
        }).catch(fail)
      }
      override abort() {
        stop()
        this.initialData = null
        // Drop the registered stream listener as well as our pending buffers.
        super.transportReady(() => {})
      }
    }
    transport = new AuthorizedPdfRangeTransport(first)
    check()
    return transport
  } catch (error) {
    stop()
    if (options.signal?.aborted || (error instanceof Error && error.name === 'AbortError')) throw cancelled()
    throw error
  }
}
