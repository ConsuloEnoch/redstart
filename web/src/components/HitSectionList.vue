<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { useVirtualizer } from '@tanstack/vue-virtual'
import { Button } from '@/components/ui/button'
import type { CatalogueQuery } from '../domain/catalogue'
import { readHitAnalysis, type HitSection, type SectionResponse, type OccurrenceResponse, type StatisticsTarget, type HitJump } from '../hitStatistics'
import { pageCaption } from '../searchResults'

const props=withDefaults(defineProps<{target:StatisticsTarget;query:CatalogueQuery;visible?:boolean;busy?:boolean;dirty?:boolean;activePage?:number;initialScrollTop?:number}>(),{visible:true,initialScrollTop:0})
const emit=defineEmits<{jump:[target:HitJump];scroll:[top:number];summary:[summary:SectionResponse]}>()
const viewport=ref<HTMLElement|null>(null),rows=shallowRef<HitSection[]>([]),result=shallowRef<SectionResponse>()
const loading=ref(false),error=ref(''),selected=shallowRef<HitSection>(),occurrences=shallowRef<OccurrenceResponse>(),occurrenceIndex=ref(0),locating=ref(false)
const stale=computed(()=>/更新|失效|改变|身份/.test(error.value))
const virtual=computed(()=>rows.value.length>60)
const virtualizer=useVirtualizer<HTMLElement,HTMLElement>(computed(()=>({
  count:virtual.value?rows.value.length:0,getScrollElement:()=>viewport.value,
  getItemKey:(index:number)=>rows.value[index]!.id,estimateSize:()=>76,overscan:6,
})))
const items=computed(()=>virtual.value?virtualizer.value.getVirtualItems().map(item=>({index:item.index,start:item.start,key:String(item.key)}))
  :rows.value.map((unit,index)=>({index,start:0,key:unit.id})))
const totalHeight=computed(()=>virtualizer.value.getTotalSize())
const showPage=computed(()=>(props.target.pages?.length??result.value?.pages.length??0)>1)
const contextKey=computed(()=>JSON.stringify([props.target,props.query]))
let serial=0,controller:AbortController|undefined,occurrenceController:AbortController|undefined,disposed=false,restored=false,userPosition=false,restoreTop=props.initialScrollTop
function measure(element:unknown){if(virtual.value&&element instanceof HTMLElement)virtualizer.value.measureElement(element)}
function remember(){if(props.visible&&viewport.value)emit('scroll',viewport.value.scrollTop)}
function metadata(unit:HitSection,full=false){
  const kind=unit.kind==='code'?'代码块':unit.kind==='table'?'表格行':unit.kind==='html'||unit.kind==='source'?'源码块':''
  const path=unit.path.join(' › ')
  return [showPage.value?pageCaption(unit.pageNo,unit.label):'',`${unit.count} 次`,!full&&path.length>36?'…'+path.slice(-36):path,kind].filter(Boolean).join(' · ')
}
async function load(){
  if(!props.visible||loading.value||result.value&&rows.value.length===result.value.total)return
  const ticket=++serial,local=new AbortController();controller=local;loading.value=true;error.value=''
  try{
    do{
      const offset=rows.value.length
      const value=await readHitAnalysis<SectionResponse>(props.target,props.query,'sections',offset,local.signal,undefined,128)
      if(ticket!==serial||disposed||local.signal.aborted)return
      if(value.offset!==offset||value.nextOffset!==offset+value.rows.length||value.total<value.nextOffset
        ||value.nextOffset===offset&&value.total>offset)throw new Error('段落列表读取未前进，请重试。')
      if(result.value&&((result.value.epoch!==undefined&&result.value.epoch!==value.epoch)
        ||result.value.queryKey!==value.queryKey||result.value.total!==value.total))throw new Error('资料已更新，段落快照已失效，请重新检索。')
      const ids=new Set(rows.value.map(unit=>unit.id))
      for(const unit of value.rows){if(ids.has(unit.id))throw new Error('段落位置重复，请重新检索。');ids.add(unit.id)}
      rows.value=[...rows.value,...value.rows];result.value=value;emit('summary',value)
      await nextTick()
      if(!restored&&viewport.value){viewport.value.scrollTop=restoreTop;restored=true}
    }while(rows.value.length<result.value!.total)
    await nextTick()
    if(!userPosition&&viewport.value)viewport.value.scrollTop=restoreTop
  }catch(reason){if(ticket===serial&&!local.signal.aborted)error.value=reason instanceof Error?reason.message:String(reason)}
  finally{if(ticket===serial)loading.value=false}
}
function jump(value:OccurrenceResponse,index:number){
  if(props.dirty||props.busy||stale.value)return
  const item=value.rows.find(row=>row.index===index)
  if(item)emit('jump',{page:value.pageNo,range:item.range,textVersion:value.textVersion,unitId:value.unitId,index})
}
async function choose(unit:HitSection,index=0){
  if(props.dirty||props.busy||stale.value)return
  selected.value=unit;occurrenceIndex.value=index;occurrenceController?.abort()
  const local=new AbortController();occurrenceController=local;locating.value=true
  try{
    const value=await readHitAnalysis<OccurrenceResponse>(props.target,props.query,'occurrences',Math.floor(index/20)*20,local.signal,unit.id)
    if(local.signal.aborted||disposed)return
    occurrences.value=value;jump(value,index)
  }catch(reason){if(!local.signal.aborted)error.value=reason instanceof Error?reason.message:String(reason)}
  finally{if(occurrenceController===local)locating.value=false}
}
function move(direction:number){
  const unit=selected.value,index=occurrenceIndex.value+direction
  if(!unit||index<0||index>=unit.count||props.busy||props.dirty||locating.value||stale.value)return
  occurrenceIndex.value=index
  if(occurrences.value?.rows.some(row=>row.index===index))jump(occurrences.value,index)
  else void choose(unit,index)
}
watch(contextKey,()=>{
  serial++;controller?.abort();occurrenceController?.abort();loading.value=false;locating.value=false
  rows.value=[];result.value=undefined;selected.value=undefined;occurrences.value=undefined;error.value='';restored=false;userPosition=false;restoreTop=props.initialScrollTop
  if(viewport.value)viewport.value.scrollTop=0
  void load()
},{immediate:true})
watch(()=>props.visible,visible=>{
  if(visible){const top=props.initialScrollTop;void load();void nextTick(()=>{if(viewport.value)viewport.value.scrollTop=top})}
  else{serial++;controller?.abort();occurrenceController?.abort();loading.value=false;locating.value=false}
})
onBeforeUnmount(()=>{disposed=true;serial++;controller?.abort();occurrenceController?.abort()})
</script>

