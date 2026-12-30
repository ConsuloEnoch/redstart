import type { HostBootstrap,TaskSnapshot } from '../electron/contracts'
export interface HostState {mode:'desktop'|'browser-preview';connected:boolean;renderer:string;version:string;trayReady:boolean;singleInstanceReady:boolean;token:string;error:string}
export function hostState(result:HostBootstrap):HostState{return{mode:'desktop',connected:result.connected,renderer:result.renderer,version:result.version,trayReady:result.trayReady,singleInstanceReady:result.singleInstanceReady,token:'electron',error:result.error}}
export async function bootstrapHost():Promise<HostState>{return window.shiliao?hostState(await window.shiliao.host.bootstrap()):{mode:'browser-preview',connected:false,renderer:'browser',version:__APP_VERSION__,trayReady:false,singleInstanceReady:false,token:'',error:''}}
export async function reportReady(_host:HostState){await window.shiliao?.host.reportReady({title:document.title,viewport:[innerWidth,innerHeight],language:navigator.language})}
export async function callTask(_host:HostState,op:'start'|'snapshot'|'cancel'):Promise<TaskSnapshot>{if(!window.shiliao)throw new Error('浏览器仅供视觉预览，请在 Electron 中运行任务。');return op==='start'?window.shiliao.tasks.start():op==='cancel'?window.shiliao.tasks.cancel():window.shiliao.tasks.snapshot()}
export const subscribeTask=(callback:(snapshot:TaskSnapshot)=>void)=>window.shiliao?.tasks.onChanged(callback)??(()=>{})
export const subscribeHost=(callback:(state:HostState)=>void)=>window.shiliao?.host.onChanged((value)=>callback(hostState(value)))??(()=>{})
export async function loadDesktopState(_host:HostState):Promise<{preferences:import('./stores/workbench').WebPreferences|null;layout:unknown;warning:string}>{
  if(!window.shiliao)return{preferences:null,layout:null,warning:''}
  const result=await window.shiliao.workspace.load();return{preferences:result.values?.preferences as any??null,layout:result.values?.layout??null,warning:result.warning}
}
export async function saveDesktopState(_host:HostState,preferences:import('./stores/workbench').WebPreferences,layout:unknown){if(window.shiliao)await window.shiliao.workspace.save(JSON.parse(JSON.stringify({preferences,layout})))}
