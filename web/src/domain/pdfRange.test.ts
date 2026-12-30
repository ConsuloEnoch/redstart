// @vitest-environment node
import { setImmediate as nextTask } from 'node:timers/promises'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { PDFDataRangeTransport } from 'pdfjs-dist'
import { createPdfRangeTransport, DEFAULT_PDF_RANGE_CHUNK_SIZE } from './pdfRange'

const chunk = DEFAULT_PDF_RANGE_CHUNK_SIZE, length = chunk * 3
const url = 'app://renderer/source-resource/synthetic'
const etag = '"synthetic-v1"'
const transports: PDFDataRangeTransport[] = []
const onError = vi.fn()
const bytes = (start: number, size: number) => Uint8Array.from({ length: size }, (_, index) => (start + index) % 251)

function head(total = length, version = etag, overrides: Record<string, string> = {}, status = 200) {
  return new Response(null, { status, headers: { 'Content-Length': String(total), ETag: version, 'Accept-Ranges': 'bytes', ...overrides } })
}
function part(begin: number, end: number, total = length, overrides: Record<string, string> = {}, data?: Uint8Array) {
  return new Response(data || bytes(begin, end - begin), { status: 206, headers: {
    'Content-Range': `bytes ${begin}-${end - 1}/${total}`, 'Content-Length': String(end - begin), ETag: etag, ...overrides,
  } })
}
function serve(total = length, version = etag) {
  const fetcher = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'HEAD') return head(total, version)
    const match = /^bytes=(\d+)-(\d+)$/.exec(new Headers(init?.headers).get('Range') || '')!
    return part(Number(match[1]), Number(match[2]) + 1, total, { ETag: version })
  })
  vi.stubGlobal('fetch', fetcher)
  return fetcher
}
async function create(target = url, signal?: AbortSignal) {
  const transport = await createPdfRangeTransport(target, { signal, onError })
  transports.push(transport)
  return transport
}

beforeEach(() => { onError.mockReset() })
afterEach(() => { for (const transport of transports.splice(0)) transport.abort(); vi.unstubAllGlobals() })