<template>
  <section ref="viewport" class="hit-section-list" aria-label="章节与段落命中" :aria-busy="loading" :data-loaded="rows.length" :data-total="result?.total" @scroll="remember" @wheel.passive="userPosition=true" @pointerdown="userPosition=true">
    <p v-if="loading" role="status" class="hit-section-status">正在读取命中段落<span v-if="result"> · {{rows.length}} / {{result.total}}</span>…</p>
    <p v-if="result?.matches===false" role="status" class="hit-section-status">当前正文不再满足原查询，请重新检索。</p>
    <p v-if="error" role="alert" class="hit-section-status text-destructive">{{error}} <Button v-if="!stale" size="xs" variant="ghost" @click="load">重试词次</Button></p>
    <p v-if="dirty" role="status" class="hit-section-status">正文未保存，保存后可精确定位。</p>
    <ul class="hit-section-rows" :style="virtual?{height:totalHeight+'px'}:undefined">
      <li v-for="item in items" :key="item.key" :ref="measure" :data-index="item.index" class="hit-section-row" :class="{'is-selected':selected?.id===rows[item.index]!.id,'is-virtual':virtual}" :style="virtual?{transform:`translateY(${item.start}px)`}:undefined">
        <Button class="hit-section-button" variant="ghost" :disabled="busy||dirty||stale" :aria-current="selected?.id===rows[item.index]!.id?'location':undefined" :aria-label="`定位${pageCaption(rows[item.index]!.pageNo,rows[item.index]!.label)}${rows[item.index]!.path.join('，')||'未分章'}命中段落`" @click="choose(rows[item.index]!)">
          <span class="hit-section-meta" :title="metadata(rows[item.index]!,true)">{{metadata(rows[item.index]!)}}</span><span class="hit-section-snippet"><template v-for="(segment,index) in rows[item.index]!.segments" :key="index"><mark v-if="segment.hit" class="bg-search-hit text-search-hit-foreground">{{segment.text}}</mark><template v-else>{{segment.text}}</template></template></span>
        </Button>
        <div v-if="selected?.id===rows[item.index]!.id" class="hit-occurrence-controls" aria-label="段内逐处定位">
          <span>本段 {{occurrenceIndex+1}} / {{selected.count}} 次<span v-if="locating"> · 定位中</span></span>
          <Button size="xs" variant="ghost" :disabled="busy||dirty||locating||stale||occurrenceIndex===0" @click="move(-1)">上一处词次</Button>
          <Button size="xs" variant="ghost" :disabled="busy||dirty||locating||stale||occurrenceIndex+1>=selected.count" @click="move(1)">下一处词次</Button>
        </div>
      </li>
    </ul>
    <p v-if="result&&!loading&&!result.total&&!error" class="hit-section-status">没有正向命中段落，文献或排除条件匹配仍保留。</p>
  </section>
</template>
