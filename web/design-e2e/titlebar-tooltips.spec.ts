import { expect, test, type Locator } from '@playwright/test'
import { start } from './library-fixture'

test('顶栏提示 · 全目悬停和键盘提示向下展开，工作区提示避开窗口按钮', async ({ page }, info) => {
  await start(page, 'ready', false, undefined, false, false, true)
  const bar = page.locator('.desktop-menubar')
  const header = page.locator('.catalogue-header')
  const button = (label: string) => header.getByRole('button', { name: label, exact: true })
  const tip = page.locator('[data-slot="tooltip-content"]:not([data-state="closed"])')
  const names = ['刷新全目', '列与宽度设置', '显示工作区']
  await expect(bar).toBeVisible()
  await expect(button('显示工作区')).toBeEnabled()

  async function check(trigger: Locator, name: string) {
    await expect(tip).toBeVisible()
    await expect(tip.getByRole('tooltip')).toHaveText(name)
    await expect(tip).toHaveAttribute('data-side', 'bottom')
    // Measure the painted box. The nested aria-describedby target is visually hidden.
    const anchor = (await trigger.boundingBox())!
    const title = (await bar.boundingBox())!
    const rect = (await tip.boundingBox())!
    expect(rect.y).toBeGreaterThanOrEqual(Math.max(title.y + title.height, anchor.y + anchor.height) - 1)
    expect(rect.x).toBeGreaterThanOrEqual(-1)
    expect(rect.x + rect.width).toBeLessThanOrEqual(page.viewportSize()!.width + 1)
    expect(rect.y + rect.height).toBeLessThanOrEqual(page.viewportSize()!.height + 1)
  }

  async function capture(name: string) {
    await info.attach(name, { contentType: 'image/png', body: await page.screenshot({
      path: info.outputPath(name + '.png'), animations: 'disabled',
    }) })
  }

  for (const name of names) {
    await button(name).hover()
    await check(button(name), name)
    if (name === '列与宽度设置') await capture('列设置悬停')
    await page.keyboard.press('Escape')
    await expect(tip).toHaveCount(0)
  }
  await page.mouse.move(0, 0)
  await button(names[0]).press('Shift+Tab')
  for (const name of names) {
    await page.keyboard.press('Tab')
    await expect(button(name)).toBeFocused()
    await check(button(name), name)
    if (name === '列与宽度设置') await capture('列设置键盘焦点')
  }

  await button('显示工作区').click()
  const dock = page.getByLabel('右侧工作区', { exact: true })
  const close = dock.getByRole('button', { name: '收起工作区', exact: true })
  await expect(close).toBeVisible()
  // Simulate a 36-DIP title bar at 50% zoom. An ordinary top tooltip would fit
  // the viewport, but sit over the native controls instead of inside the shell.
  await page.locator('#app').evaluate(el => el.style.setProperty('--desktop-title-height', '72px'))
  await expect(bar).toHaveCSS('height', '72px')
  await close.hover()
  await check(close, '收起工作区')
  await capture('工作区提示避让顶栏')
})
