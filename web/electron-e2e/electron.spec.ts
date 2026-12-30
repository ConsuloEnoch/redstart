import{chromium,expect,test,type Browser,type Page}from'@playwright/test'
import path from'node:path'
import{spawn,type ChildProcess}from'node:child_process'
import{mkdir,readFile,writeFile}from'node:fs/promises'
import { desktopExecutable, desktopAppArgs } from './desktop-import-helpers'
import { fourPanelWorkspace } from '../e2e/panel-fixtures'
import{fileURLToPath}from'node:url'

const web=fileURLToPath(new URL('../',import.meta.url));const root=path.resolve(web,'..');const userData=path.join(root,'.tmp','electron-e2e-'+Date.now()+'-'+process.pid);const port=9339;const electronExe=desktopExecutable();const testEnv=()=>({...process.env,SK_ELECTRON_USER_DATA:userData,SK_RUNTIME_DIR:path.join(userData,'python'),SK_ELECTRON_DEMO:'1',SK_ELECTRON_TEST:'1',SK_ELECTRON_TEST_PORT:String(port)})
let browser:Browser|undefined;let processHandle:ChildProcess|undefined

async function launch():Promise<Page>{
  processHandle=spawn(electronExe,desktopAppArgs(),{cwd:web,windowsHide:true,env:testEnv()})
  let last:unknown
  for(let index=0;index<100;index++){try{browser=await chromium.connectOverCDP(`http://127.0.0.1:${port}`);break}catch(error){last=error;await new Promise((resolve)=>setTimeout(resolve,100))}}
  if(!browser)throw last
  const context=browser.contexts()[0]
  for(let index=0;index<100;index++){const page=context.pages().find((item)=>item.url().startsWith('app://renderer/index.html'));if(page){await page.waitForLoadState('domcontentloaded');return page}await new Promise((resolve)=>setTimeout(resolve,100))}
  throw new Error('Electron renderer did not open')
}

async function stop(page?:Page){if(page&&!page.isClosed())await page.evaluate(()=>window.shiliao?.host.quitForTest?.()).catch(()=>{});await browser?.close().catch(()=>{});browser=undefined;await new Promise((resolve)=>setTimeout(resolve,400));if(processHandle&&!processHandle.killed)processHandle.kill();processHandle=undefined}

test.beforeAll(async()=>{await mkdir(userData,{recursive:true})})
test.afterEach(async()=>stop())

test('desktop icon loads for the system tray and the Chinese menu shares the title row', async () => {
  const page = await launch()
  await expect(page).toHaveTitle('水渠')
  const sidebar = page.getByLabel('主导航', { exact: true })
  await expect(sidebar.locator('header, img, .redstart-title')).toHaveCount(0)
  const bar = page.getByRole('menubar', { name: '应用菜单' })
  await expect(bar.getByRole('menuitem')).toHaveText(['文件', '编辑', '查看', '工具', '帮助'])
  const header = page.locator('.desktop-menubar')
  await expect(header).not.toContainText('水渠')
  const appIcon = header.locator('img.desktop-app-icon')
  await expect(appIcon).toBeVisible()
  expect(await appIcon.evaluate(async (el: HTMLImageElement) => {
    await el.decode()
    return el.src === document.querySelector<HTMLLinkElement>('link[rel="icon"]')?.href
  })).toBe(true)
  expect(await bar.evaluate(node => {
    const area = (navigator as Navigator & {windowControlsOverlay?: {getTitlebarAreaRect(): DOMRect}}).windowControlsOverlay?.getTitlebarAreaRect()
    const box = node.getBoundingClientRect()
    return Boolean(area && area.width > 0 && area.height > 0 && box.right <= area.right && box.y < area.height)
  })).toBe(true)
  const field = page.locator('main input:not([type="checkbox"]):visible').first()
  await field.fill('税关统计')
  await field.evaluate((el: HTMLInputElement) => el.setSelectionRange(1, 3))
  await bar.getByRole('menuitem', { name: '编辑' }).click()
  await page.getByRole('menuitem', { name: '全选' }).click()
  await expect.poll(() => field.evaluate((el: HTMLInputElement) => [el.selectionStart, el.selectionEnd])).toEqual([0, 4])
  const before = await page.evaluate(() => window.innerWidth)
  await bar.getByRole('menuitem', { name: '查看' }).click()
  await page.getByRole('menuitem', { name: '放大', exact: true }).click()
  await expect.poll(() => page.evaluate(() => window.innerWidth)).toBeLessThan(before)
  // CDP keyboard input bypasses Electron's before-input-event. Exercise the deployed
  // menu here and the real host shortcuts separately using WebContents.sendInputEvent.
  await bar.getByRole('menuitem', { name: '查看' }).click()
  await page.getByRole('menuitem', { name: '实际大小', exact: true }).click()
  await expect.poll(() => page.evaluate(() => window.innerWidth)).toEqual(before)
  const icon = await page.locator('link[rel=icon]').evaluate(async (link: HTMLLinkElement) => {
    const image = new Image()
    image.src = link.href
    await image.decode()
    const response = await fetch(link.href)
    return Array.from(new Uint8Array(await response.arrayBuffer()))
  })
  const expected = await readFile(path.join(web, 'public', 'shiliao.ico'))
  expect(Buffer.from(icon).equals(expected)).toBe(true)
  if (!process.env.SK_ELECTRON_TEST_APP) {
    const nativeIcon = await readFile(path.join(path.dirname(electronExe), 'resources', 'shiliao.ico'))
    expect(nativeIcon.equals(expected)).toBe(true)
  }
  expect(await page.evaluate(async () => (await window.shiliao!.host.bootstrap()).trayReady)).toBe(true)
  await stop(page)
})

