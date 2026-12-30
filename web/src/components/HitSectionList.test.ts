import { afterEach, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { emptyQuery } from '../domain/catalogue'
import HitSectionList from './HitSectionList.vue'
const read=vi.hoisted(()=>vi.fn())
vi.mock('../hitStatistics',async original=>({...await original<typeof import('../hitStatistics')>(),readHitAnalysis:read}))
afterEach(()=>vi.resetAllMocks())
const target={generation:'g',docId:1,documentUuid:'d',revision:1}
const unit={id:'u',pageNo:1,pageId:1,textVersion:'v',from:0,to:8,number:1,path:['第一章','第二节'],kind:'paragraph',count:2,terms:{北京:2},range:{start:0,end:2},snippet:'北京北京',segments:[{text:'北京北京',hit:true}]}
it('shows heading paths and selects distinct adjacent occurrences on the same real page',async()=>{
  read.mockImplementation(async(_target,_query,operation)=>operation==='sections'?{docId:1,count:2,terms:[],paragraphs:1,pages:[1],rows:[unit],total:1,offset:0,nextOffset:1}:
    {docId:1,count:2,terms:[],paragraphs:1,pages:[1],rows:[{range:{start:0,end:2},term:'北京',index:0},{range:{start:2,end:4},term:'北京',index:1}],total:2,offset:0,nextOffset:2,pageNo:1,pageId:1,textVersion:'v',unitId:'u'})
  const wrapper=mount(HitSectionList,{props:{target,query:{...emptyQuery(),keyword:'北京'}}})
  await flushPromises()
  expect(wrapper.text()).toContain('第一章 › 第二节')
  await wrapper.get('.hit-section-button').trigger('click');await flushPromises()
  expect(wrapper.emitted('jump')?.[0]).toEqual([{page:1,range:{start:0,end:2},textVersion:'v',unitId:'u',index:0}])
  await wrapper.findAll('button').find(button=>button.text()==='下一处词次')!.trigger('click')
  expect(wrapper.emitted('jump')?.at(-1)).toEqual([{page:1,range:{start:2,end:4},textVersion:'v',unitId:'u',index:1}])
  await wrapper.setProps({dirty:true})
  expect(wrapper.get('.hit-section-button').attributes('disabled')).toBeDefined()
  wrapper.unmount()
})

it('retries the failed unit instead of reloading complete sections or borrowing the previous unit', async () => {
  const next = { ...unit, id: 'v', pageId: 2, pageNo: 2, textVersion: 'second' }
  const occurrences = (item: typeof unit) => ({
    ...item, unitId: item.id, rows: [0, 1].map(index => ({
      range: { start: index * 2, end: index * 2 + 2 }, term: '北京', index,
    })),
  })
  read.mockResolvedValueOnce({ pages: [1, 2], rows: [unit, next], total: 2, offset: 0, nextOffset: 2 })
    .mockResolvedValueOnce(occurrences(unit))
    .mockRejectedValueOnce(new Error('词次暂不可读'))
    .mockResolvedValueOnce(occurrences(next))
  const wrapper = mount(HitSectionList, { props: { target, query: emptyQuery() } })
  await flushPromises()
  const buttons = wrapper.findAll('.hit-section-button')
  await buttons[0]!.trigger('click')
  await flushPromises()
  await buttons[1]!.trigger('click')
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toContain('词次暂不可读')
  expect(wrapper.emitted('jump')).toHaveLength(1)
  expect(buttons[1]!.attributes('aria-current')).toBeUndefined()
  await wrapper.get('[role="alert"] button').trigger('click')
  await flushPromises()
  expect(read.mock.calls.at(-1)?.slice(2, 6)).toEqual(['occurrences', 0, expect.any(AbortSignal), 'v'])
  expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  await wrapper.findAll('button').find(b => b.text() === '下一处词次')!.trigger('click')
  expect(wrapper.emitted('jump')?.at(-1)).toEqual([expect.objectContaining({ page: 2, unitId: 'v', index: 1 })])
  wrapper.unmount()
})

it('does not publish a location returned for a different paragraph, page or version', async () => {
  read.mockResolvedValueOnce({ pages: [1], rows: [unit], total: 1, offset: 0, nextOffset: 1 })
    .mockResolvedValueOnce({ unitId: unit.id, pageNo: 2, pageId: 2, textVersion: 'other', rows: [{ index: 0, range: unit.range }] })
  const wrapper = mount(HitSectionList, { props: { target, query: emptyQuery() } })
  await flushPromises()
  await wrapper.get('.hit-section-button').trigger('click')
  await flushPromises()
  expect(wrapper.emitted('jump')).toBeUndefined()
  expect(wrapper.get('[role="alert"]').text()).toContain('重新检索')
  expect(wrapper.get('.hit-section-button').attributes('disabled')).toBeDefined()
  wrapper.unmount()
})

it('keeps stale versions explicit instead of jumping to a guessed location',async()=>{
  read.mockRejectedValue(new Error('正文已更新，旧词次快照已失效，请重新检索。'))
  const wrapper=mount(HitSectionList,{props:{target,query:emptyQuery()}})
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toContain('已失效')
  expect(wrapper.emitted('jump')).toBeUndefined()
  expect(wrapper.text()).not.toContain('重试词次')
  wrapper.unmount()
})

it('keeps completed rows when a batch fails and retries only the remaining offset', async () => {
  const second = { ...unit, id: 'second' }
  read.mockResolvedValueOnce({ rows: [unit], pages: [1], offset: 0, nextOffset: 1, total: 2 })
    .mockRejectedValueOnce(new Error('分段读取超时'))
    .mockResolvedValueOnce({ rows: [second], pages: [1], offset: 1, nextOffset: 2, total: 2 })
  const wrapper = mount(HitSectionList, { props: { target, query: emptyQuery() } })
  await flushPromises()
  expect(wrapper.attributes('data-loaded')).toBe('1')
  expect(wrapper.get('[role="alert"] button').text()).toBe('重试读取段落')
  await wrapper.get('[role="alert"] button').trigger('click')
  await flushPromises()
  expect(read.mock.calls.map(call => call.slice(2, 4))).toEqual([['sections', 0], ['sections', 1], ['sections', 1]])
  expect(wrapper.attributes('data-loaded')).toBe('2')
  expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  wrapper.unmount()
})

it('loads every batch into a continuous list without group pagination',async()=>{
  const all=Array.from({length:260},(_,index)=>({...unit,id:'u'+index,number:index+1}))
  read.mockImplementation(async(_target,_query,operation,offset,_signal,_unit,limit)=>({docId:1,count:520,terms:[],paragraphs:260,pages:[1],rows:all.slice(offset,offset+limit),total:260,offset,nextOffset:Math.min(260,offset+limit),epoch:'one'}))
  const wrapper=mount(HitSectionList,{props:{target,query:{...emptyQuery(),keyword:'北京'}}})
  await flushPromises()
  expect(wrapper.attributes('data-loaded')).toBe('260')
  expect(wrapper.attributes('data-total')).toBe('260')
  expect(read).toHaveBeenCalledTimes(3)
  expect(wrapper.find('footer').exists()).toBe(false)
  expect(wrapper.text()).not.toContain('下一组')
  wrapper.unmount()
})

it('rejects a changed snapshot while appending and disables old locations',async()=>{
  read.mockResolvedValueOnce({docId:1,count:4,terms:[],paragraphs:2,pages:[1],rows:[unit],total:2,offset:0,nextOffset:1,epoch:'old'})
    .mockResolvedValueOnce({docId:1,count:4,terms:[],paragraphs:2,pages:[1],rows:[{...unit,id:'new'}],total:2,offset:1,nextOffset:2,epoch:'new'})
  const wrapper=mount(HitSectionList,{props:{target,query:emptyQuery()}})
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toContain('已失效')
  expect(wrapper.get('.hit-section-button').attributes('disabled')).toBeDefined()
  wrapper.unmount()
})
