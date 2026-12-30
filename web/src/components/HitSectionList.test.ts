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

it('keeps stale versions explicit instead of jumping to a guessed location',async()=>{
  read.mockRejectedValue(new Error('正文已更新，旧词次快照已失效，请重新检索。'))
  const wrapper=mount(HitSectionList,{props:{target,query:emptyQuery()}})
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toContain('已失效')
  expect(wrapper.emitted('jump')).toBeUndefined()
  expect(wrapper.text()).not.toContain('重试词次')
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