test('desktop overlays keep caption controls clear and About does not scroll the window', async () => {
  const page = await launch()
  const header = page.locator('.desktop-menubar')
  const bar = header.getByRole('menubar')
  const buttons = header.getByRole('group', { name: '窗口控制' })
  const choose = async (menu: string, item: string) => {
    await bar.getByRole('menuitem', { name: menu, exact: true }).click()
    await page.getByRole('menuitem', { name: item, exact: true }).click()
  }
  const geometry = () => page.evaluate(() => ({
    height: document.documentElement.scrollHeight,
    viewport: innerHeight, scroll: window.scrollY,
    top: document.querySelector('.desktop-menubar')!.getBoundingClientRect().top,
  }))
  const checkColumns = async () => {
    const trigger = page.getByRole('button', { name: '列与宽度设置' })
    await trigger.hover()
    const tip = page.locator('[data-slot="tooltip-content"]').filter({ hasText: '列与宽度设置' })
    await expect(tip).toHaveAttribute('data-side', 'bottom')
    await expect(tip).toBeInViewport({ratio: 1})
    const triggerBox = (await trigger.boundingBox())!
    expect((await tip.boundingBox())!.y).toBeGreaterThanOrEqual(triggerBox.y + triggerBox.height)
    await page.mouse.move(200, 240)
    await expect(tip).toHaveCount(0)
  }
  await expect(page.getByRole('heading', { name: '全目' })).toBeVisible()
  await expect(buttons).toHaveCount(0)
  await checkColumns()
  const before = await geometry()
  expect(before.height).toEqual(before.viewport)
  await choose('帮助', '关于水渠')
  const about = page.getByRole('dialog', { name: '关于水渠' })
  await expect(about).toBeVisible()
  await expect(about).toContainText(await page.evaluate(async () => (await window.shiliao!.host.bootstrap()).version))
  await expect(page.locator('[data-sonner-toast]')).toHaveCount(0)
  expect(await geometry()).toEqual(before)
  await page.keyboard.press('Escape')
  await expect(about).toHaveCount(0)
  await expect(bar.getByRole('menuitem', { name: '帮助' })).toBeFocused()
  expect(await geometry()).toEqual(before)
  await choose('查看', '切换全屏')
  await expect.poll(() => page.evaluate(() => window.shiliao!.windowMenu!.isFullScreen())).toBe(true)
  await expect(buttons.getByRole('button')).toHaveCount(3)
  await expect(buttons.getByRole('button', { name: '最小化' })).toBeVisible()
  await expect(buttons.getByRole('button', { name: '关闭窗口' })).toBeVisible()
  await checkColumns()
  await buttons.getByRole('button', { name: '退出全屏' }).click()
  await expect.poll(() => page.evaluate(() => window.shiliao!.windowMenu!.isFullScreen())).toBe(false)
  await expect(buttons).toHaveCount(0)
  await stop(page)
})

