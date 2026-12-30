import { computed, markRaw, ref, shallowRef } from 'vue'
import { defineStore } from 'pinia'
import { cloneQuery, hitsForDocument, type CatalogueQuery } from '../domain/catalogue'
import type { CatalogueDocument } from '../domain/catalogue'
import {useWorkbenchStore}from'./workbench'
import { closeTab, createGroup, emptyLayout, findGroup, findGroupForTab, findTab, groups, moveTab, newId, validateLayout,
  type DropZone, type PanelKind, type PanelTab, type WorkspaceLayoutV1, type WorkspaceLayoutV2 } from '../domain/panels'
import { dockviewToLegacy, persistedTab, validateWorkspaceV2 } from '../domain/dockviewState'
import { flushReaderDrafts, publishReaderMetadata } from '../readerData'

export interface DockAdapter {
  activeGroupId(): string | null
  group(groupId?: string): { id: string; tabs: PanelTab[]; activeTabId: string | null } | undefined
  groupForTab(id: string): string | null
  add(tab: PanelTab, groupId?: string, index?: number): void
  remove(id: string): void
  activate(id: string): void
  focus(groupId: string): void
  update(tab: PanelTab): void
  move(id: string, groupId: string, zone: DropZone, index?: number): boolean
  restore(input: WorkspaceLayoutV1 | WorkspaceLayoutV2): void
  snapshot(): unknown
}

