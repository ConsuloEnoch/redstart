import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import ReaderImage from './ReaderImage.vue'

const mocks = vi.hoisted(() => ({ instances: [] as Array<Record<string, any>> }))
vi.mock('@panzoom/panzoom', () => ({ default: () => {
  let scale = 1
  const instance = {
    destroy: vi.fn(),
    zoomWithWheel: vi.fn(() => { scale = 1.1 }),
    reset: vi.fn(() => { scale = 1 }),
    zoom: vi.fn((value: number) => { scale = value }),
    pan: vi.fn(),
    getPan: () => ({ x: 20, y: 30 }),
    getScale: () => scale,
  }
  mocks.instances.push(instance)
  return instance
} }))
let wrapper: VueWrapper | undefined
beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
})
afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
  mocks.instances.length = 0
  vi.unstubAllGlobals()
})

describe('ReaderImage isolated pan and zoom', () => {
  it('zooms only for Ctrl+wheel, updates the slider and releases handlers on unmount', async () => {
    wrapper = mount(ReaderImage, { props: { url: '/synthetic/image.png' } })
    await wrapper.get('img').trigger('load')
    const viewport = wrapper.get('.reader-image-viewport').element
    expect(viewport.hasAttribute('data-local-wheel-zoom')).toBe(true)
    const first = mocks.instances[0]!
    const ordinary = new WheelEvent('wheel', { deltaY: -10, cancelable: true })
    viewport.dispatchEvent(ordinary)
    expect(ordinary.defaultPrevented).toBe(false)
    expect(first.zoomWithWheel).not.toHaveBeenCalled()
    const modified = new WheelEvent('wheel', { deltaY: -10, ctrlKey: true, cancelable: true })
    viewport.dispatchEvent(modified)
    expect(modified.defaultPrevented).toBe(true)
    expect(first.zoomWithWheel).toHaveBeenCalledTimes(1)
    await wrapper.vm.$nextTick()
    expect(wrapper.get('[role="slider"]').attributes('aria-valuenow')).toBe('110')
    await wrapper.get('[role="slider"]').trigger('keydown', { key: 'ArrowRight' })
    expect(first.zoom).toHaveBeenLastCalledWith(1.15, { animate: false })
    await wrapper.setProps({ url: '/synthetic/second.jpg' })
    expect(first.destroy).toHaveBeenCalledTimes(1)
    await wrapper.get('img').trigger('load')
    const second = mocks.instances[1]!
    wrapper.unmount(); wrapper = undefined
    viewport.dispatchEvent(new WheelEvent('wheel', { deltaY: -10, ctrlKey: true, cancelable: true }))
    expect(first.zoomWithWheel).toHaveBeenCalledTimes(1)
    expect(second.zoomWithWheel).not.toHaveBeenCalled()
    expect(second.destroy).toHaveBeenCalledTimes(1)
  })

  it('restores a pending per-pane view state only after its image loads', async () => {
    wrapper = mount(ReaderImage, { props: { url: '/synthetic/image.png' } })
    const api = wrapper.vm as unknown as { setViewState(state: { scale: number; x: number; y: number }): Promise<void> }
    await api.setViewState({ scale: 3, x: 60, y: -20 })
    await wrapper.get('img').trigger('load')
    await flushPromises()
    expect(mocks.instances[0]!.zoom).toHaveBeenCalledWith(3, { animate: false, force: true })
    expect(mocks.instances[0]!.pan).toHaveBeenCalledWith(60, -20, { animate: false, force: true })
    expect(wrapper.get('[role="slider"]').attributes('aria-valuenow')).toBe('300')
  })
})