test('secure Electron shell, preload and sidecar handshake',async()=>{const page=await launch();await expect(page.getByRole('heading',{name:'全目'})).toBeVisible();await expect(page.getByText('Electron 已连接')).toBeVisible();const surface=await page.evaluate(()=>({keys:Object.keys(window.shiliao||{}).sort(),node:typeof(process)}));expect(surface).toEqual({keys:['catalogue','cataloguing','host','imports','libraries','maintenance','modelServices','models','nativeViews','reader','tasks','vector','windowMenu','workspace','zotero'],node:'undefined'});const diagnostics:any=await page.evaluate(()=>window.shiliao!.host.diagnostics());expect(diagnostics.real_library_access).toBe(false);expect(diagnostics.security.nodeIntegration).toBe(false);expect(diagnostics.security.contextIsolation).toBe(true);expect(diagnostics.security.sandbox).toBe(true);await stop(page)})

test('second instance exits and leaves the primary workspace active',async()=>{const page=await launch();const second=spawn(electronExe,desktopAppArgs(),{cwd:web,windowsHide:true,env:testEnv()});const code=await new Promise<number|null>((resolve,reject)=>{second.once('error',reject);second.once('exit',resolve);setTimeout(()=>reject(new Error('second instance did not exit')),5_000)});expect(code).toBe(0);await expect(page.getByRole('heading',{name:'全目'})).toBeVisible();await stop(page)})

test('opens nested Vue panels, native help view and restores workspace layout',async()=>{let page=await launch();await page.locator('tbody tr').first().dblclick();await expect(page.getByLabel('右侧工作区')).toBeVisible();await expect(page.locator('.document-panel')).toBeVisible();await page.locator('.host-summary').click();await expect(page.getByText('内部帮助',{exact:true})).toBeVisible();await expect.poll(()=>page.evaluate(()=>window.shiliao!.host.diagnostics().then((value:any)=>value.nativeViewCount))).toBeGreaterThan(0);await expect.poll(()=>page.evaluate(()=>window.shiliao!.host.diagnostics().then((value:any)=>value.nativeViewUrls))).toContain('app://renderer/help.html');await page.waitForTimeout(700);await stop(page);page=await launch();await expect(page.getByLabel('右侧工作区')).toBeVisible();await expect(page.getByText('内部帮助',{exact:true})).toBeVisible();await stop(page)})

test('task survives close-to-tray and sidecar restarts once after crash',async()=>{const page=await launch();await page.locator('.side-nav button').nth(1).click();await page.getByRole('button',{name:/启动合成任务/}).click();await expect(page.getByText('运行中',{exact:true})).toBeVisible();const before:any=await page.evaluate(()=>window.shiliao!.tasks.snapshot());await page.evaluate(()=>window.shiliao!.host.closeForTest?.());await expect.poll(()=>page.evaluate(()=>window.shiliao!.host.diagnostics().then((value:any)=>value.windowVisible))).toBe(false);await expect.poll(()=>page.evaluate(()=>window.shiliao!.tasks.snapshot().then((value)=>value.completed))).toBeGreaterThan(before.completed);await page.evaluate(()=>window.shiliao!.tasks.cancel());const diagnostics:any=await page.evaluate(()=>window.shiliao!.host.diagnostics());globalThis.process.kill(Number(diagnostics.pid));await expect.poll(()=>page.evaluate(()=>window.shiliao!.host.bootstrap().then((value)=>value.connected)),{timeout:10_000}).toBe(true);await stop(page)})

