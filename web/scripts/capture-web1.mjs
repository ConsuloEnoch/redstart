import { chromium } from '@playwright/test'
import { mkdir } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

const assets = fileURLToPath(new URL('../../docs/gui/assets/', import.meta.url))
await mkdir(assets, { recursive: true })
const browser = await chromium.launch({ channel: 'msedge', headless: true })
const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 })
try {
  await page.goto('http://127.0.0.1:4174/', { waitUntil: 'networkidle' })
  await page.locator('tbody tr').nth(0).locator('input[type="checkbox"]').click()
  await page.locator('tbody tr').nth(2).locator('input[type="checkbox"]').click()
  await page.getByRole('button', { name: '显示工作区' }).click()
  await page.screenshot({ path: `${assets}/web1-workbench-preview.png`, fullPage: true })

  await page.getByRole('button', { name: /高级检索/ }).click()
  await page.getByRole('button', { name: '添加字段条件' }).click()
  await page.getByLabel('字段').selectOption('title')
  await page.getByLabel('题名条件值').fill('铁路')
  await page.getByText('出版年起').locator('input').fill('1930')
  await page.getByText('出版年止').locator('input').fill('1938')
  await page.screenshot({ path: `${assets}/web1-advanced-search.png`, fullPage: true })

  await page.getByRole('button', { name: '关闭高级检索' }).click()
  await page.locator('tbody tr').nth(1).dblclick()
  await page.screenshot({ path: `${assets}/web1-expanded-reader.png`, fullPage: true })

  await page.reload({ waitUntil: 'networkidle' })
  await page.getByLabel('全文检索式').fill('铁路 AND 地方经济')
  await page.getByRole('button', { name: '检索', exact: true }).click()
  await page.screenshot({ path: `${assets}/web1-search-hits.png`, fullPage: true })
  await page.locator('tbody tr').nth(0).locator('.hit-pages button').nth(1).click()
  await page.locator('tbody tr').nth(1).dblclick()
  await page.screenshot({ path: `${assets}/web1-parallel-reader.png`, fullPage: true })
} finally {
  await browser.close()
}
