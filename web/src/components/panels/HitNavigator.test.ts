import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { nextTick, reactive } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import HitNavigator from './HitNavigator.vue'
import { emptyQuery } from '../../domain/catalogue'
import type { PanelTab } from '../../domain/panels'

const rectangle = (left: number, top: number, width: number, height: number): DOMRect => ({ left, top, right: left + width, bottom: top + height, x: left, y: top, width, height, toJSON: () => ({}) })
let wrapper: VueWrapper | undefined, container: HTMLElement, tab: PanelTab
let hit = rectangle(250, 170, 80, 24)
beforeEach(() => {
  hit = rectangle(250, 170, 80, 24)
  container = document.createElement('section')
  container.innerHTML = '<article class="document-text"><p><mark>铁路</mark></p></article>'
  document.body.append(container)
  tab = reactive({ id: 'hit-tab', kind: 'document', title: '合成命中文献', resourceKey: 'document:demo:77', pinned: false, dirty: false, stateVersion: 1, state: { docId: 77, page: 4, searchContext: { version: 1, query: { ...emptyQuery(), keyword: '铁路' }, pages: [1, 4] }, hitNavigator: { open: true, collapsed: false } } })
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    if (this === container) return rectangle(100, 50, 420, 600)
    if (this.classList.contains('document-text')) return rectangle(100, 130, 420, 520)
    if (this.classList.contains('hit-navigator')) return rectangle(100 + (parseFloat(this.style.left) || 0), 50 + (parseFloat(this.style.top) || 0), 280, 180)
    if (this.tagName === 'MARK') return hit
    return rectangle(0, 0, 0, 0)
  })
})
afterEach(() => { wrapper?.unmount(); wrapper = undefined; container.remove(); vi.restoreAllMocks() })
async function open(contentReady = true) { wrapper = mount(HitNavigator, { props: { tab, page: 4, container, contentReady } }); await flushPromises(); await nextTick() }

describe('initial hit navigator placement', () => {
  it('moves an unpositioned popup below a visible hit without persisting user coordinates', async () => {
    await open()
    expect(wrapper!.get('.hit-navigator').attributes('style')).toContain('top: 412px')
    expect(tab.state.hitNavigator).toEqual({ open: true, collapsed: false })
  })

  it('keeps its normal location when it does not overlap a visible hit', async () => {
    hit = rectangle(110, 400, 80, 24)
    await open()
    expect(wrapper!.get('.hit-navigator').attributes('style')).toContain('top: 100px')
  })

  it('waits for loaded page content before making its one initial placement', async () => {
    await open(false)
    expect(wrapper!.get('.hit-navigator').attributes('style')).toContain('top: 100px')
    await wrapper!.setProps({ contentReady: true }); await flushPromises()
    expect(wrapper!.get('.hit-navigator').attributes('style')).toContain('top: 412px')
  })

  it('retains stored coordinates across metadata updates', async () => {
    tab.state.hitNavigator = { open: true, collapsed: false, x: 30, y: 120 }
    await open()
    tab.state.document = { id: 77, title: '新题名' }
    tab.state.metadataRevision = 1
    await nextTick()
    expect(wrapper!.get('.hit-navigator').attributes('style')).toContain('left: 30px')
    expect(wrapper!.get('.hit-navigator').attributes('style')).toContain('top: 120px')
  })

  it('keeps a user drag after automatic initial avoidance', async () => {
    await open()
    await wrapper!.get('.hit-navigator-drag').trigger('mousedown', { button: 0, clientX: 250, clientY: 480 })
    window.dispatchEvent(new MouseEvent('mousemove', { clientX: 270, clientY: 440 }))
    window.dispatchEvent(new MouseEvent('mouseup'))
    await nextTick()
    const saved = { ...(tab.state.hitNavigator as { x: number; y: number }) }
    expect(saved.x).toBe(132)
    expect(saved.y).toBe(372)
    tab.state.document = { id: 77, title: '另一个新题名' }
    await wrapper!.setProps({ contentReady: false }); await wrapper!.setProps({ contentReady: true })
    await flushPromises()
    expect(tab.state.hitNavigator).toEqual(saved)
    expect(wrapper!.get('.hit-navigator').attributes('style')).toContain('top: 372px')
  })

  it('does not move to another covered corner when no non-overlapping position exists', async () => {
    hit = rectangle(100, 130, 420, 520)
    await open()
    expect(wrapper!.get('.hit-navigator').attributes('style')).toContain('top: 100px')
  })
})