test('inline conditions, publication filter and compact reading controls work in Electron', async () => {
  let page = await launch()
  await page.getByRole('button', { name: '收起导航' }).click()
  await page.getByRole('combobox', { name: '主检索字段', exact: true }).click()
  await page.getByRole('option', { name: '题名', exact: true }).click()
  await page.getByLabel('全文检索式').fill('铁路')
  await page.getByRole('button', { name: '添加条件' }).click()
  await page.getByLabel('第 2 行全文关键词').fill('人物活动')
  await page.getByRole('button', { name: '检索', exact: true }).click()
  await expect(page.locator('.pagination')).toContainText('31 部')
  await page.locator('.year-bar[data-year="1930"]').click()
  await expect(page.locator('.applied-filters')).toContainText('出版年 1930–1930')
  await expect(page.locator('.pagination')).toContainText('2 部')
  await page.locator('tbody tr .title-cell strong').first().dblclick()
  await expect(page.locator('.document-panel .document-pagebar')).toBeVisible()
  await expect(page.locator('.panel-dock > header')).toHaveCount(0)
  await expect(page.getByLabel('文献扫描页')).toHaveValue('2') // The first 人物活动 hit.
  await page.getByRole('button', { name: '文献下一页' }).click()
  await expect(page.getByLabel('文献扫描页')).toHaveValue('3')
  // Quit immediately after a visible page change: no timeout or save polling.
  await stop(page)
  page = await launch()
  await expect(page.locator('.sidebar')).toHaveClass(/collapsed/)
  await expect(page.getByLabel('文献扫描页')).toHaveValue('3')
  await stop(page)
})

test('browser-style new tabs choose books and preserve both titles and blank tabs on restart', async () => {
  let page=await launch()
  await page.locator('tbody tr .title-cell strong').first().dblclick()
  const dock=page.getByLabel('右侧工作区')
  await dock.getByRole('button',{name:'新建标签页',exact:true}).click()
  await dock.getByLabel('查找要打开的文献').fill('演示 004')
  await dock.getByRole('button',{name:'打开 报刊剪辑（演示 004）',exact:true}).click()
  await expect(dock.getByRole('tab',{name:'报刊剪辑（演示 004）'})).toHaveAttribute('aria-selected','true')
  await dock.getByRole('button',{name:'新建标签页',exact:true}).click()
  await expect(dock.getByRole('tab',{name:'新建标签页'})).toHaveAttribute('aria-selected','true')
  await stop(page);page=await launch()
  await expect(page.getByRole('tab',{name:'新建标签页'})).toHaveAttribute('aria-selected','true')
  await page.getByRole('button',{name:'关闭 新建标签页',exact:true}).click()
  await expect(page.getByRole('tab',{name:'报刊剪辑（演示 004）'})).toBeVisible()
  await stop(page)
})

