export type PanelKind = 'document' | 'source' | 'diff' | 'taskLog' | 'help' | 'start'
export type DropZone = 'center' | 'left' | 'right' | 'top' | 'bottom'

export interface PanelTab {
  id: string; kind: PanelKind; title: string; resourceKey: string
  pinned: boolean; preview?:boolean; dirty: boolean; stateVersion: 1; state: Record<string, unknown>
}
export interface PanelGroup { type:'group'; id:string; tabs:PanelTab[]; activeTabId:string|null }
export interface PanelSplit { type:'split'; id:string; direction:'horizontal'|'vertical'; ratio:number; first:PanelNode; second:PanelNode }
export type PanelNode=PanelGroup|PanelSplit
export interface WorkspaceLayoutV1 { version:1; dockOpen:boolean; dockWidth:number; root:PanelNode|null; activeGroupId?:string|null; tabPolicyVersion?:2 }
export interface WorkspaceLayoutV2 {
  version: 2
  engine: 'dockview'
  engineVersion: string
  dockOpen: boolean
  dockWidth: number
  dockExpanded: boolean
  dockview: unknown
  sessionTabs: PanelTab[]
}

export const newId=(prefix:string)=>`${prefix}-${crypto.randomUUID?.()??`${Date.now()}-${Math.random()}`}`
export const emptyLayout=():WorkspaceLayoutV1=>({version:1,dockOpen:false,dockWidth:420,root:null,activeGroupId:null,tabPolicyVersion:2})
export const createGroup=(tab?:PanelTab):PanelGroup=>({type:'group',id:newId('group'),tabs:tab?[tab]:[],activeTabId:tab?.id??null})

export function groups(node:PanelNode|null):PanelGroup[]{if(!node)return[];return node.type==='group'?[node]:[...groups(node.first),...groups(node.second)]}
export function findTab(node:PanelNode|null,resourceKey:string):PanelTab|undefined{return groups(node).flatMap((group)=>group.tabs).find((tab)=>tab.resourceKey===resourceKey)}
export function findGroupForTab(node:PanelNode|null,tabId:string):PanelGroup|undefined{return groups(node).find((group)=>group.tabs.some((tab)=>tab.id===tabId))}
export function findGroup(node:PanelNode|null,id:string):PanelGroup|undefined{return groups(node).find((group)=>group.id===id)}
export function minimumPanelSize(node:PanelNode):{width:number;height:number}{
  if(node.type==='group')return{width:280,height:180}
  const a=minimumPanelSize(node.first),b=minimumPanelSize(node.second)
  return node.direction==='horizontal'?{width:a.width+b.width+5,height:Math.max(a.height,b.height)}:{width:Math.max(a.width,b.width),height:a.height+b.height+5}
}
export function replacePanelTab(layout:WorkspaceLayoutV1,targetId:string,incoming:PanelTab):boolean{
  const target=findGroupForTab(layout.root,targetId);const current=target?.tabs.find((tab)=>tab.id===targetId)
  if(!target||!current||current.dirty&&current.id!==incoming.id)return false
  if(current.id!==incoming.id){detach(layout.root,incoming.id);const index=target.tabs.findIndex((tab)=>tab.id===targetId);target.tabs.splice(index,1,incoming)}
  target.activeTabId=incoming.id;layout.root=normalize(layout.root);layout.activeGroupId=target.id;layout.dockOpen=true;return true
}

export function normalize(node:PanelNode|null):PanelNode|null {
  if(!node)return null
  if(node.type==='group'){if(!node.tabs.length)return null;if(!node.tabs.some((tab)=>tab.id===node.activeTabId))node.activeTabId=node.tabs[0].id;return node}
  const first=normalize(node.first);const second=normalize(node.second)
  if(!first)return second;if(!second)return first
  node.first=first;node.second=second;node.ratio=Math.max(.15,Math.min(.85,node.ratio));return node
}

function replace(node:PanelNode,targetId:string,replacement:PanelNode):PanelNode {if(node.id===targetId)return replacement;if(node.type==='split'){node.first=replace(node.first,targetId,replacement);node.second=replace(node.second,targetId,replacement)}return node}
function detach(node:PanelNode|null,tabId:string):PanelTab|undefined {const group=findGroupForTab(node,tabId);if(!group)return;const index=group.tabs.findIndex((tab)=>tab.id===tabId);const [tab]=group.tabs.splice(index,1);if(group.activeTabId===tabId)group.activeTabId=group.tabs[Math.min(index,group.tabs.length-1)]?.id??null;return tab}

