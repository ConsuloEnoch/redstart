import { desktopAppArgs, desktopExecutable } from './desktop-executable.mjs'
import { chromium } from 'playwright'
import { spawn } from 'node:child_process'
import { mkdir, mkdtemp } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
process.env.NO_PROXY='127.0.0.1,localhost';process.env.no_proxy='127.0.0.1,localhost'
const web=fileURLToPath(new URL('../',import.meta.url)),root=path.resolve(web,'..'),assets=path.join(root,'docs','gui','assets')
await mkdir(path.join(root,'.tmp'),{recursive:true});await mkdir(assets,{recursive:true})
const userData=await mkdtemp(path.join(root,'.tmp','electron-reading-')),port=9344
const proc=spawn(desktopExecutable(), desktopAppArgs(),{cwd:web,windowsHide:true,env:{...process.env,SK_ELECTRON_USER_DATA:userData,SK_RUNTIME_DIR:path.join(userData,'python'),SK_ELECTRON_TEST:'1',SK_ELECTRON_TEST_PORT:String(port)}})
let browser
try{
  for(let i=0;i<100;i++){try{browser=await chromium.connectOverCDP(`http://127.0.0.1:${port}`);break}catch{await new Promise(r=>setTimeout(r,100))}}
  if(!browser)throw new Error('Electron CDP unavailable')
  const context=browser.contexts()[0];let page
  for(let i=0;i<100;i++){page=context.pages().find(item=>item.url().startsWith('app://renderer/index.html'));if(page)break;await new Promise(r=>setTimeout(r,100))}
  if(!page)throw new Error('renderer unavailable')
  await page.setViewportSize({width:1440,height:900});await page.getByText('Electron 已连接',{exact:true}).waitFor()
  await page.getByRole('button',{name:'收起导航'}).click();await page.locator('tbody tr').first().dblclick()
  const divider=await page.locator('.app-panel-splitter').boundingBox()
  if(divider){await page.mouse.move(divider.x+2,divider.y+200);await page.mouse.down();await page.mouse.move(divider.x-218,divider.y+200,{steps:8});await page.mouse.up()}
  const dock=page.getByLabel('右侧工作区')
  await dock.getByRole('button',{name:'新建标签页',exact:true}).click();await dock.getByLabel('查找要打开的文献').fill('演示 001')
  await dock.getByRole('button',{name:'打开 铁路资料汇编（演示 001）',exact:true}).click()
  const copies=dock.getByRole('tab',{name:'铁路资料汇编（演示 001）',exact:true})
  await copies.first().click({button:'right'});await page.getByRole('menuitemcheckbox',{name:'固定标签页'}).click()
  await copies.first().click({button:'right'});await page.getByRole('menu',{name:'标签页菜单'}).waitFor()
  await page.screenshot({path:path.join(assets,'electron-stage1-r4-menu.png')})
  await page.mouse.click(95,30)
  for(const id of [2,3])await page.locator(`tr[data-row-id="${id}"] input[type="checkbox"]`).click()
  await page.locator('tr[data-row-id="2"] .title-cell strong').dragTo(dock.getByRole('tabpanel'))
  await page.evaluate(()=>window.getSelection()?.removeAllRanges())
  await page.screenshot({path:path.join(assets,'electron-stage1-r4-batch.png')})
  await page.getByLabel('全文检索式').fill('铁路 AND 地方经济');await page.getByRole('button',{name:'检索',exact:true}).click()
  await page.locator('tbody tr').first().locator('.hit-pages button').nth(1).click()
  await page.getByRole('dialog',{name:'命中页导航'}).waitFor();await page.locator('.status-message').waitFor({state:'hidden'})
  await page.screenshot({path:path.join(assets,'electron-stage1-r4-hit-navigator.png')})
  console.log('Captured duplicate/fixed tabs, context menu, batch drag results and hit navigator in Electron.')
  await page.evaluate(()=>window.shiliao?.host.quitForTest?.())
}finally{await browser?.close().catch(()=>{});setTimeout(()=>proc.kill(),500)}