test('four nested panes fill their bounds and keep new tabs inside their own pane',async()=>{
  await writeFile(path.join(userData,'workspace-layout.v1.json'),JSON.stringify({layout:fourPanelWorkspace(),preferences:{version:1,sidebarCollapsed:true,timelineOpen:false}}))
  const page=await launch();await expect(page.locator('.panel-group')).toHaveCount(4)
  const check=async()=>page.locator('.panel-group').evaluateAll((elements)=>elements.map((element)=>{
    const group=element.getBoundingClientRect();const content=element.querySelector('.panel-group-content')!.getBoundingClientRect()
    const scroll=element.querySelector('.document-text,.newtab-book-list')!.getBoundingClientRect()
    return {id:(element as HTMLElement).dataset.groupId,x:group.x,y:group.y,right:group.right,bottom:group.bottom,gap:group.bottom-content.bottom,scrollGap:content.bottom-scroll.bottom}
  }))
  let bounds=await check()
  for(const box of bounds){expect(Math.abs(box.gap)).toBeLessThanOrEqual(2);expect(Math.abs(box.scrollGap)).toBeLessThanOrEqual(18)}
  for(let a=0;a<bounds.length;a++)for(let b=a+1;b<bounds.length;b++){const x=Math.min(bounds[a].right,bounds[b].right)-Math.max(bounds[a].x,bounds[b].x);const y=Math.min(bounds[a].bottom,bounds[b].bottom)-Math.max(bounds[a].y,bounds[b].y);expect(x>1&&y>1).toBe(false)}
  const top=page.locator('[data-group-id="top-left"]');const bottom=page.locator('[data-group-id="bottom-left"]')
  const before=await bottom.boundingBox();await top.getByRole('button',{name:'新建标签页',exact:true}).click()
  await expect(top.locator('.newtab-panel')).toBeVisible()
  bounds=await check();expect(Math.abs(bounds.find((box)=>box.id==='top-left')!.scrollGap)).toBeLessThanOrEqual(18)
  expect((await bottom.boundingBox())!.y).toBeCloseTo(before!.y,0)
  const right=page.locator('[data-group-id="bottom-right"]');await right.locator('.document-pagebar').click()
  await page.locator('tr[data-row-id="6"] .title-cell strong').dblclick()
  await expect(right.getByRole('tab',{name:'地方教育调查（演示 006）'})).toHaveAttribute('aria-selected','true')
  await expect(top.getByRole('tab',{name:'新建标签页',exact:true})).toBeVisible()
  await page.locator('tr[data-row-id="1"] .title-cell strong').dragTo(right.getByRole('tab',{name:'地方教育调查（演示 006）'}))
  await expect(right.locator('.document-panel header strong')).toHaveText('铁路资料汇编（演示 001）')
  await expect(top.getByRole('tab',{name:'铁路资料汇编（演示 001）'})).toHaveCount(1)
  await page.locator('tr[data-row-id="7"] .title-cell strong').dragTo(bottom.getByRole('tabpanel'))
  await expect(bottom.locator('.document-panel header strong')).toHaveText('银行经济记录（演示 007）')
  await expect(page.locator('.drop-zones,.document-drop-overlay,.workspace-drag-image')).toHaveCount(0)
  await stop(page)
})

test('tab drop zones appear only over content and clear on leaving or Escape',async()=>{
  await writeFile(path.join(userData,'workspace-layout.v1.json'),JSON.stringify({layout:fourPanelWorkspace(),preferences:{version:1,sidebarCollapsed:true,timelineOpen:false}}))
  const page=await launch();const source=page.locator('[data-group-id="bottom-left"] .panel-tab').last()
  // Native mouse dragging must stay in the visible desktop; dragTo above also
  // verifies right-side document targets without the OS drag-loop limitation.
  const target=page.locator('[data-group-id="top-left"]');const from=await source.boundingBox();const bar=await target.locator('.browser-tabbar').boundingBox();const content=await target.getByRole('tabpanel').boundingBox()
  if(!from||!bar||!content)throw new Error('drag bounds missing')
  await page.mouse.move(from.x+from.width/2,from.y+from.height/2);await page.mouse.down();await page.mouse.move(from.x+from.width/2+12,from.y+from.height/2,{steps:4})
  await page.mouse.move(bar.x+bar.width/2,bar.y+15,{steps:8});await page.mouse.move(bar.x+bar.width/2,bar.y+15);await expect(page.locator('.drop-zones')).toHaveCount(0)
  const dragIntoContent = async (steps: number) => {
    const x = content.x + content.width / 2, y = content.y + content.height / 2
    await page.mouse.move(x, y, {steps})
    // The first movement over a new nested element may send only dragenter.
    // A second movement within that same element dispatches dragover.
    await page.mouse.move(x + 1, y)
    await expect(target.locator('.drop-zones')).toBeVisible()
  }
  await dragIntoContent(8)
  await expect(page.locator('.drop-zones')).toHaveCount(1)
  await page.mouse.move(100,80,{steps:10});await expect(page.locator('.drop-zones')).toHaveCount(0)
  await dragIntoContent(10)
  await page.keyboard.press('Escape');await page.mouse.up();await expect(page.locator('.drop-zones,.workspace-drag-image')).toHaveCount(0)
  await target.getByRole('button',{name:'新建标签页',exact:true}).click();await expect(target.locator('.newtab-panel')).toBeVisible()
  const own=page.locator('[data-group-id="bottom-left"]');await own.getByRole('tab').dragTo(own.getByRole('tabpanel'))
  await expect(page.locator('.panel-group')).toHaveCount(4);await expect(own.getByRole('tab')).toHaveCount(1)
  await stop(page)
})

