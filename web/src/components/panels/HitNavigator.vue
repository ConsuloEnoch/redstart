<script setup lang="ts">
import { Button } from '@/components/ui/button'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ChevronLeft, ChevronRight, GripHorizontal, Minus, Search, X } from '@lucide/vue'
import { adjacentHitPage, readSearchContext, type HitNavigatorState } from '../../domain/hitNavigation'
import { querySummary } from '../../domain/catalogue'
import type { PanelTab } from '../../domain/panels'
const props=defineProps<{tab:PanelTab;page:number;container:HTMLElement|null;contentReady?:boolean}>()
const emit=defineEmits<{jump:[page:number]}>()
const context=computed(()=>readSearchContext(props.tab))
const model=computed(()=>props.tab.state.hitNavigator as HitNavigatorState|undefined)
const popup=ref<HTMLElement|null>(null)
const bounds=ref({width:320,height:300,popupWidth:280,popupHeight:240})
const initialPosition=ref<{x:number;y:number}|null>(null)
let placed=false
const pages=computed(()=>context.value?.pages??[])
const description=computed(()=>context.value?querySummary(context.value.query).map((chip)=>chip.label).join('；'):'')
const index=computed(()=>pages.value.indexOf(props.page))
const previous=computed(()=>adjacentHitPage(pages.value,props.page,-1))
const next=computed(()=>adjacentHitPage(pages.value,props.page,1))
const position=computed(()=>({left:`${Math.max(8,Math.min(model.value?.x??initialPosition.value?.x??bounds.value.width-bounds.value.popupWidth-12,Math.max(8,bounds.value.width-bounds.value.popupWidth-8)))}px`,top:`${Math.max(8,Math.min(model.value?.y??initialPosition.value?.y??100,Math.max(8,bounds.value.height-bounds.value.popupHeight-8)))}px`}))
let observer:ResizeObserver|undefined
let stopDrag:(()=>void)|null=null
function measure(){
  const box=props.container?.getBoundingClientRect(),floating=popup.value?.getBoundingClientRect()
  if(box)bounds.value={width:box.width,height:box.height,popupWidth:floating?.width??Math.min(280,box.width-16),popupHeight:floating?.height??Math.min(240,box.height-16)}
  if(!box||!floating||!box.width||!box.height||placed||props.contentReady===false||!model.value||model.value.x!==undefined||model.value.y!==undefined)return
  placed=true
  const viewport=props.container!.querySelector('.document-text, .cm-scroller')?.getBoundingClientRect()??box
  const overlaps=(a:{left:number;top:number;right:number;bottom:number},b:{left:number;top:number;right:number;bottom:number})=>a.left<b.right&&a.right>b.left&&a.top<b.bottom&&a.bottom>b.top
  const hits=Array.from(props.container!.querySelectorAll('.document-text mark, .reader-search-hit')).flatMap(mark=>{
    const fragments=Array.from(mark.getClientRects())
    return fragments.length?fragments:[mark.getBoundingClientRect()]
  }).filter(hit=>hit.width>0&&hit.height>0&&overlaps(hit,viewport)).map(hit=>({
    left:Math.max(hit.left,viewport.left),top:Math.max(hit.top,viewport.top),
    right:Math.min(hit.right,viewport.right),bottom:Math.min(hit.bottom,viewport.bottom),
  }))
  if(!hits.length)return
  const maxX=Math.max(8,box.width-floating.width-8),maxY=Math.max(8,box.height-floating.height-8)
  const clamp=(value:number,max:number)=>Math.max(8,Math.min(value,max))
  const defaultPosition={x:clamp(box.width-floating.width-12,maxX),y:clamp(100,maxY)}
  const coversHit=(value:{x:number;y:number})=>hits.some(hit=>overlaps({left:box.left+value.x,top:box.top+value.y,right:box.left+value.x+floating.width,bottom:box.top+value.y+floating.height},hit))
  if(!coversHit(defaultPosition))return
  initialPosition.value=[{x:defaultPosition.x,y:maxY},{x:8,y:maxY},{x:8,y:8},{x:maxX,y:8}].find(value=>!coversHit(value))??null
}
watch([()=>props.tab.id,()=>model.value?.open,()=>model.value?.collapsed],()=>{placed=false;initialPosition.value=null;void nextTick(measure)})
watch(()=>props.contentReady,()=>void nextTick(measure))
watch([()=>props.container,popup],()=>{observer?.disconnect();if(typeof ResizeObserver!=='undefined'){observer=new ResizeObserver(measure);if(props.container)observer.observe(props.container);if(popup.value)observer.observe(popup.value)}void nextTick(measure)},{immediate:true})
onMounted(measure)
onBeforeUnmount(()=>{observer?.disconnect();stopDrag?.()})
function collapse(){if(model.value)model.value.collapsed=true}
function show(){if(model.value){model.value.open=true;model.value.collapsed=false}}
function close(){if(model.value){model.value.open=false;model.value.collapsed=false}}
function startDrag(event:MouseEvent){
  if(event.button!==0||(event.target as Element).closest('button'))return
  const box=popup.value?.getBoundingClientRect(),parent=props.container?.getBoundingClientRect();if(!box||!parent||!model.value)return
  event.preventDefault();const start={x:event.clientX,y:event.clientY,left:box.left-parent.left,top:box.top-parent.top}
  const move=(next:MouseEvent)=>{if(model.value){model.value.x=Math.max(8,Math.min(start.left+next.clientX-start.x,Math.max(8,parent.width-box.width-8)));model.value.y=Math.max(8,Math.min(start.top+next.clientY-start.y,Math.max(8,parent.height-box.height-8)))}}
  const stop=()=>{window.removeEventListener('mousemove',move);window.removeEventListener('mouseup',stop);stopDrag=null}
  stopDrag=stop;window.addEventListener('mousemove',move);window.addEventListener('mouseup',stop,{once:true})
}
</script>

