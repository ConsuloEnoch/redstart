import { afterEach, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { emptyQuery } from '../domain/catalogue'
import HitPageList from './HitPageList.vue'

const read = vi.hoisted(() => vi.fn())
vi.mock('../searchResults', async original => ({ ...await original<typeof import('../searchResults')>(), readHitPreviews: read }))
afterEach(() => vi.resetAllMocks())

const props = () => ({ generation: 'g', docId: 1, documentUuid: 'doc-1', query: { ...emptyQuery(), keyword: '南京' }, pages: Array.from({ length: 312 }, (_, index) => index + 1) })
it('renders a bounded group and advances through all pages without dropping addresses', async () => {
  read.mockImplementation(async (_target, _query, pages: number[]) => pages.map(pageNo => ({ pageNo, snippet: `南京 ${pageNo}`, label: pageNo === 1 ? '甲一' : undefined })))
  const wrapper = mount(HitPageList, { props: props() })
  await flushPromises()
  expect(wrapper.findAll('.hit-preview-button')).toHaveLength(10)
  expect(wrapper.text()).toContain('1–10 / 312 页')
  expect(wrapper.text()).toContain('原书 甲一 · 扫描 1')
  await wrapper.findAll('button').find(button => button.text() === '下一组命中页')!.trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('11–20 / 312 页')
  const requests = read.mock.calls.length
  await wrapper.setProps({ pages: [...props().pages] }); await flushPromises()
  expect(wrapper.text()).toContain('11–20 / 312 页')
  expect(read).toHaveBeenCalledTimes(requests)
  expect(read.mock.calls.every(call => call[2].length <= 20)).toBe(true)
  await wrapper.findAll('.hit-preview-button')[0].trigger('click')
  expect(wrapper.emitted('jump')?.at(-1)).toEqual([11])
  wrapper.unmount()
})

it('discards old previews when the document target changes during a request', async () => {
  let finish!: (value: unknown) => void
  read.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  read.mockImplementation(async (_target, _query, pages: number[]) => pages.map(pageNo => ({ pageNo, snippet: '新文献正文' })))
  const wrapper = mount(HitPageList, { props: { ...props(), pages: [1] } })
  await wrapper.setProps({ generation: 'new', docId: 2, documentUuid: 'doc-2' })
  await flushPromises()
  finish([{ pageNo: 1, snippet: '迟到旧文献' }]); await flushPromises()
  expect(wrapper.text()).toContain('新文献正文')
  expect(wrapper.text()).not.toContain('迟到旧文献')
  wrapper.unmount()
})

it('retries a failed page group and never fabricates source text', async () => {
  read.mockRejectedValueOnce(new Error('模拟读取失败'))
  const wrapper = mount(HitPageList, { props: { ...props(), pages: [1] } })
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toContain('模拟读取失败')
  expect(wrapper.get('.hit-preview-button').text()).toContain('打开页面查看正文')
  read.mockResolvedValueOnce([{ pageNo: 1, snippet: '已恢复的真实片段' }])
  await wrapper.findAll('button').find(button => button.text() === '重试片段')!.trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('已恢复的真实片段')
  wrapper.unmount()
})
