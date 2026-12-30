import { expect, test } from '@playwright/test'
import { installReaderLibrary } from '../e2e/reader-fixture'

test('阅览标签 · 恢复两个固定标签，切换、取消固定与空闲任务进程', async ({ page }, info) => {
  await installReaderLibrary(page)
  await page.addInitScript(() => {
    const shared = { dirty: false, stateVersion: 1, pinned: true }
    const tabs = [
      { ...shared, id: 'start', kind: 'start', title: '新建标签页', resourceKey: 'start:1', state: {} },
      {
        ...shared, id: 'task', kind: 'taskLog', title: '任务进程',
        resourceKey: 'task:current', state: { taskId: 'current' },
      },
    ]
    localStorage.setItem('reader-qa-workspace', JSON.stringify({
      layout: {
        version: 1, tabPolicyVersion: 2, dockOpen: true, dockWidth: 420,
        root: { type: 'group', id: 'group-a', tabs, activeTabId: 'start' }, activeGroupId: 'group-a',
      },
    }))
  })
  await page.goto('/')
  const first = page.locator('.reader-dock-tab[data-tab-id="start"]')
  const second = page.locator('.reader-dock-tab[data-tab-id="task"]')
  await expect(page.locator('.newtab-book')).toBeVisible()
  await page.evaluate(() => document.fonts.ready.then(() => undefined))
  const checkTabs = async () => {
    for (const tab of [first, second]) {
      await expect(tab).toBeVisible()
      expect(await tab.evaluate(el => {
        const cell = el.closest('.dv-tab')!.getBoundingClientRect()
        const content = el.getBoundingClientRect()
        return cell.left <= content.left + 1 && cell.right >= content.right - 1
          && content.width >= 120 && content.height === 40
      })).toBe(true)
    }
    const one = (await first.boundingBox())!
    const two = (await second.boundingBox())!
    expect(one.x + one.width).toBeLessThanOrEqual(two.x + 1)
  }
  await checkTabs()
  await second.click()
  await expect(second.getByRole('button', { name: '取消固定标签页' })).toHaveAttribute('aria-pressed', 'true')
  const panel = page.locator('.task-progress-panel')
  await expect(panel.getByRole('status')).toHaveText('当前没有运行中的任务。')
  await expect(panel.getByRole('progressbar')).toHaveCount(0)
  await expect(panel.getByRole('button')).toHaveCount(0)
  await page.mouse.move(0, 0)
  await info.attach('pinned-sidebar', {
    body: await page.screenshot({ path: info.outputPath('pinned-sidebar.png'), animations: 'disabled' }),
    contentType: 'image/png',
  })
  await page.getByRole('button', { name: '展开阅览工作区', exact: true }).click()
  await second.getByRole('button', { name: '取消固定标签页' }).click()
  await second.getByRole('button', { name: '固定标签页', exact: true }).click()
  await expect(second.getByRole('button', { name: '取消固定标签页' })).toHaveAttribute('aria-pressed', 'true')
  await first.click()
  await expect(page.locator('.newtab-book')).toBeVisible()
  await page.mouse.move(0, 0)
  await checkTabs()
  await info.attach('pinned-expanded', {
    body: await page.screenshot({ path: info.outputPath('pinned-expanded.png'), animations: 'disabled' }),
    contentType: 'image/png',
  })
})