<template>
  <template v-if="context && model?.open">
    <Button v-if="model.collapsed" class="hit-navigator-collapsed import-modern" variant="outline" size="sm"
      type="button" aria-label="显示命中导航" @click="show">
      <Search class="size-4" aria-hidden="true" />{{ pages.length }} 个命中页
    </Button>
    <section v-else ref="popup" class="hit-navigator import-modern" role="dialog" aria-label="命中页导航" :style="position">
      <header class="hit-navigator-drag" @mousedown="startDrag">
        <strong><GripHorizontal class="size-4" aria-hidden="true" />{{ pages.length }} 个命中页</strong>
        <TooltipProvider>
          <div>
            <Tooltip>
              <TooltipTrigger as-child>
                <Button type="button" size="icon-sm" variant="ghost" aria-label="隐藏命中导航" @click="collapse">
                  <Minus class="size-4" aria-hidden="true" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>隐藏命中导航</TooltipContent>
            </Tooltip>
            <Tooltip>
              <TooltipTrigger as-child>
                <Button type="button" size="icon-sm" variant="ghost" aria-label="关闭命中导航" @click="close">
                  <X class="size-4" aria-hidden="true" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>关闭命中导航</TooltipContent>
            </Tooltip>
          </div>
        </TooltipProvider>
      </header>
      <p class="hit-navigator-query" :title="description">{{ description }}</p>
      <div class="hit-page-list" aria-label="全部命中页">
        <Button v-for="number in pages" :key="number" size="sm" :variant="number === page ? 'default' : 'outline'"
          :aria-current="number === page ? 'page' : undefined" :aria-label="`跳转命中第 ${number} 页`" @click="emit('jump', number)">
          p.{{ number }}
        </Button>
      </div>
      <footer>
        <Button size="sm" variant="ghost" aria-label="上一处命中" :disabled="previous === null" @click="previous !== null && emit('jump', previous)">
          <ChevronLeft class="size-4" aria-hidden="true" />上一处
        </Button>
        <span role="status">{{ index >= 0 ? `${index+1} / ${pages.length}` : '当前非命中页' }}</span>
        <Button size="sm" variant="ghost" aria-label="下一处命中" :disabled="next === null" @click="next !== null && emit('jump', next)">
          下一处<ChevronRight class="size-4" aria-hidden="true" />
        </Button>
      </footer>
    </section>
  </template>
</template>