export const usePanelStore=defineStore('panels',()=>{
  const layout=ref<WorkspaceLayoutV1>(emptyLayout());const revision=ref(0)
  const sessionTabs=ref<PanelTab[]>([]), dockExpanded=ref(false)
  const adapter=shallowRef<DockAdapter|null>(null), pendingWorkspace=shallowRef<WorkspaceLayoutV2|null>(null)
  const drag=ref<{kind:'tab';tabId:string}|{kind:'document';docId:number;page:number;docIds?:number[]}|null>(null)
  const draggingTabId=computed(()=>drag.value?.kind==='tab'?drag.value.tabId:null)
  const dropGroupId=ref<string|null>(null);const dropTabId=ref<string|null>(null);const openError=ref('')
  const activeGroupId=computed(()=>{revision.value;return adapter.value?adapter.value.activeGroupId():layout.value.activeGroupId&&findGroup(layout.value.root,layout.value.activeGroupId)?layout.value.activeGroupId:groups(layout.value.root)[0]?.id??null})
  const dockOpen=computed(()=>layout.value.dockOpen&&allTabs.value.length>0);const dockWidth=computed(()=>layout.value.dockWidth)
  const allTabs=computed(()=>adapter.value||pendingWorkspace.value?sessionTabs.value:groups(layout.value.root).flatMap((group)=>group.tabs))
  const touch=()=>{revision.value+=1}
  const currentGroup=(id?:string)=>adapter.value?adapter.value.group(id??activeGroupId.value??undefined):findGroup(layout.value.root,id??activeGroupId.value??'')
  const activeDocumentId = computed(() => { revision.value; const group = currentGroup(); const tab = group?.tabs.find(item => item.id === group.activeTabId); return tab?.kind === 'document' ? Number(tab.state.docId) : null })
  function installDockAdapter(next:DockAdapter){
    const incoming=pendingWorkspace.value??layout.value
    const previous=layout.value
    sessionTabs.value=pendingWorkspace.value?.sessionTabs??groups(previous.root).flatMap(group=>group.tabs)
    adapter.value=markRaw(next)
    try{next.restore(incoming);layout.value={...previous,root:null,activeGroupId:null};pendingWorkspace.value=null;touch()}
    catch(error){adapter.value=null;if(pendingWorkspace.value)layout.value=dockviewToLegacy(pendingWorkspace.value,sessionTabs.value);else layout.value=previous;pendingWorkspace.value=null;sessionTabs.value=[];throw error}
    return()=>{if(adapter.value===next){const snapshot=workspaceSnapshot() as WorkspaceLayoutV2;adapter.value=null;layout.value=dockviewToLegacy(snapshot,sessionTabs.value);pendingWorkspace.value=null;sessionTabs.value=[];touch()}}
  }
  function workspaceSnapshot():WorkspaceLayoutV1|WorkspaceLayoutV2{
    if(adapter.value||pendingWorkspace.value)return{version:2,engine:'dockview',engineVersion:'8.6.1',dockOpen:layout.value.dockOpen,
      dockWidth:layout.value.dockWidth,dockExpanded:dockExpanded.value,dockview:adapter.value?.snapshot()??pendingWorkspace.value!.dockview,
      sessionTabs:sessionTabs.value.map(persistedTab)}
    return layout.value
  }
  function toggleExpanded(){dockExpanded.value=!dockExpanded.value;if(dockExpanded.value)layout.value.dockOpen=true;touch()}
  function geometryChanged(){touch()}
  function publishDocumentMetadata(generation:string,libraryPath:string,document:CatalogueDocument){
    const workbench=useWorkbenchStore()
    const samePath=(left:unknown,right:string)=>typeof left==='string'&&left.replace(/\\/g,'/').toLowerCase()===right.replace(/\\/g,'/').toLowerCase()
    if(!workbench.real||workbench.generation!==generation||!samePath(workbench.libraryPath,libraryPath))return
    workbench.registerRecords([{...document}])
    publishReaderMetadata(generation,document)
    for(const item of allTabs.value){
      if(item.kind!=='document'||Number(item.state.docId)!==document.id||item.state.libraryGeneration!==generation||!samePath(item.state.libraryPath,libraryPath))continue
      item.state.document={...document}
      item.state.metadataRevision=(Number(item.state.metadataRevision)||0)+1
      item.title=document.title
    }
    touch()
  }
  function hydrate(input:unknown){try{
    if((input as {version?:number})?.version===2){const next=validateWorkspaceV2(input);sessionTabs.value=next.sessionTabs;pendingWorkspace.value=next;dockExpanded.value=next.dockExpanded;layout.value={...emptyLayout(),dockOpen:next.dockOpen,dockWidth:next.dockWidth};if(adapter.value){adapter.value.restore(next);pendingWorkspace.value=null}}
    else{layout.value=validateLayout(input);pendingWorkspace.value=null;if(adapter.value){sessionTabs.value=groups(layout.value.root).flatMap(group=>group.tabs);adapter.value.restore(layout.value);layout.value.root=null}}
    for(const item of allTabs.value){if(!useWorkbenchStore().real&&item.kind==='document'&&item.resourceKey===`document:demo:${Number(item.state.docId)}`)item.title=documentTitle(Number(item.state.docId))}touch()
  }catch(error){openError.value=error instanceof Error?error.message:String(error);if(!adapter.value)layout.value=emptyLayout();touch()}}
  function tab(kind:PanelKind,title:string,resourceKey:string,state:Record<string,unknown>,persistent:boolean):PanelTab{return{id:newId('tab'),kind,title,resourceKey,pinned:false,preview:!persistent,dirty:false,stateVersion:1,state}}
  function focusGroup(groupId:string){if(adapter.value){adapter.value.focus(groupId);touch();return}if(findGroup(layout.value.root,groupId)){layout.value.activeGroupId=groupId;touch()}}
  function activate(tabId:string){if(adapter.value){adapter.value.activate(tabId);layout.value.dockOpen=true;touch();return}const group=findGroupForTab(layout.value.root,tabId);if(group){group.activeTabId=tabId;layout.value.activeGroupId=group.id;layout.value.dockOpen=true;touch()}}
  function legacyOpen(kind:PanelKind,title:string,resourceKey:string,state:Record<string,unknown>={},persistent=true,targetGroupId?:string,index?:number){openError.value='';const target=findGroup(layout.value.root,targetGroupId??activeGroupId.value??'')??groups(layout.value.root)[0];const existing=['help','taskLog'].includes(kind)?findTab(layout.value.root,resourceKey):undefined;if(existing){activate(existing.id);return existing.id}
    const next=tab(kind,title,resourceKey,state,persistent)
    if(!target){layout.value.root=createGroup(next)}else{if(!persistent){const preview=target.tabs.find((item)=>item.preview&&!item.pinned&&!item.dirty);if(preview){const index=target.tabs.indexOf(preview);target.tabs.splice(index,1,next)}else target.tabs.push(next)}else target.tabs.splice(index??target.tabs.length,0,next);target.activeTabId=next.id}
    layout.value.activeGroupId=findGroupForTab(layout.value.root,next.id)?.id??null;layout.value.dockOpen=true;touch();return next.id}
  function open(kind:PanelKind,title:string,resourceKey:string,state:Record<string,unknown>={},persistent=true,targetGroupId?:string,index?:number){
    if(!adapter.value)return legacyOpen(kind,title,resourceKey,state,persistent,targetGroupId,index)
    openError.value=''
    const existing=['help','taskLog'].includes(kind)?allTabs.value.find(item=>item.resourceKey===resourceKey):undefined
    if(existing){activate(existing.id);return existing.id}
    const target=currentGroup(targetGroupId), next=tab(kind,title,resourceKey,state,persistent)
    const preview=!persistent?target?.tabs.find(item=>item.preview&&!item.pinned&&!item.dirty):undefined
    sessionTabs.value.push(next)
    try{adapter.value.add(next,target?.id,preview?target?.tabs.indexOf(preview):index);if(preview)close(preview.id,true)}
    catch(error){sessionTabs.value=sessionTabs.value.filter(item=>item.id!==next.id);openError.value=String(error);return undefined}
    layout.value.dockOpen=true;touch();return next.id
  }
  function copyTab(tabId: string) {
    const original = allTabs.value.find(item => item.id === tabId)
    if (!original || !['document', 'source', 'diff'].includes(original.kind)) return
    const groupId = adapter.value?.groupForTab(tabId) ?? findGroupForTab(layout.value.root, tabId)?.id
    const group = groupId ? currentGroup(groupId) : undefined
    const index = group?.tabs.findIndex(item => item.id === tabId) ?? -1
    if (!group || index < 0) return
    window.dispatchEvent(new CustomEvent('reader-copy-view', { detail: { tabId } }))
    const persisted = persistedTab(original).state
    const keys = [
      'docId', 'documentUuid', 'libraryPath', 'libraryGeneration', 'libraryUuid', 'page', 'pageUuid',
      'readerMode', 'scrollTop', 'scrollLeft', 'preserveLines', 'sourceFileId', 'sourcePageNo', 'fileId',
      'readerTextState', 'readerSourceTextState', 'readerPdfState', 'readerImageState', 'readerNavigationWidth', 'readerHitWidth', 'readerHitScrollTop',
      'readerProofHorizontal', 'readerProofVertical', 'readerProofSourceHidden',
    ]
    const state = Object.fromEntries(keys.filter(key => key in persisted).map(key => [key, persisted[key]]))
    if (state.readerTextState && typeof state.readerTextState === 'object') {
      const { selection: _selection, ...view } = state.readerTextState as Record<string, unknown>
      state.readerTextState = view
    }
    const snapshot = JSON.parse(JSON.stringify(state)) as Record<string, unknown>
    const id = open(original.kind, original.title, original.resourceKey, snapshot, true, group.id, index + 1)
    if (id) activate(id)
    return id
  }
  const documentTitle=(docId:number)=>useWorkbenchStore().documentById(docId)?.title??`文献 #${docId}`
  const available=(docId:number)=>Boolean(useWorkbenchStore().documentById(docId))
  const resource=(docId:number)=>`document:${useWorkbenchStore().real?useWorkbenchStore().generation:'demo'}:${docId}`
  const context=(docId:number)=>{const store=useWorkbenchStore(),document=store.documentById(docId);return store.real?{libraryGeneration:store.generation,libraryPath:store.libraryPath,document,...(document?.uuid?{documentUuid:document.uuid}:{})}:{}}
  function openDocument(docId:number,page=1,persistent=true,groupId?:string,reuseStart=true){
    if(!available(docId)){openError.value='文献尚未载入或已不可用。';return}
    const target=currentGroup(groupId);const active=target?.tabs.find((item)=>item.id===target.activeTabId)
    if(reuseStart&&active?.kind==='start'&&openDocumentInTab(active.id,docId,page))return active.id
    return open('document',documentTitle(docId),resource(docId),{docId,page,scrollTop:0,scrollLeft:0,...context(docId)},persistent,groupId)
  }
  function openDocumentInTab(targetId:string,docId:number,page=1){
    const target=allTabs.value.find((item)=>item.id===targetId);openError.value=''
    if(!target||!available(docId))return false
    if(target.dirty){openError.value='目标标签有未保存修改，请先保存或放弃修改。';return false}
    Object.assign(target,{kind:'document' as const,title:documentTitle(docId),resourceKey:resource(docId),state:{docId,page,scrollTop:0,scrollLeft:0,...context(docId)},preview:false})
    adapter.value?.update(target)
    activate(target.id);return true
  }
  const openSource=(docId:number,page=1)=>{const s=useWorkbenchStore();return s.real?open('source',`原件 · ${documentTitle(docId)}`,`source:${s.generation}:${docId}`,{docId,page,...context(docId)},true):open('source',`原件 · ${documentTitle(docId)}`,`source:demo:${docId}`,{docId,page},true)}
  const openDiff=(docId:number)=>{if(useWorkbenchStore().real){openError.value='可写校对尚未接入，不展示合成差异。';return}return open('diff',`校对 · ${documentTitle(docId)}`,`diff:demo:${docId}:original:edited`,{docId},true)}
  const openTaskLog=(snapshot?:import('../../electron/contracts').TaskSnapshot)=>snapshot?.task_id?open('taskLog',snapshot.job_id?`任务 #${snapshot.job_id}`:'任务进程',`task:${snapshot.session_id}:${snapshot.task_id}`,{taskId:snapshot.task_id,snapshot:JSON.parse(JSON.stringify(snapshot))},true):open('taskLog','任务进程','task:current',{taskId:'current'},true)
  const openHelp=()=>open('help','内部帮助','help:main',{route:'help'},true)
  const openNewTab=(groupId?:string)=>open('start','新建标签页',newId('start'),{},true,groupId)
  function openFromNewTab(tabId:string,docId:number){
    const current=allTabs.value.find((item)=>item.id===tabId)
    if(!current||current.kind!=='start'||!available(docId))return
    openDocumentInTab(tabId,docId,1)
  }
  function pin(tabId:string){const found=allTabs.value.find((item)=>item.id===tabId);if(found){found.pinned=true;found.preview=false;touch()}}
  function togglePin(tabId:string){const found=allTabs.value.find((item)=>item.id===tabId);if(found){found.pinned=!found.pinned;found.preview=false;touch()}}
  function promote(tabId:string){const found=allTabs.value.find((item)=>item.id===tabId);if(found){found.preview=false;touch()}}
  function close(tabId:string,force=false){const found=allTabs.value.find((item)=>item.id===tabId);if(!found||found.dirty&&!force)return false;
    if(adapter.value){adapter.value.remove(tabId);sessionTabs.value=sessionTabs.value.filter(item=>item.id!==tabId);if(!sessionTabs.value.length){layout.value.dockOpen=false;dockExpanded.value=false}}
    else{closeTab(layout.value,tabId);layout.value.activeGroupId=activeGroupId.value}touch();return true}
  async function requestClose(tabId:string){
    const found=allTabs.value.find(item=>item.id===tabId);if(!found)return false
    try{await flushReaderDrafts([tabId]);if(found.dirty&&found.state.draftSafe!==true){openError.value='草稿尚未安全保存，请重试保存后再关闭。';return false}return close(tabId,true)}
    catch(error){openError.value=`草稿保存未完成，标签已保留：${error instanceof Error?error.message:String(error)}`;return false}
  }
  function closeGroup(groupId:string,mode:'others'|'all',keepId?:string){
    const group=currentGroup(groupId);const result={closed:0,keptPinned:0,keptDirty:0};if(!group)return result
    for(const item of [...group.tabs]){if(mode==='others'&&item.id===keepId)continue;if(item.pinned){result.keptPinned++;continue}if(item.dirty){result.keptDirty++;continue}close(item.id);result.closed++}
    if(mode==='others'&&keepId&&(adapter.value?adapter.value.groupForTab(keepId)===groupId:findGroupForTab(layout.value.root,keepId)?.id===groupId)){activate(keepId)}else layout.value.activeGroupId=activeGroupId.value
    openError.value=result.keptDirty?`${result.keptDirty} 个未保存标签未关闭，请先保存或放弃修改。`:'';touch();return result
  }
  async function requestCloseGroup(groupId:string,mode:'others'|'all',keepId?:string){
    const group=currentGroup(groupId)
    const candidates=[...(group?.tabs??[])].filter(item=>!item.pinned&&!item.dirty&&(mode!=='others'||item.id!==keepId))
    for(const item of candidates)await requestClose(item.id)
    const keptDirty=group?.tabs.filter(item=>item.dirty&&(mode!=='others'||item.id!==keepId)).length??0
    if(keptDirty)openError.value=`${keptDirty} 个未保存标签未关闭，请先保存或放弃修改。`
  }
  function openDocuments(docIds:number[],groupId?:string,targetId?:string){
    const ids=[...new Set(docIds)].filter(available);const opened:string[]=[]
    const target=targetId?allTabs.value.find((item)=>item.id===targetId):undefined
    for(const [index,id]of ids.entries()){
      if(index===0&&target?.kind==='start'&&openDocumentInTab(target.id,id)){opened.push(target.id);continue}
      const tabId=openDocument(id,1,true,groupId);if(tabId)opened.push(tabId)
    }
    if(opened[0])activate(opened[0]);return opened
  }
  function openSearchHit(docId:number,page:number,query:CatalogueQuery,options:{newTab?:boolean;persistent?:boolean;expanded?:boolean}={}){
    const workbench=useWorkbenchStore();const doc=workbench.documentById(docId);if(!doc)return
    const pages=(workbench.real?workbench.hitMap.get(docId)||[]:hitsForDocument(doc,query)).map((hit)=>hit.pageNo);if(!pages.includes(page))return
    const group=currentGroup();const active=group?.tabs.find((item)=>item.id===group.activeTabId)
    const sameDocument=(item:PanelTab|undefined)=>item?.kind==='document'&&!item.dirty&&Number(item.state.docId)===docId&&(!doc.uuid||!item.state.documentUuid||item.state.documentUuid===doc.uuid)
    const current=options.newTab?undefined:sameDocument(active)?active:[...(group?.tabs??[])].reverse().find(sameDocument)
    const id=current?.id??openDocument(docId,page,Boolean(options.persistent));const selected=allTabs.value.find((item)=>item.id===id);if(!selected)return
    if (selected.state.page !== page) selected.state.readerTextState = undefined
    Object.assign(selected.state,{page,scrollTop:0,scrollLeft:0,readerHitScrollTop:0,searchContext:{version:1,query:cloneQuery(query),pages,documentRevision:doc.readerRevision},hitNavigator:{...(selected.state.hitNavigator as object??{}),open:true,collapsed:false,dockedExpanded:Boolean(options.expanded)}})
    activate(selected.id);return selected.id
  }
  function openSearchResult(docId:number){
    const workbench=useWorkbenchStore(),doc=workbench.documentById(docId)
    const first=doc&&(workbench.real?workbench.hitMap.get(docId):hitsForDocument(doc,workbench.applied))?.[0]
    return first?openSearchHit(docId,first.pageNo,workbench.applied,{newTab:true,persistent:true,expanded:true}):openDocument(docId,1,true)
  }
  function openVectorLocation(
    doc: CatalogueDocument,
    location: import('../../electron/contracts').VectorSpanLocation,
    options: { newTab?: boolean } = {},
  ) {
    const workbench = useWorkbenchStore()
    workbench.registerRecords([{ ...doc }])
    const vectorLocation = {
      token: newId('vec-loc'),
      libraryUuid: location.libraryUuid,
      documentUuid: location.documentUuid,
      pageUuid: location.pageUuid,
      docId: doc.id,
      pageId: location.pageId,
      page: location.pageNo,
      textVersion: location.textVersion,
      ranges: location.ranges.map(item => ({ start: item.start, end: item.end })),
    }
    if (!options.newTab) {
      const group = currentGroup()
      const active = group?.tabs.find(item => item.id === group.activeTabId)
      const sameDoc = (item: PanelTab | undefined) =>
        item?.kind === 'document' &&
        Number(item.state.docId) === doc.id &&
        (!doc.uuid || !item.state.documentUuid || item.state.documentUuid === doc.uuid)
      const existing = sameDoc(active)
        ? active
        : [...(group?.tabs ?? [])].reverse().find(sameDoc) ?? [...allTabs.value].reverse().find(sameDoc)
      if (existing) {
        existing.state.vectorLocation = vectorLocation
        activate(existing.id)
        touch()
        return existing.id
      }
    }
    const id = open(
      'document',
      doc.title,
      resource(doc.id),
      {
        docId: doc.id,
        page: location.pageNo,
        scrollTop: 0,
        scrollLeft: 0,
        ...context(doc.id),
        vectorLocation,
      },
      true,
    )
    if (id) activate(id)
    return id
  }
  function move(tabId:string,groupId:string,zone:DropZone,index?:number){if(adapter.value){const changed=adapter.value.move(tabId,groupId,zone,index);if(changed)touch();return changed}const changed=moveTab(layout.value,tabId,groupId,zone,index);if(changed){layout.value.activeGroupId=findGroupForTab(layout.value.root,tabId)?.id??null;touch()}return changed}
  function setSplitRatio(splitId:string,ratio:number){const walk=(node:any):boolean=>{if(!node)return false;if(node.type==='split'&&node.id===splitId){node.ratio=Math.max(.15,Math.min(.85,ratio));return true}return node.type==='split'&&(walk(node.first)||walk(node.second))};if(walk(layout.value.root))touch()}
  function resizeDock(width:number){layout.value.dockWidth=Math.max(320,Math.min(1000,Math.round(width)));touch()}
  function toggleDock(){if(allTabs.value.length)layout.value.dockOpen=!layout.value.dockOpen;if(!layout.value.dockOpen)dockExpanded.value=false;touch()}
  function startDrag(tabId:string|null){drag.value=tabId?{kind:'tab',tabId}:null;dropGroupId.value=null;dropTabId.value=null}
  function startDocumentDrag(docId:number,page=1,docIds?:number[]){drag.value={kind:'document',docId,page,...(docIds&&docIds.length>1?{docIds:[...docIds]}:{})};dropGroupId.value=null;dropTabId.value=null}
  function endDrag(){drag.value=null;dropGroupId.value=null;dropTabId.value=null}
  return{layout,revision,sessionTabs,dockExpanded,drag,draggingTabId,dropGroupId,dropTabId,openError,activeGroupId,activeDocumentId,dockOpen,dockWidth,allTabs,installDockAdapter,workspaceSnapshot,geometryChanged,toggleExpanded,publishDocumentMetadata,hydrate,focusGroup,activate,openDocument,openDocumentInTab,openDocuments,openSearchHit,openSearchResult,openVectorLocation,openSource,openDiff,openTaskLog,openHelp,openNewTab,openFromNewTab,copyTab,pin,togglePin,promote,close,requestClose,closeGroup,requestCloseGroup,move,setSplitRatio,resizeDock,toggleDock,startDrag,startDocumentDrag,endDrag}
})
