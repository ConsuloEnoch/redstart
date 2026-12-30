import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import ReaderPdf from './ReaderPdf.vue'

const mocks = vi.hoisted(() => ({ getDocument: vi.fn(), range: vi.fn(), transports: [] as Array<{ abort: ReturnType<typeof vi.fn> }>, renders: [] as number[], layers: [] as { cancel: ReturnType<typeof vi.fn> }[] }))
vi.mock('../../domain/pdfRange', () => ({ createPdfRangeTransport: mocks.range, DEFAULT_PDF_RANGE_CHUNK_SIZE: 16384 }))
vi.mock('pdfjs-dist', () => ({
  GlobalWorkerOptions: { workerSrc: '' },
  getDocument: mocks.getDocument,
  TextLayer: class {
    cancel = vi.fn()
    constructor() { mocks.layers.push(this) }
    render = vi.fn(async () => undefined)
  },
}))
function pageProxy(page: number) {
  return {
    cleanup: vi.fn(), getViewport: ({ scale }: { scale: number }) => ({ width: 600 * scale, height: 800 * scale }),
    streamTextContent: vi.fn(() => ({})),
    render: vi.fn(() => { mocks.renders.push(page); return { promise: Promise.resolve(), cancel: vi.fn() } }),
  }
}
let wrapper: VueWrapper | undefined
let destroy: ReturnType<typeof vi.fn>
let getPage: ReturnType<typeof vi.fn>
let measuredWidth: number
let notifyResize: () => void
let disconnect: ReturnType<typeof vi.fn>
function resize(width: number) {
  measuredWidth = width
  notifyResize()
}
function deferredPaint() {
  let resolve!: () => void
  let reject!: (error: Error) => void
  const promise = new Promise<void>((done, fail) => { resolve = done; reject = fail })
  return {
    resolve, reject,
    task: { promise, cancel: vi.fn(() => reject(new Error('Rendering cancelled'))) },
  }
}
beforeEach(() => {
  mocks.renders.length = 0; mocks.layers.length = 0; mocks.getDocument.mockReset()
  mocks.transports.length = 0
  mocks.range.mockReset().mockImplementation(async () => { const transport = { abort: vi.fn() }; mocks.transports.push(transport); return transport })
  destroy = vi.fn(async () => undefined)
  getPage = vi.fn(async (page: number) => pageProxy(page))
  mocks.getDocument.mockReturnValue({ promise: Promise.resolve({ numPages: 3, getPage }), destroy })
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({} as CanvasRenderingContext2D)
  measuredWidth = 632
  disconnect = vi.fn()
  vi.stubGlobal('ResizeObserver', class {
    private viewport = false
    constructor(private readonly callback: () => void) {}
    observe(target: HTMLElement) {
      if (!target.classList.contains('reader-pdf-viewport')) return
      this.viewport = true
      notifyResize = this.callback
      Object.defineProperty(target, 'clientWidth', { get: () => measuredWidth })
    }
    disconnect() { if (this.viewport) disconnect() }
  })
})
afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('ReaderPdf owned page lifecycle', () => {
  it('loads local worker resources and renders only the requested page', async () => {
    wrapper = mount(ReaderPdf, { props: { url: '/synthetic/source.pdf', page: 2 } })
    await flushPromises()
    expect(mocks.getDocument).toHaveBeenCalledWith(expect.objectContaining({ url: '/synthetic/source.pdf', useWorkerFetch: false, enableXfa: false, BinaryDataFactory: expect.any(Function), range: mocks.transports[0], rangeChunkSize: 16384, disableAutoFetch: true, disableStream: true }))
    expect(mocks.renders).toEqual([2])
    expect(wrapper.emitted('loaded')).toEqual([[{ pageCount: 3 }]])
    await wrapper.findAll('button').find(button => button.text() === '下一页')!.trigger('click')
    await flushPromises()
    expect(mocks.renders).toEqual([2, 3])
    expect(wrapper.emitted('page-change')).toEqual([[3]])
    const canvas = wrapper.get('canvas').element as HTMLCanvasElement
    wrapper.unmount(); wrapper = undefined
    await flushPromises()
    expect(destroy).toHaveBeenCalledTimes(1)
    expect(mocks.transports[0]!.abort).toHaveBeenCalled()
    expect(canvas.width).toBe(0); expect(canvas.height).toBe(0)
    expect(mocks.layers.every(layer => layer.cancel.mock.calls.length > 0)).toBe(true)
  })

  it('ignores a stale page result after the current page changes', async () => {
    let resolveFirst!: (page: ReturnType<typeof pageProxy>) => void
    const first = new Promise<ReturnType<typeof pageProxy>>(resolve => { resolveFirst = resolve })
    mocks.getDocument.mockReturnValue({ promise: Promise.resolve({ numPages: 3, getPage: (page: number) => page === 1 ? first : Promise.resolve(pageProxy(page)) }), destroy })
    wrapper = mount(ReaderPdf, { props: { url: '/synthetic/source.pdf', page: 1 } })
    await flushPromises()
    await wrapper.setProps({ page: 2 })
    await flushPromises()
    resolveFirst(pageProxy(1))
    await flushPromises()
    expect(mocks.renders).toEqual([2])
    expect(wrapper.emitted('error')).toBeUndefined()
  })

  it('uses the shared page in linked mode and never substitutes another PDF page', async () => {
    const reader = mount(ReaderPdf, { props: { url: '/synthetic/source.pdf', page: 2, linked: true } })
    wrapper = reader
    await flushPromises()
    expect(wrapper.find('.reader-pdf-tools').exists()).toBe(false)
    expect(reader.vm.stepPage(1)).toBe(false)
    await wrapper.setProps({ page: 3 })
    await flushPromises()
    expect(mocks.renders).toEqual([2, 3])
    expect(mocks.getDocument).toHaveBeenCalledTimes(1)
    expect(wrapper.emitted('page-change')).toBeUndefined()
    await wrapper.setProps({ page: 4 })
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('原件中没有第 4 页')
    expect(wrapper.emitted('error')).toEqual([[expect.stringContaining('原件中没有第 4 页')]])
    expect(wrapper.get('.reader-pdf-page').attributes('aria-hidden')).toBe('true')
    expect(mocks.renders).toEqual([2, 3])
  })

  it('steps standalone physical pages without wrapping or reopening the PDF', async () => {
    const reader = mount(ReaderPdf, { props: { url: '/synthetic/source.pdf', page: 2 } })
    wrapper = reader
    expect(reader.vm.stepPage(1)).toBe(false)
    await flushPromises()

    expect(reader.vm.stepPage(1)).toBe(true)
    expect(reader.vm.stepPage(1)).toBe(false)
    await flushPromises()
    expect(reader.vm.stepPage(-1)).toBe(true)
    await flushPromises()
    expect(reader.vm.stepPage(-1)).toBe(true)
    expect(reader.vm.stepPage(-1)).toBe(false)
    await flushPromises()

    expect(reader.emitted('page-change')).toEqual([[3], [2], [1]])
    expect(mocks.renders).toEqual([2, 3, 2, 1])
    expect(mocks.getDocument).toHaveBeenCalledTimes(1)
  })

  it('preserves regular scrolling and synchronizes the zoom slider for Ctrl+wheel', async () => {
    wrapper = mount(ReaderPdf, { props: { url: '/synthetic/source.pdf' } })
    await flushPromises()
    const viewport = wrapper.get('.reader-pdf-viewport').element
    expect(viewport.hasAttribute('data-local-wheel-zoom')).toBe(true)
    const slider = wrapper.get('[role="slider"]')
    const initial = Number(slider.attributes('aria-valuenow'))
    const ordinary = new WheelEvent('wheel', { deltaY: -10, cancelable: true })
    viewport.dispatchEvent(ordinary)
    expect(ordinary.defaultPrevented).toBe(false)
    expect(mocks.renders).toEqual([1])
    const modified = new WheelEvent('wheel', { deltaY: -10, ctrlKey: true, cancelable: true })
    viewport.dispatchEvent(modified)
    expect(modified.defaultPrevented).toBe(true)
    await vi.waitFor(() => expect(mocks.renders).toEqual([1, 1]))
    const zoomed = Number(slider.attributes('aria-valuenow'))
    expect(zoomed).toBeGreaterThan(initial)
    await slider.trigger('keydown', { key: 'ArrowRight' })
    expect(Number(slider.attributes('aria-valuenow'))).toBe(zoomed + 5)
  })

  it('reports a password or loading error without opening external content', async () => {
    mocks.getDocument.mockReturnValue({ promise: Promise.reject(new Error('Password required')), destroy })
    wrapper = mount(ReaderPdf, { props: { url: '/synthetic/locked.pdf' } })
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('Password required')
    expect(wrapper.emitted('error')).toHaveLength(1)
  })

  it('cancels pending range initialization and rejects late results after changing originals', async () => {
    let resolveFirst!: (transport: { abort: ReturnType<typeof vi.fn> }) => void
    mocks.range.mockImplementationOnce(() => new Promise(resolve => { resolveFirst = resolve }))
    wrapper = mount(ReaderPdf, { props: { url: '/synthetic/old.pdf' } })
    await flushPromises()
    const firstSignal = mocks.range.mock.calls[0]![1].signal as AbortSignal
    await wrapper.setProps({ url: '/synthetic/new.pdf' }); await flushPromises()
    expect(firstSignal.aborted).toBe(true)
    const stale = { abort: vi.fn() }; resolveFirst(stale); await flushPromises()
    expect(stale.abort).toHaveBeenCalled()
    expect(mocks.getDocument).toHaveBeenCalledTimes(1)
    expect(mocks.getDocument.mock.calls[0]![0].url).toBe('/synthetic/new.pdf')
  })

  it('destroys the PDF and reports a failed later range instead of showing an old canvas', async () => {
    wrapper = mount(ReaderPdf, { props: { url: '/synthetic/source.pdf' } }); await flushPromises()
    mocks.range.mock.calls[0]![1].onError(new Error('原件已改变，未拼接不同版本'))
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('未拼接不同版本')
    expect((wrapper.get('canvas').element as HTMLCanvasElement).width).toBe(0)
    expect(destroy).toHaveBeenCalledTimes(1)
    expect(wrapper.emitted('error')).toHaveLength(1)
  })

  it('holds the displayed page across pauses in a splitter drag and fits the final width once', async () => {
    const page = pageProxy(2)
    getPage.mockResolvedValue(page)
    wrapper = mount(ReaderPdf, { props: { url: '/synthetic/source.pdf', page: 2, linked: true } })
    await flushPromises()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const canvas = wrapper.get('canvas').element
    resize(648)
    await wrapper.setProps({ resizing: true })
    for (const width of [688, 752, 792]) {
      resize(width)
      await vi.advanceTimersByTimeAsync(300)
      expect(wrapper.get('canvas').element).toBe(canvas)
      expect(page.render).toHaveBeenCalledTimes(1)
    }
    await wrapper.setProps({ resizing: false })
    await vi.advanceTimersByTimeAsync(120)
    await flushPromises()
    expect(wrapper.get('canvas').element.style.width).toBe('760px')
    expect(page.render).toHaveBeenCalledTimes(2)
    expect(getPage).toHaveBeenCalledExactlyOnceWith(2)
    expect(mocks.getDocument).toHaveBeenCalledTimes(1)
  })

  it('coalesces a fit-width drag and commits only the latest same-page bitmap and text', async () => {
    const page = pageProxy(2)
    getPage.mockResolvedValue(page)
    wrapper = mount(ReaderPdf, { props: { url: '/synthetic/source.pdf', page: 2, linked: true } })
    await flushPromises()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })

    const oldCanvas = wrapper.get('canvas').element as HTMLCanvasElement
    const oldText = wrapper.get('.textLayer').element
    const originalWidth = oldCanvas.width
    const staged = deferredPaint()
    page.render.mockReturnValueOnce(staged.task)
    for (let i = 1; i <= 12; i++) {
      resize(632 + i * 8)
      await vi.advanceTimersByTimeAsync(10)
    }
    expect(page.render).toHaveBeenCalledTimes(1)
    expect(wrapper.get('.reader-pdf-page').attributes('aria-hidden')).toBe('false')
    expect(oldCanvas.width).toBe(originalWidth)
    await vi.advanceTimersByTimeAsync(110)
    expect(page.render).toHaveBeenCalledTimes(2)
    expect(wrapper.get('canvas').element).toBe(oldCanvas)
    expect(wrapper.get('.textLayer').element).toBe(oldText)
    expect(wrapper.find('[role="status"]').exists()).toBe(false)

    resize(0)
    resize(728)
    staged.resolve()
    await flushPromises()
    expect(wrapper.get('canvas').element).toBe(oldCanvas)
    expect(oldCanvas.width).toBe(originalWidth)
    resize(792)
    await vi.advanceTimersByTimeAsync(120)
    await flushPromises()
    expect(wrapper.get('canvas').element).not.toBe(oldCanvas)
    expect(wrapper.get('canvas').element.style.width).toBe('760px')
    expect(wrapper.get('.textLayer').element).not.toBe(oldText)
    expect(oldCanvas.width).toBe(0)
    expect(page.render).toHaveBeenCalledTimes(3)
    expect(page.cleanup).not.toHaveBeenCalled()
    expect(getPage).toHaveBeenCalledExactlyOnceWith(2)
    expect(mocks.range).toHaveBeenCalledTimes(1)
    expect(mocks.getDocument).toHaveBeenCalledTimes(1)
    expect(destroy).not.toHaveBeenCalled()
    expect(wrapper.emitted('page-change')).toBeUndefined()
  })

  it('keeps the committed bitmap and retries a resize failure without reopening the source', async () => {
    const page = pageProxy(1)
    getPage.mockResolvedValue(page)
    wrapper = mount(ReaderPdf, { props: { url: '/synthetic/source.pdf' } })
    await flushPromises()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const oldCanvas = wrapper.get('canvas').element
    const staged = deferredPaint()
    page.render.mockReturnValueOnce(staged.task)
    resize(752)
    await vi.advanceTimersByTimeAsync(120)
    staged.reject(new Error('test draw failure'))
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('显示调整失败')
    expect(wrapper.get('.reader-pdf-page').attributes('aria-hidden')).toBe('false')
    expect(wrapper.get('canvas').element).toBe(oldCanvas)
    expect(wrapper.emitted('error')).toBeUndefined()

    await wrapper.findAll('button').find(button => button.text() === '重试绘制')!.trigger('click')
    await flushPromises()
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    expect(wrapper.get('canvas').element.style.width).toBe('720px')
    expect(mocks.range).toHaveBeenCalledTimes(1)
    expect(getPage).toHaveBeenCalledTimes(1)
    expect(destroy).not.toHaveBeenCalled()
  })

  it('cancels an in-flight resize on page change and hides the stale physical page', async () => {
    const first = pageProxy(1)
    const second = pageProxy(2)
    const secondPaint = deferredPaint()
    second.render.mockReturnValueOnce(secondPaint.task)
    getPage.mockImplementation(async (number: number) => number === 1 ? first : second)
    wrapper = mount(ReaderPdf, { props: { url: '/synthetic/source.pdf', linked: true } })
    await flushPromises()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const oldCanvas = wrapper.get('canvas').element as HTMLCanvasElement
    const resizePaint = deferredPaint()
    first.render.mockReturnValueOnce(resizePaint.task)
    resize(792)
    await vi.advanceTimersByTimeAsync(120)

    await wrapper.setProps({ page: 2 })
    await flushPromises()
    expect(resizePaint.task.cancel).toHaveBeenCalled()
    expect(wrapper.get('.reader-pdf-page').attributes('aria-hidden')).toBe('true')
    expect(oldCanvas.width).toBe(0)
    expect(first.cleanup).toHaveBeenCalledTimes(1)
    expect(second.render).toHaveBeenCalledTimes(1)
    secondPaint.resolve()
    await flushPromises()
    expect(wrapper.get('.reader-pdf-page').attributes('aria-hidden')).toBe('false')
    expect(wrapper.get('canvas').element.style.width).toBe('760px')
    expect(mocks.getDocument).toHaveBeenCalledTimes(1)
  })

  it('ignores hidden widths and stops queued work on close', async () => {
    wrapper = mount(ReaderPdf, { props: { url: '/synthetic/source.pdf' } })
    await flushPromises()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    resize(760)
    resize(0)
    await vi.advanceTimersByTimeAsync(200)
    expect(mocks.renders).toEqual([1])
    resize(800)
    wrapper.unmount()
    wrapper = undefined
    await vi.advanceTimersByTimeAsync(200)
    expect(mocks.renders).toEqual([1])
    expect(disconnect).toHaveBeenCalledTimes(1)
    expect(destroy).toHaveBeenCalledTimes(1)
  })

  it('leaves a fixed zoom bitmap untouched when the pane is resized', async () => {
    wrapper = mount(ReaderPdf, { props: { url: '/synthetic/source.pdf' } })
    await flushPromises()
    await wrapper.get('[role="slider"]').trigger('keydown', { key: 'ArrowRight' })
    await vi.waitFor(() => expect(mocks.renders).toEqual([1, 1]))
    await flushPromises()
    const fixedCanvas = wrapper.get('canvas').element
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    resize(832)
    await vi.advanceTimersByTimeAsync(200)
    expect(mocks.renders).toEqual([1, 1])
    expect(wrapper.get('canvas').element).toBe(fixedCanvas)
    expect(Number(wrapper.get('[role="slider"]').attributes('aria-valuenow'))).toBe(105)
  })
})
