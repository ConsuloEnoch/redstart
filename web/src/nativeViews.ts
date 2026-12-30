import type { NativeViewRect } from '../electron/contracts'

const entries=new Map<string,{element:HTMLElement;visible:()=>boolean}>();let scheduled=0;const suppressions=new Set<string>()
async function report() {
  scheduled = 0
  if (!window.shiliao?.nativeViews?.reportBounds) return
  const rects: NativeViewRect[] = []
  for (const [id, item] of entries) {
    const box = item.element.getBoundingClientRect()
    const dock = item.element.closest('.panel-dock')?.getBoundingClientRect()
    const viewport = item.element.closest('.reader-dockview-viewport')
    const scroll = viewport?.getBoundingClientRect()
    const x = Math.max(0, box.left, dock?.left ?? 0, scroll?.left ?? 0)
    const y = Math.max(0, box.top, dock?.top ?? 0, scroll?.top ?? 0)
    const right = viewport && scroll ? scroll.left + viewport.clientWidth : innerWidth
    const bottom = viewport && scroll ? scroll.top + viewport.clientHeight : innerHeight
    const width = Math.max(0, Math.min(innerWidth, box.right, dock?.right ?? innerWidth, right) - x)
    const height = Math.max(0, Math.min(innerHeight, box.bottom, dock?.bottom ?? innerHeight, bottom) - y)
    rects.push({ id, kind: 'help', visible: !suppressions.size && item.visible() && width > 0 && height > 0, x, y, width, height })
  }
  await window.shiliao.nativeViews.reportBounds(rects)
}
function schedule(){window.clearTimeout(scheduled);scheduled=window.setTimeout(()=>void report(),16)}
export function registerNativeView(id:string,element:HTMLElement,visible:()=>boolean){entries.set(id,{element,visible});const observer=new ResizeObserver(schedule);observer.observe(element);if(entries.size===1){window.addEventListener('resize',schedule);window.addEventListener('scroll',schedule,true)}schedule();return()=>{observer.disconnect();entries.delete(id);if(!entries.size){window.removeEventListener('resize',schedule);window.removeEventListener('scroll',schedule,true)}schedule()}}
export function suppressNativeViews(value:boolean,reason='drag'){if(value)suppressions.add(reason);else suppressions.delete(reason);schedule()}
