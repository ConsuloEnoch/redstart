import{beforeEach,describe,expect,it}from'vitest';import{createPinia,setActivePinia}from'pinia';import{closeTab,createGroup,emptyLayout,groups,moveTab,newId,normalize,validateLayout,type PanelTab}from'./panels';import{usePanelStore}from'../stores/panels'
import { emptyQuery } from './catalogue'
import { useWorkbenchStore } from '../stores/workbench'
const tab=(name:string):PanelTab=>({id:newId('tab'),kind:'document',title:name,resourceKey:`document:demo:${name}`,pinned:true,dirty:false,stateVersion:1,state:{docId:name}})
beforeEach(()=>setActivePinia(createPinia()))
describe('panel tree',()=>{
  it('keeps preview separate from fixed protection and allows independent duplicate books',()=>{const store=usePanelStore();const first=store.openDocument(1,3,false);store.openDocument(2,5,false);expect(store.allTabs).toHaveLength(1);expect(store.allTabs[0].state.docId).toBe(2);const kept=store.allTabs[0].id;store.pin(kept);const again=store.openDocument(2,9,true);expect(again).not.toBe(kept);expect(store.allTabs).toHaveLength(2);expect(store.allTabs[0].state.page).toBe(5);expect(store.allTabs[0].pinned).toBe(true);expect(store.allTabs[1].pinned).toBe(false);expect(first).not.toBe(again)})
  it('builds arbitrary horizontal and vertical nesting by edge drops',()=>{const store=usePanelStore();store.openDocument(1,1,true);const rootGroup=groups(store.layout.root)[0];store.openSource(1);const source=store.allTabs.find((item)=>item.kind==='source')!;expect(store.move(source.id,rootGroup.id,'right')).toBe(true);expect(store.layout.root?.type).toBe('split');const left=groups(store.layout.root)[0];store.openDiff(1);const diff=store.allTabs.find((item)=>item.kind==='diff')!;expect(store.move(diff.id,left.id,'bottom')).toBe(true);expect(groups(store.layout.root)).toHaveLength(3);expect(store.layout.root?.type==='split'&&store.layout.root.first.type).toBe('split')})
  it('collapses empty groups and clamps split ratios',()=>{const a=tab('a'),b=tab('b');const layout=emptyLayout();layout.root=createGroup(a);const group=layout.root;group.tabs.push(b);moveTab(layout,b.id,group.id,'right');expect(layout.root?.type).toBe('split');if(layout.root?.type==='split')layout.root.ratio=.99;closeTab(layout,b.id);expect(normalize(layout.root)?.type).toBe('group');expect(groups(layout.root)).toHaveLength(1)})
  it('validates persisted layouts and clears dirty state on restore',()=>{const value={version:1,dockOpen:true,dockWidth:50,root:{type:'group',id:'g',activeTabId:'t',tabs:[{id:'t',kind:'diff',title:'d',resourceKey:'diff:x',pinned:true,dirty:true,stateVersion:1,state:{}}]}};const restored=validateLayout(value);expect(restored.dockWidth).toBe(320);expect(groups(restored.root)[0].tabs[0].dirty).toBe(false);expect(()=>validateLayout({version:2})).toThrow()})
  it('refuses to close dirty panels unless discard is explicit',()=>{const store=usePanelStore();const id=store.openDiff(1);store.allTabs.find((item)=>item.id===id)!.dirty=true;expect(store.close(id)).toBe(false);expect(store.allTabs).toHaveLength(1);expect(store.close(id,true)).toBe(true);expect(store.allTabs).toHaveLength(0)})
  it('opens new tabs in their target group and replaces the starter with a selected book',()=>{
    const store=usePanelStore();store.openDocument(1,7,true);const book2=store.openDocument(2,1,true)
    store.move(book2,groups(store.layout.root)[0].id,'right');const target=groups(store.layout.root)[1]
    const starter=store.openNewTab(target.id);expect(target.activeTabId).toBe(starter)
    store.openFromNewTab(starter,3)
    expect(target.tabs.find((item)=>item.id===starter)).toMatchObject({kind:'document',state:{docId:3,page:1},pinned:false,preview:false})
    const duplicate=store.openNewTab(target.id);store.openFromNewTab(duplicate,1)
    expect(store.allTabs).toHaveLength(4);expect(store.allTabs.find((item)=>item.state.docId===1)?.state.page).toBe(7)
    expect(target.tabs.find((item)=>item.id===duplicate)?.state.page).toBe(1);expect(target.activeTabId).toBe(duplicate)
  })
  it('preserves distinct blank tabs and upgrades legacy document titles on restore',()=>{
    const store=usePanelStore();const doc=store.openDocument(1,1,true)
    store.allTabs.find((item)=>item.id===doc)!.title='文献 #1'
    store.openNewTab();store.openNewTab();const payload=JSON.parse(JSON.stringify(store.layout))
    store.hydrate(payload)
    expect(store.allTabs.filter((item)=>item.kind==='start')).toHaveLength(2)
    expect(new Set(store.allTabs.map((item)=>item.resourceKey)).size).toBe(3)
    expect(store.allTabs.find((item)=>item.id===doc)?.title).toBe('铁路资料汇编（演示 001）')
  })
  it('opens books in the focused group and reuses an active empty tab there',()=>{
    const store=usePanelStore();store.openDocument(1,1,true);const second=store.openDocument(2,1,true)
    store.move(second,groups(store.layout.root)[0].id,'right');const target=groups(store.layout.root)[1]
    store.focusGroup(target.id);store.openDocument(3,1,true)
    expect(target.tabs.map((tab)=>tab.state.docId)).toEqual([2,3]);expect(groups(store.layout.root)[0].tabs).toHaveLength(1)
    const blank=store.openNewTab(target.id);store.openDocument(4,1,true)
    expect(target.tabs.find((tab)=>tab.id===blank)).toMatchObject({kind:'document',state:{docId:4}})
    const saved=JSON.parse(JSON.stringify(store.layout));store.hydrate(saved);expect(store.activeGroupId).toBe(target.id)
  })
  it('replaces only the explicit target, keeps other copies and protects dirty targets',()=>{
    const store=usePanelStore();const first=store.openDocument(1,1,true);const second=store.openDocument(2,1,true)
    store.move(second,groups(store.layout.root)[0].id,'right');const target=groups(store.layout.root)[1]
    expect(store.openDocumentInTab(second,1,7)).toBe(true)
    expect(store.allTabs).toHaveLength(2);expect(store.allTabs.find((item)=>item.id===first)?.state.page).toBe(1);expect(store.allTabs.find((item)=>item.id===second)?.state.page).toBe(7)
    expect(store.activeGroupId).toBe(target.id)
    target.tabs[0].dirty=true;expect(store.openDocumentInTab(second,3)).toBe(false);expect(target.tabs[0].state.docId).toBe(1)
    expect(store.openError).toContain('未保存')
  })
  it('resets every hover target when a drag is ended or a new drag begins',()=>{
    const store=usePanelStore();const id=store.openDocument(1,1,true)
    store.startDrag(id);store.dropGroupId=store.activeGroupId;store.dropTabId=id
    store.startDocumentDrag(2,4);expect(store.drag).toEqual({kind:'document',docId:2,page:4});expect(store.dropGroupId).toBeNull()
    store.endDrag();expect(store.drag).toBeNull();expect(store.dropTabId).toBeNull();expect(store.dropGroupId).toBeNull()
  })
  it('joining a single tab to its own group never removes that group or siblings',()=>{
    const store=usePanelStore();store.openDocument(1,1,true);const second=store.openDocument(2,1,true)
    store.move(second,groups(store.layout.root)[0].id,'right');const target=groups(store.layout.root)[1];const before=JSON.stringify(store.layout)
    expect(store.move(second,target.id,'center')).toBe(true);expect(JSON.stringify(store.layout)).toBe(before);expect(groups(store.layout.root)).toHaveLength(2)
  })
  it('group-wide closing protects fixed tabs and never affects another group',()=>{
    const store=usePanelStore();const a=store.openDocument(1,1,true)!;const b=store.openDocument(2,1,true)!;store.openDocument(3,1,true)
    const left=groups(store.layout.root)[0];const d=store.openDocument(4,1,true)!;store.move(d,left.id,'right');store.pin(a)
    expect(store.closeGroup(left.id,'others',b)).toEqual({closed:1,keptPinned:1,keptDirty:0})
    expect(left.tabs.map((item)=>item.id)).toEqual([a,b]);expect(groups(store.layout.root)[1].tabs[0].id).toBe(d)
    expect(store.closeGroup(left.id,'all').closed).toBe(1);expect(left.tabs[0].id).toBe(a)
    expect(store.close(a)).toBe(true);expect(store.allTabs.map((item)=>item.id)).toEqual([d])
  })
  it('restores explicit fixed state while old persistent tabs are not all marked fixed',()=>{
    const store=usePanelStore();const id=store.openDocument(1,1,true)!;store.pin(id)
    store.hydrate(JSON.parse(JSON.stringify(store.layout)));expect(store.allTabs[0]).toMatchObject({pinned:true,preview:false})
    const legacy=JSON.parse(JSON.stringify(store.layout));delete legacy.tabPolicyVersion;store.hydrate(legacy)
    expect(store.allTabs[0]).toMatchObject({pinned:false,preview:false})
  })
  it('batch opens every selected book including duplicates and preserves the selection snapshot',()=>{
    const store=usePanelStore();const original=store.openDocument(1,7,true)!
    const ids=Array.from({length:123},(_,index)=>index+1);const opened=store.openDocuments(ids)
    expect(opened).toHaveLength(123);expect(store.allTabs).toHaveLength(124);expect(store.allTabs.find((item)=>item.id===original)?.state.page).toBe(7)
    expect(validateLayout(JSON.parse(JSON.stringify(store.layout))).root).not.toBeNull()
    const selected=[1,2,3];store.startDocumentDrag(1,1,selected);selected.push(4);expect(store.drag?.kind==='document'&&store.drag.docIds).toEqual([1,2,3])
  })
  it('bulk close retains dirty tabs as well as fixed ones',()=>{
    const store=usePanelStore();const id=store.openDocument(1,1,true)!;store.allTabs[0].dirty=true
    expect(store.closeGroup(store.activeGroupId!,'all')).toEqual({closed:0,keptPinned:0,keptDirty:1})
    expect(store.allTabs[0].id).toBe(id);expect(store.openError).toContain('未保存')
  })
  it('search hit pages belong to each tab snapshot and page clicks reuse only the chosen copy',()=>{
    const store=usePanelStore();const query=emptyQuery();query.keyword='铁路 AND 地方经济'
    const first=store.openSearchHit(1,3,query)!;const copy=store.openDocument(1,7,true)!
    expect(store.openSearchHit(1,1,query)).toBe(copy);expect(store.allTabs).toHaveLength(2)
    const next=emptyQuery();next.keyword='人物活动';store.openSearchHit(1,2,next)
    const a=store.allTabs.find((item)=>item.id===first)!,b=store.allTabs.find((item)=>item.id===copy)!
    expect((a.state.searchContext as any).pages).toHaveLength(21);expect((b.state.searchContext as any).pages).toHaveLength(11)
    query.keyword='教育';expect((a.state.searchContext as any).query.keyword).toBe('铁路 AND 地方经济');expect(a.state.page).toBe(3);expect(b.state.page).toBe(2)
  })
  it('opens a result with its query navigation in an independent persistent tab',()=>{
    const workbench=useWorkbenchStore();workbench.draft.keyword='铁路 AND 地方经济';workbench.applyDraft()
    const store=usePanelStore(),old=store.openDocument(1,7,true)!
    store.allTabs.find(tab=>tab.id===old)!.dirty=true
    const next=store.openSearchResult(1)!,tab=store.allTabs.find(tab=>tab.id===next)!
    expect(next).not.toBe(old);expect(tab.preview).toBe(false)
    expect(tab.state.searchContext).toMatchObject({query:{keyword:'铁路 AND 地方经济'}})
    expect(tab.state.hitNavigator).toMatchObject({open:true,dockedExpanded:true})
    expect(store.allTabs.find(tab=>tab.id===old)!.state.page).toBe(7)
    workbench.draft.keyword='教育';workbench.applyDraft()
    expect((tab.state.searchContext as any).query.keyword).toBe('铁路 AND 地方经济')
  })
  it('keeps ordinary document opening when there is no positive fulltext hit',()=>{
    const store=usePanelStore(),id=store.openSearchResult(1)
    expect(store.allTabs.find(tab=>tab.id===id)!.state.searchContext).toBeUndefined()
  })
})