test('duplicates stay independent and a group context menu protects fixed tabs across restart',async()=>{
  await writeFile(path.join(userData,'workspace-layout.v1.json'),JSON.stringify({layout:fourPanelWorkspace(),preferences:{version:1,sidebarCollapsed:true,timelineOpen:false}}))
  let page=await launch();let left=page.locator('[data-group-id="top-left"]')
  await left.getByRole('button',{name:'文献下一页'}).click()
  await left.getByRole('tab').click({button:'right'});await page.getByRole('menuitemcheckbox',{name:'固定标签页'}).click()
  await expect(left.locator('.tab-pinned-icon')).toHaveCount(1)
  await left.getByRole('button',{name:'新建标签页',exact:true}).click();await left.getByLabel('查找要打开的文献').fill('演示 001')
  await left.getByRole('button',{name:'打开 铁路资料汇编（演示 001）',exact:true}).click()
  await expect(left.getByRole('tab',{name:'铁路资料汇编（演示 001）',exact:true})).toHaveCount(2)
  await expect(left.getByLabel('文献扫描页')).toHaveValue('1')
  await left.getByRole('tab',{name:'铁路资料汇编（演示 001）',exact:true}).last().click({button:'right'})
  await page.getByRole('menuitem',{name:'关闭所有标签页',exact:true}).click()
  await expect(left.getByRole('tab')).toHaveCount(1);await expect(left.getByLabel('文献扫描页')).toHaveValue('2')
  await expect(page.locator('.panel-group')).toHaveCount(4);await expect(page.locator('[data-group-id="bottom-right"]').getByRole('tab')).toHaveCount(1)
  await stop(page);page=await launch();left=page.locator('[data-group-id="top-left"]')
  await expect(left.locator('.tab-pinned-icon')).toHaveCount(1);await expect(left.getByLabel('文献扫描页')).toHaveValue('2')
  await stop(page)
})

test('selected books drag together and each hit navigator restores its own search context',async()=>{
  await writeFile(path.join(userData,'workspace-layout.v1.json'),JSON.stringify({layout:fourPanelWorkspace(),preferences:{version:1,sidebarCollapsed:true,timelineOpen:false}}))
  let page=await launch();let right=page.locator('[data-group-id="bottom-right"]')
  for(const id of [1,3])await page.locator(`tr[data-row-id="${id}"] [role="checkbox"]`).click()
  await page.locator('tr[data-row-id="1"] .title-cell strong').dragTo(right.getByRole('tab'))
  await expect(right.getByRole('tab')).toHaveCount(3);await expect(page.getByLabel('批量操作')).toContainText('已选 2 部')
  await expect(page.locator('[data-group-id="top-left"]').getByRole('tab',{name:'铁路资料汇编（演示 001）'})).toHaveCount(1)
  await page.getByLabel('全文检索式').fill('铁路 AND 地方经济');await page.getByRole('button',{name:'检索',exact:true}).click()
  await page.locator('tbody tr').first().locator('.hit-pages button').nth(1).click()
  const floating=right.getByRole('dialog',{name:'命中页导航'});await expect(floating.getByLabel('全部命中页').locator('button')).toHaveCount(21)
  await floating.getByRole('button',{name:'下一处命中'}).click();await expect(right.getByLabel('文献扫描页')).toHaveValue('5')
  await floating.getByRole('button',{name:'隐藏命中导航'}).click();await right.getByRole('button',{name:'显示命中导航'}).click()
  await page.getByLabel('全文检索式').fill('教育');await page.getByRole('button',{name:'检索',exact:true}).click()
  await expect(floating.getByLabel('全部命中页').locator('button')).toHaveCount(21)
  await stop(page);page=await launch();right=page.locator('[data-group-id="bottom-right"]')
  await expect(right.getByRole('dialog',{name:'命中页导航'}).getByLabel('全部命中页').locator('button')).toHaveCount(21)
  await expect(right.getByLabel('文献扫描页')).toHaveValue('5');await expect(page.locator('[data-group-id="top-left"]').getByLabel('文献扫描页')).toHaveValue('1')
  await stop(page)
})
