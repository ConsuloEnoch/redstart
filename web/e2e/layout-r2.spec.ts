import{expect,test,type Page}from'@playwright/test'
import { contrast, themeColor } from './contrast'
const longTitle='合成验收长题名：'+ '中国经济与社会研究资料—完整题名保留但不得覆盖责任者出版社出版地'.repeat(12)
async function prepare(page:Page,mode:'none'|'ready'){
  await page.addInitScript(({mode,longTitle})=>{
    const idle={task_id:null,state:'idle',sequence:0,completed:0,total:0,message:'无任务'}
    const row={id:1,title:longTitle,author:'合成责任者',publisher:'合成出版社',place:'南京',archive:'',identifier:'',isbn:'',type:'合成档案',year:1930,pages:1,ocrDone:1,vectorDone:0,tag:'演示标签',confirmed:false,body:'',searchPages:[]}
    const recent=[{id:'ok',name:'合成可访问库',displayPath:'D:/synthetic-library',kind:'library',available:true},{id:'missing',name:'合成失效库',displayPath:'D:/synthetic-missing',kind:'library',available:false,unavailableReason:'路径已失效'}]
    ;(window as any).shiliao={host:{bootstrap:async()=>({mode:'electron',connected:true,renderer:'layout-only',version:'test',trayReady:true,singleInstanceReady:true,protocol:1,error:''}),reportReady:async()=>({accepted:true}),onChanged:()=>()=>{}},tasks:{snapshot:async()=>idle,onChanged:()=>()=>{}},workspace:{load:async()=>({values:null,warning:''}),save:async()=>({saved:true})},nativeViews:{reportBounds:async()=>({accepted:0})},libraries:{snapshot:async()=>({mode,generation:'layout',path:mode==='ready'?'D:/synthetic-library':null,name:'布局合成验收库',counts:{documents:mode==='ready'?1:0},warnings:[],schema_version:9,target_schema:9,pending_migrations:[]}),recent:async()=>recent,forgetRecent:async()=>({removed:true})},imports:{ocrStatus:async()=>({cpu_available:false,mode:'layout-only',loaded:false,message:'不加载模型'})},catalogue:{query:async()=>({generation:'layout',rows:[row],total:1,ids:[1],totalHits:0,hits:{},publication:[{year:1930}],types:['合成档案'],tags:['演示标签']})}}
  },{mode,longTitle});await page.goto('/')
}
test('R2 menu stays anchored and welcome primary action stays readable',async({page})=>{
  await prepare(page,'none');await expect(page.locator('.library-welcome')).toBeVisible();await expect(page.locator('.welcome-action-card')).toHaveCount(2)
  await expect(page.locator('.library-welcome .page-header')).toHaveCount(0);const centred=await page.locator('.library-welcome').evaluate(el=>{const parent=el.parentElement!.getBoundingClientRect(),box=el.getBoundingClientRect(),style=getComputedStyle(el.parentElement!);return{left:box.left,right:box.right,centre:parent.left+parent.width/2,top:box.top,bottom:box.bottom,parentTop:parent.top,parentBottom:parent.bottom,layout:style.display}});expect(centred.layout).toBe('flex');expect(Math.abs((centred.left+centred.right)/2-centred.centre)).toBeLessThanOrEqual(1);if(centred.bottom-centred.top<centred.parentBottom-centred.parentTop-60)expect(Math.abs((centred.top+centred.bottom-centred.parentTop-centred.parentBottom)/2)).toBeLessThanOrEqual(3)
  const primary = page.getByRole('button', { name: '新建资料库', exact: true })
  async function checkAction(foreground: string, background: string) {
    const fg = await themeColor(primary, foreground)
    const bg = await themeColor(primary, background)
    await expect(primary).toHaveCSS('color', fg)
    await expect(primary).toHaveCSS('background-color', bg)
    await expect(primary).toHaveCSS('opacity', '1')
    expect(contrast(fg, bg)).toBeGreaterThanOrEqual(4.5)
  }
  await checkAction('--primary-foreground', '--primary')
  await primary.hover()
  await checkAction('--primary-foreground', '--primary-hover')
  await primary.evaluate((button: HTMLButtonElement) => { button.disabled = true })
  await checkAction('--muted-foreground', '--secondary')
  await primary.evaluate((button: HTMLButtonElement) => { button.disabled = false })
  const picker = page.getByLabel('选择资料库', { exact: true })
  const menu = page.getByRole('menu', { name: '资料库菜单' })
  await picker.click()
  // The menu is portaled and positioned asynchronously. Measure its open
  // geometry, not the offscreen measurement pass or zoom transition.
  await expect(menu).toBeInViewport()
  await expect.poll(async () => {
    const anchor = (await picker.boundingBox())!
    const box = (await menu.boundingBox())!
    return Math.abs(box.width - anchor.width)
  }).toBeLessThanOrEqual(2)
  const selector = (await picker.boundingBox())!
  const box = (await menu.boundingBox())!
  expect(box.y).toBeGreaterThanOrEqual(selector.y + selector.height)
  expect(box.x + box.width).toBeLessThanOrEqual(page.viewportSize()!.width)
  await page.keyboard.press('Escape')
  await expect(menu).toHaveCount(0)
  await page.getByLabel('收起导航', { exact: true }).click()
  await picker.click()
  await expect(menu).toBeInViewport()
  const collapsed = (await menu.boundingBox())!
  expect(collapsed.width).toBeLessThanOrEqual(320)
  expect(collapsed.x + collapsed.width).toBeLessThanOrEqual(page.viewportSize()!.width)
  await expect(page.getByRole('menuitem', { name: /合成失效库/ })).toBeDisabled()
})
test('R2 long catalogue titles stay inside the chosen column and keep the full tooltip',async({page})=>{
  await prepare(page,'ready');const title=page.locator('.title-cell strong').first();await expect(title).toHaveAttribute('title',longTitle);const bounds=await title.evaluate(el=>{const strong=el.getBoundingClientRect(),cell=el.closest('td')!.getBoundingClientRect(),style=getComputedStyle(el);return{right:strong.right,cellRight:cell.right,client:el.clientWidth,scroll:el.scrollWidth,overflow:style.overflow,textOverflow:style.textOverflow}});expect(bounds.right).toBeLessThanOrEqual(bounds.cellRight);expect(bounds.scroll).toBeGreaterThan(bounds.client);expect(bounds.overflow).toBe('hidden');expect(bounds.textOverflow).toBe('ellipsis');const table=page.getByTestId('catalogue-scroll');const scrolling=await table.evaluate(el=>({overflow:getComputedStyle(el).overflowX,content:el.querySelector('table')!.getBoundingClientRect().width,viewport:el.clientWidth,scroll:el.scrollWidth}));expect(scrolling.overflow).toBe('auto');if(scrolling.content>scrolling.viewport+1)expect(scrolling.scroll).toBeGreaterThan(scrolling.viewport);expect(await page.evaluate(()=>document.documentElement.scrollWidth-document.documentElement.clientWidth)).toBeLessThanOrEqual(1)
})