export function moveTab(layout:WorkspaceLayoutV1,tabId:string,targetGroupId:string,zone:DropZone,index?:number):boolean {
  const source=findGroupForTab(layout.root,tabId);const target=findGroup(layout.root,targetGroupId)
  if(!source||!target)return false
  // Reordering within a group must not detach/normalize its sole tab: that
  // would remove the target before the tab can be inserted again.
  if(source.id===target.id&&zone==='center'){
    const old=source.tabs.findIndex((item)=>item.id===tabId);const [tab]=source.tabs.splice(old,1)
    source.tabs.splice(Math.max(0,Math.min(source.tabs.length,index??source.tabs.length)),0,tab);source.activeTabId=tab.id;return true
  }
  if(zone!=='center'&&source.id===target.id&&source.tabs.length===1)return false
  const tab=detach(layout.root,tabId);if(!tab)return false
  layout.root=normalize(layout.root)
  const liveTarget=findGroup(layout.root,targetGroupId)
  if(!liveTarget){source.tabs.push(tab);source.activeTabId=tab.id;layout.root=normalize(layout.root);return false}
  if(zone==='center'){const at=Math.max(0,Math.min(liveTarget.tabs.length,index??liveTarget.tabs.length));liveTarget.tabs.splice(at,0,tab);liveTarget.activeTabId=tab.id;return true}
  const incoming=createGroup(tab);const direction=zone==='left'||zone==='right'?'horizontal':'vertical';const before=zone==='left'||zone==='top'
  const split:PanelSplit={type:'split',id:newId('split'),direction,ratio:.5,first:before?incoming:liveTarget,second:before?liveTarget:incoming}
  layout.root=replace(layout.root!,liveTarget.id,split);return true
}

export function closeTab(layout:WorkspaceLayoutV1,tabId:string):PanelTab|undefined {const tab=detach(layout.root,tabId);layout.root=normalize(layout.root);if(!layout.root)layout.dockOpen=false;return tab}

export function validateLayout(input:unknown):WorkspaceLayoutV1 {
  if(!input||typeof input!=='object'||(input as any).version!==1)throw new Error('工作区布局版本无效。')
  const raw=input as any;const seen=new Set<string>();const seenTabs=new Set<string>();let count=0
  const visit=(node:any):PanelNode=>{if(!node||typeof node!=='object'||typeof node.id!=='string'||seen.has(node.id)||++count>256)throw new Error('工作区布局节点无效。');seen.add(node.id)
    if(node.type==='group'){if(!Array.isArray(node.tabs)||node.tabs.length>4096)throw new Error('面板标签无效。');const tabs=node.tabs.map((tab:any)=>{if(!tab||typeof tab.id!=='string'||seenTabs.has(tab.id)||typeof tab.resourceKey!=='string'||!['document','source','diff','taskLog','help','start'].includes(tab.kind))throw new Error('面板标签无效。');seenTabs.add(tab.id);return{...tab,pinned:raw.tabPolicyVersion===2&&Boolean(tab.pinned),preview:raw.tabPolicyVersion===2?Boolean(tab.preview):!Boolean(tab.pinned),dirty:false,stateVersion:1,state:tab.state&&typeof tab.state==='object'?tab.state:{}} as PanelTab});return{type:'group',id:node.id,tabs,activeTabId:typeof node.activeTabId==='string'?node.activeTabId:null}}
    if(node.type==='split'&&['horizontal','vertical'].includes(node.direction))return{type:'split',id:node.id,direction:node.direction,ratio:Math.max(.15,Math.min(.85,Number(node.ratio)||.5)),first:visit(node.first),second:visit(node.second)}
    throw new Error('工作区布局节点无效。')}
  const root=raw.root?normalize(visit(raw.root)):null
  return{version:1,tabPolicyVersion:2,dockOpen:Boolean(raw.dockOpen),dockWidth:Math.max(320,Math.min(1000,Number(raw.dockWidth)||420)),root,activeGroupId:typeof raw.activeGroupId==='string'&&findGroup(root,raw.activeGroupId)?raw.activeGroupId:groups(root)[0]?.id??null}
}