describe('authorized app PDF range transport', () => {
  it('uses the real PDF.js range class with only a 16KiB completed initial stream', async () => {
    const fetcher = serve()
    const transport = await create()
    expect(transport).toBeInstanceOf(PDFDataRangeTransport)
    expect(transport.length).toBe(length)
    expect(transport.initialData).toEqual(bytes(0, chunk))
    expect(transport.progressiveDone).toBe(true)
    expect(fetcher).toHaveBeenCalledTimes(2)
    expect(fetcher.mock.calls[0]![1]).toMatchObject({ method: 'HEAD', cache: 'no-store', redirect: 'error' })
    expect(new Headers(fetcher.mock.calls[1]![1]?.headers).get('Range')).toBe(`bytes=0-${chunk - 1}`)
    expect(new Headers(fetcher.mock.calls[1]![1]?.headers).get('If-Range')).toBe(etag)
    const listener = vi.fn()
    transport.transportReady(listener)
    transport.requestDataRange(chunk * 2, length)
    await vi.waitFor(() => expect(listener).toHaveBeenCalledTimes(1))
    expect(listener.mock.calls[0]![0]).toEqual({ type: 'range', begin: chunk * 2, chunk: bytes(chunk * 2, chunk) })
    expect(fetcher).toHaveBeenCalledTimes(3)
    expect(onError).not.toHaveBeenCalled()
  })

  it('uses the exact file length for a small PDF instead of requesting beyond EOF', async () => {
    const fetcher = serve(17)
    const transport = await create()
    expect(transport.length).toBe(17)
    expect(transport.initialData).toEqual(bytes(0, 17))
    expect(new Headers(fetcher.mock.calls[1]![1]?.headers).get('Range')).toBe('bytes=0-16')
  })

  it('does not call onDataRange before PDF.js has installed its ready listener', async () => {
    serve()
    const transport = await create(), listener = vi.fn()
    transport.requestDataRange(chunk, chunk * 2)
    await nextTask()
    expect(onError).not.toHaveBeenCalled()
    transport.transportReady(listener)
    expect(listener).toHaveBeenCalledTimes(1)
    expect(listener.mock.calls[0]![0]).toEqual({ type: 'range', begin: chunk, chunk: bytes(chunk, chunk) })
  })

  it('accepts a consistent weak HTTP fixture ETag without sending illegal weak If-Range', async () => {
    const weak = 'W/"fixture-v1"', fetcher = serve(length, weak)
    const transport = await create('http://127.0.0.1:4174/synthetic.pdf'), listener = vi.fn()
    expect(new Headers(fetcher.mock.calls[1]![1]?.headers).has('If-Range')).toBe(false)
    transport.transportReady(listener); transport.requestDataRange(chunk, chunk * 2)
    await vi.waitFor(() => expect(listener).toHaveBeenCalledTimes(1))
    expect(new Headers(fetcher.mock.calls[2]![1]?.headers).has('If-Range')).toBe(false)
    expect(onError).not.toHaveBeenCalled()
  })

  it.each([
    ['zero length', () => head(0)], ['invalid length', () => head(length, etag, { 'Content-Length': 'unknown' })],
    ['missing ETag', () => head(length, '')], ['weak app ETag', () => head(length, 'W/"v1"')],
    ['no ranges', () => head(length, etag, { 'Accept-Ranges': 'none' })],
    ['compressed source', () => head(length, etag, { 'Content-Encoding': 'gzip' })],
    ['HEAD failure', () => head(length, etag, {}, 409)],
  ])('rejects %s before downloading any initial content', async (_label, response) => {
    const fetcher = vi.fn(async () => response())
    vi.stubGlobal('fetch', fetcher)
    await expect(create()).rejects.toThrow(/PDF/)
    expect(fetcher).toHaveBeenCalledTimes(1)
    expect(onError).not.toHaveBeenCalled()
  })

  it('cancels an initial ignored Range response before reading an entire PDF body', async () => {
    const cancel = vi.fn(), body = new ReadableStream<Uint8Array>({ cancel })
    const response = new Response(body, { status: 200, headers: { ETag: etag, 'Content-Length': String(length) } })
    const getReader = vi.spyOn(response.body!, 'getReader')
    const fetcher = vi.fn().mockResolvedValueOnce(head()).mockResolvedValueOnce(response)
    vi.stubGlobal('fetch', fetcher)
    await expect(create()).rejects.toThrow(/200/)
    expect(getReader).not.toHaveBeenCalled(); expect(cancel).toHaveBeenCalledTimes(1)
    expect((fetcher.mock.calls[1]![1] as RequestInit).signal?.aborted).toBe(true)
    expect(onError).not.toHaveBeenCalled()
  })

  it.each([
    ['changed ETag', { ETag: '"v2"' }], ['missing ETag', { ETag: '' }],
    ['wrong interval', { 'Content-Range': `bytes ${chunk + 1}-${chunk * 2}/${length}` }],
    ['changed total length', { 'Content-Range': `bytes ${chunk}-${chunk * 2 - 1}/${length + 1}` }],
    ['wrong content length', { 'Content-Length': String(chunk + 1) }],
    ['encoded range', { 'Content-Encoding': 'br' }],
  ])('terminates later %s without delivering mixed range data', async (_label, headers) => {
    const fetcher = serve(), transport = await create(), listener = vi.fn()
    transport.transportReady(listener)
    const invalid = part(chunk, chunk * 2, length, headers)
    const getReader = vi.spyOn(invalid.body!, 'getReader')
    fetcher.mockResolvedValueOnce(invalid)
    transport.requestDataRange(chunk, chunk * 2)
    await vi.waitFor(() => expect(onError).toHaveBeenCalledTimes(1))
    expect(onError.mock.calls[0]![0]).toBeInstanceOf(Error)
    expect(getReader).not.toHaveBeenCalled(); expect(listener).not.toHaveBeenCalled()
    expect(transport.initialData).toBeNull()
    expect((fetcher.mock.calls[2]![1] as RequestInit).signal?.aborted).toBe(true)
    transport.requestDataRange(chunk * 2, length)
    expect(fetcher).toHaveBeenCalledTimes(3)
  })

  it.each([-1, 1])('rejects a later body whose actual length differs by %i bytes', async delta => {
    const fetcher = serve(), transport = await create(), listener = vi.fn()
    transport.transportReady(listener)
    fetcher.mockResolvedValueOnce(part(chunk, chunk * 2, length, {}, bytes(chunk, chunk + delta)))
    transport.requestDataRange(chunk, chunk * 2)
    await vi.waitFor(() => expect(onError).toHaveBeenCalledTimes(1))
    expect(listener).not.toHaveBeenCalled(); expect(transport.initialData).toBeNull()
  })

  it('reports an ignored later Range only once and aborts other pending ranges', async () => {
    const fetcher = serve(), transport = await create(), listener = vi.fn()
    transport.transportReady(listener)
    let pendingSignal: AbortSignal | undefined
    fetcher.mockImplementationOnce(async (_input, init) => new Promise<Response>((_resolve, reject) => {
      pendingSignal = init?.signal as AbortSignal
      pendingSignal.addEventListener('abort', () => reject(new DOMException('cancelled', 'AbortError')), { once: true })
    }))
    transport.requestDataRange(chunk, chunk * 2)
    const cancel = vi.fn()
    fetcher.mockResolvedValueOnce(new Response(new ReadableStream({ cancel }), { status: 200 }))
    transport.requestDataRange(chunk * 2, length)
    await vi.waitFor(() => expect(onError).toHaveBeenCalledTimes(1))
    await nextTask()
    expect(pendingSignal?.aborted).toBe(true); expect(cancel).toHaveBeenCalledTimes(1)
    expect(listener).not.toHaveBeenCalled(); expect(onError).toHaveBeenCalledTimes(1)
  })

  it('rejects an already-aborted initialization without fetching or reporting an error', async () => {
    const fetcher = serve(), controller = new AbortController()
    controller.abort()
    await expect(create(url, controller.signal)).rejects.toMatchObject({ name: 'AbortError' })
    expect(fetcher).not.toHaveBeenCalled(); expect(onError).not.toHaveBeenCalled()
  })

  it('cancels initialization while HEAD is pending without reporting a load error', async () => {
    const controller = new AbortController()
    vi.stubGlobal('fetch', vi.fn(async (_input, init) => new Promise((_resolve, reject) => {
      init.signal.addEventListener('abort', () => reject(new DOMException('cancelled', 'AbortError')), { once: true })
    })))
    const creating = create(url, controller.signal)
    controller.abort()
    await expect(creating).rejects.toMatchObject({ name: 'AbortError' })
    expect(onError).not.toHaveBeenCalled()
  })

  it.each(['transport', 'signal'])('cancels all later requests through %s abort without false errors', async kind => {
    const controller = new AbortController(), fetcher = serve(), transport = await create(url, controller.signal), listener = vi.fn()
    transport.transportReady(listener)
    const signals: AbortSignal[] = []
    fetcher.mockImplementation(async (_input, init) => new Promise((_resolve, reject) => {
      const signal = init!.signal as AbortSignal
      signals.push(signal)
      signal.addEventListener('abort', () => reject(new DOMException('cancelled', 'AbortError')), { once: true })
    }))
    transport.requestDataRange(chunk, chunk * 2); transport.requestDataRange(chunk * 2, length)
    expect(signals).toHaveLength(2)
    if (kind === 'transport') transport.abort(); else controller.abort()
    await nextTask()
    expect(signals.every(signal => signal.aborted)).toBe(true)
    expect(transport.initialData).toBeNull(); expect(listener).not.toHaveBeenCalled(); expect(onError).not.toHaveBeenCalled()
    transport.requestDataRange(0, chunk)
    expect(signals).toHaveLength(2)
  })
})
