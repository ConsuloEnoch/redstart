import { expect, test } from '@playwright/test'
import { openImport } from '../e2e/import-preflight'

test('文献任务 · 按提交批次跨页控制、恢复与失败重试', async ({ page }, info) => {
  await openImport(page, 'ready')
  await page.evaluate(() => {
    const tasks = window.shiliao!.tasks
    const jobs = Array.from({ length: 68 }, (_, i) => i + 1)
    const first = {
      number: 1, submission_id: 'a'.repeat(32), kind: 'ingest' as const, title: '沿江商埠调查资料汇编（第一卷）',
      models: ['合成解析服务'], done: 6, total: 79, cancelled: 1, interrupted: 2, running: 2, pending: 66, stopping: 0,
      targets: { pause: jobs, resume: [] as number[], cancel: [...jobs, 69, 70], recover: [69, 70, 71, 72], retry_failed: [71, 72] },
    }
    const second = {
      number: 80, submission_id: 'b'.repeat(32), kind: 'embed' as const, title: '铁路运输统计年报'.repeat(6),
      models: ['合成向量服务'], done: 21, total: 23, cancelled: 0, interrupted: 2, running: 0, pending: 0, stopping: 0,
      targets: { pause: [], resume: [], cancel: [80, 81], recover: [80, 81], retry_failed: [] },
    }
    tasks.batches = async generation => ({ generation, offset: 0, total: 2, rows: structuredClone([second, first]) })
    tasks.failures = async (generation, submission_id, offset = 0) => ({
      generation, submission_id, offset, total: 11,
      rows: Array.from({ length: offset ? 1 : 10 }, (_, i) => ({
        job_id: offset ? 72 : 71, status: 'partial' as const, title: offset ? '口岸档案' : first.title,
        stage: 'OCR', page_no: 4 + i + offset, reason: '单页超过服务上传限制，其他页面已保存。',
      })),
    })
    tasks.batch = async (generation, submission_id, action, ids, confirmed) => {
      if (submission_id !== first.submission_id || ids.join() !== first.targets[action].join())
        throw Error('批次或任务范围变化')
      if (action === 'pause') {
        first.targets.resume = jobs
        first.targets.pause = []
        first.pending = first.running = 0
      } else if (action === 'resume') {
        first.targets.pause = jobs
        first.targets.resume = []
        first.pending = 66
        first.running = 2
      } else if (!confirmed) throw Error('未经确认')
      const uncertain = action === 'retry_failed' ? 1 : 0
      return { generation, submission_id, action, applied: ids.length - uncertain, skipped: 0, blocked: 0, uncertain }
    }
  })
  await page.getByRole('button', { name: '导入文件', exact: true }).click()
  const trigger = page.getByRole('button', { name: '管理批次', exact: true })
  await trigger.click()
  const dialog = page.getByRole('dialog', { name: '管理任务批次' })
  const batch = dialog.getByRole('region', { name: '批次 #1', exact: true })
  const capture = async (name: string) => {
    await page.mouse.move(0, 0)
    await page.evaluate(() => document.fonts.ready.then(() => undefined))
    expect(await page.locator('html, .document-task-list, [role="dialog"], [role="alertdialog"], [aria-label^="批次 #"]').evaluateAll(
      nodes => nodes.filter(node => node.scrollWidth > node.clientWidth + 1).map(node => node.className),
    )).toEqual([])
    await info.attach(name, { body: await page.screenshot({ path: info.outputPath(name + '.png'), animations: 'disabled' }), contentType: 'image/png' })
  }
  await expect(batch).toContainText('排队 66')
  await capture('task-batches')
  await expect(batch.getByRole('progressbar')).toHaveAttribute('aria-valuetext', '6 / 79 篇')
  await batch.getByRole('button', { name: '批次 #1 失败清单' }).click()
  await expect(batch).toContainText('文献第 4 页')
  await batch.getByRole('button', { name: '下一页记录' }).click()
  await expect(batch).toContainText('作业 #72')
  await expect(batch).toContainText('文献第 14 页')
  await batch.getByText('作业 #72', { exact: false }).scrollIntoViewIfNeeded()
  await capture('ocr-batch-failures')
  await batch.getByRole('button', { name: '批次 #1 失败清单' }).click()
  await batch.getByRole('button', { name: '暂停批次' }).click()
  await expect(batch).toContainText('暂停 68')
  await expect(dialog.getByRole('status')).toContainText('已受理 68 篇')
  await batch.getByRole('button', { name: '继续批次' }).click()
  await expect(batch).toContainText('运行中 2')
  await batch.getByRole('button', { name: '批量恢复' }).click()
  const prompt = page.getByRole('alertdialog')
  await expect(prompt).toContainText('核对 4 篇')
  await capture('task-batch-recover')
  await prompt.getByRole('button', { name: '返回' }).click()
  await batch.getByRole('button', { name: '仅重试失败项' }).click()
  await expect(prompt).toContainText('核对 2 篇')
  await prompt.getByRole('button', { name: '确认仅重试失败项' }).click()
  await expect(dialog.getByRole('status')).toContainText('1 篇远端结果未明')
  await capture('task-batch-skipped')
  await batch.getByRole('button', { name: '取消批次' }).click()
  await expect(prompt).toContainText('停止本批 70 篇')
  await page.keyboard.press('Escape')
  await expect(prompt).toHaveCount(0)
  await expect(batch).toBeVisible()
  await dialog.getByRole('button', { name: '关闭', exact: true }).click()
  await expect(trigger).toBeFocused()
})
