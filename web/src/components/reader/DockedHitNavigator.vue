<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { PanelLeftClose, PanelLeftOpen, PanelTopClose, PanelTopOpen } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import HitSectionList from '../HitSectionList.vue'
import type { HitStatistics, HitJump } from '../../hitStatistics'
import { readSearchContext, type HitNavigatorState } from '../../domain/hitNavigation'
import { querySummary } from '../../domain/catalogue'
import type { PanelTab } from '../../domain/panels'

const props=defineProps<{
  tab:PanelTab;page:number;generation:string;docId:number;documentUuid?:string;libraryUuid?:string;revision?:number
  busy?:boolean;dirty?:boolean;visible?:boolean;sideAvailable?:boolean;listOnly?:boolean;statistics?:HitStatistics
}>()
const emit=defineEmits<{hide:[];return:[];section:[target:HitJump]}>()
const context=computed(()=>readSearchContext(props.tab))
const model=computed(()=>props.tab.state.hitNavigator as HitNavigatorState|undefined)
const pages=computed(()=>context.value?.pages??[])
const index=computed(()=>pages.value.indexOf(props.page))
const description=computed(()=>context.value?querySummary(context.value.query).map(chip=>chip.label).join('；'):'')
const expanded=computed(()=>props.listOnly || Boolean(model.value?.dockedExpanded))
const changed=computed(()=>props.revision!==undefined&&context.value?.documentRevision!==undefined&&props.revision!==context.value.documentRevision)
const sectionSummary=ref<HitStatistics>()
const summary=computed(()=>changed.value?undefined:props.statistics??sectionSummary.value)
const target=computed(()=>({generation:props.generation,docId:props.docId,documentUuid:props.documentUuid,libraryUuid:props.libraryUuid,
  revision:context.value?.documentRevision??props.revision,pages:pages.value}))
const toggleIcon=computed(()=>props.sideAvailable?(expanded.value?PanelLeftClose:PanelLeftOpen):(expanded.value?PanelTopClose:PanelTopOpen))
watch(()=>JSON.stringify(context.value),()=>{sectionSummary.value=undefined})
function toggle(){if(model.value)model.value.dockedExpanded=!expanded.value}
function hide(){if(model.value){model.value.open=false;emit('hide')}}
</script>

<template>
  <section v-if="context&&model" v-show="model.open" class="search-modern reader-search-dock" :data-expanded="expanded" :data-placement="listOnly ? 'list' : sideAvailable ? 'side' : 'top'" aria-label="文献命中导航"
    @keydown.esc="listOnly && emit('return')">
    <header v-if="listOnly" class="reader-search-summary">
      <Button variant="ghost" size="xs" @click="emit('return')">返回正文</Button>
      <span class="reader-search-query" :title="description">{{ pages.length }} 个命中页 · {{ description }}</span>
    </header>
    <header v-else class="reader-search-summary">
      <span class="reader-search-count">
        <span>本书 {{ pages.length }} 个命中页 · {{ summary ? `${summary.count} 次关键词出现` : changed ? '词次已失效' : '词次待统计' }}</span>
        <span role="status">{{ index >= 0 ? `当前 ${index + 1} / ${pages.length}` : '非命中页' }}</span>
      </span>
      <span class="reader-search-query" :title="description" :aria-label="description">{{description}}</span>
      <div class="reader-search-actions">
        <Button variant="ghost" size="xs" :aria-label="expanded?'收起命中段落列表':'展开命中段落列表'" :aria-expanded="expanded" @click="toggle"><component :is="toggleIcon" class="size-4" aria-hidden="true" />{{expanded?'收起列表':'展开列表'}}</Button>
        <Button variant="ghost" size="xs" aria-label="隐藏检索导航" @click="hide">隐藏导航</Button>
      </div>
    </header>
    <div v-show="expanded" class="reader-search-list-area">
      <p v-if="changed" class="hit-section-status" role="status">正文已更新，旧定位已失效，请重新检索。</p>
      <HitSectionList v-if="!changed" :target="target" :query="context.query" :visible="visible&&model.open&&expanded" :busy="busy" :dirty="dirty" :active-page="page" :initial-scroll-top="Number(tab.state.readerHitScrollTop)||0" @scroll="tab.state.readerHitScrollTop=$event" @summary="sectionSummary=$event" @jump="emit('section',$event)" />
    </div>
  </section>
</template>
