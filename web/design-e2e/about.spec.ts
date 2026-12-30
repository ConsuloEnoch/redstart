import { readFileSync } from 'node:fs'
import { expect, test } from '@playwright/test'
import { start } from './library-fixture'

test('关于水渠 · 关闭回焦、原生帮助避让与普通通知不撑高页面', async ({ page }, info) => {
  await start(page, 'none', false, undefined, false, false, true)
  const version = readFileSync(new URL('../../src/version.py', import.meta.url), 'utf8')
    .match(/^__version__\s*=\s*["']([^"']+)["']/m)![1]
  const menu = page.getByRole('menubar', { name: '应用菜单' })
  const help = menu.getByRole('menuitem', { name: '帮助', exact: true })
  const command = (name: string) => page.getByRole('menuitem', { name, exact: true })
  const dialog = page.getByRole('dialog', { name: '关于水渠', exact: true })
  const close = dialog.getByRole('button', { name: '关闭', exact: true })
  const toasts = page.locator('[data-sonner-toast]')
  const checkWindow = async () => {
    const overflow = await page.evaluate(() => Math.max(
      document.documentElement.scrollHeight - innerHeight,
      document.documentElement.scrollWidth - innerWidth,
      Math.abs(document.querySelector('.desktop-menubar')!.getBoundingClientRect().top),
    ))
    expect(overflow).toBeLessThanOrEqual(1)
  }
  const capture = async (name: string) => {
    await info.attach(name, { contentType: 'image/png', body: await page.screenshot({
      path: info.outputPath(name + '.png'), animations: 'disabled',
    }) })
  }
  await expect(help).toBeVisible()
  await page.evaluate(() => {
    window.shiliao!.nativeViews.reportBounds = async rects => {
      window.__libraryQa.calls.push({ action: 'native-help', args: [rects.some(r => r.visible)] })
      return { accepted: rects.length }
    }
  })
  const nativeVisible = () => page.evaluate(() =>
    window.__libraryQa.calls.filter(c => c.action === 'native-help').at(-1)?.args[0])
  await help.click()
  await command('使用帮助').click()
  await expect.poll(nativeVisible).toBe(true)
  await checkWindow()
  await help.click()
  await command('关于水渠').click()
  await expect(dialog).toBeInViewport({ ratio: 1 })
  await expect(dialog.getByRole('heading')).toHaveText('关于水渠')
  await expect(dialog).toHaveAccessibleDescription('水渠（Redstart） 版本 ' + version)
  await expect(close).toBeFocused()
  await expect(toasts).toHaveCount(0)
  expect(await dialog.locator('img').evaluate(async (el: HTMLImageElement) => {
    await el.decode()
    return el.naturalWidth > 0 && el.src === document.querySelector<HTMLLinkElement>('link[rel="icon"]')?.href
  })).toBe(true)
  await capture('关于水渠')
  await expect.poll(nativeVisible).toBe(false)
  await checkWindow()
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await expect(help).toBeFocused()
  await expect.poll(nativeVisible).toBe(true)
  await page.keyboard.press('ArrowDown')
  await command('关于水渠').click()
  await close.click()
  await expect(dialog).toHaveCount(0)
  await expect(help).toBeFocused()
  await expect.poll(nativeVisible).toBe(true)
  await page.getByRole('button', { name: '关闭帮助' }).click()

  // GUI-DESIGN-017 also affected unrelated Sonner feedback in the production entry.
  await page.evaluate(() => {
    window.shiliao!.windowMenu!.run = async () => { throw new Error('合成窗口命令失败') }
  })
  await menu.getByRole('menuitem', { name: '查看' }).click()
  await command('放大').click()
  await expect(toasts).toContainText('暂时无法执行此操作')
  await expect(toasts).toBeInViewport({ ratio: 1 })
  const list = page.locator('[data-sonner-toaster]')
  await expect(list).toHaveCSS('position', 'fixed')
  await expect(list).toHaveCSS('list-style-type', 'none')
  await expect(toasts).toHaveCSS('list-style-type', 'none')
  await checkWindow()
  await capture('普通通知')
  await toasts.getByRole('button', { name: '关闭提示' }).click()
  await expect(toasts).toHaveCount(0)
  await checkWindow()
})
