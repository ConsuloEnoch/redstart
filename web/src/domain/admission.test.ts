import { describe, expect, it, vi } from 'vitest'
import { directRows, documentIds, receipt, runAdmission } from '../../electron/admission'

describe('large preflight admission', () => {
  it('passes only validated preflight IDs and limits full document lists to 50000', () => {
    const rows = Array.from({ length: 4097 }, (_, i) => ({
      id: i.toString(16).padStart(32, '0'), title: '合成来源', body_source: 'ocr' as const,
    }))
    const wire = directRows(rows)
    expect(wire.ids).toEqual(rows.map(r => r.id))
    expect(JSON.stringify(wire)).not.toContain('合成来源')
    expect(() => directRows([{ ...rows[0]!, file_ids: ['injected'] }])).toThrow()
    expect(() => documentIds([1, 1])).toThrow()
    expect(() => documentIds([1, NaN])).toThrow()
    expect(() => documentIds(Array(50_001).fill(1))).toThrow()
    expect(documentIds(Array.from({ length: 50_000 }, (_, i) => i + 1))).toHaveLength(50_000)
  })

  it('starts once and polls the original handle without resubmitting', async () => {
    const base = { kind: 'admission', task_id: 'job', library_generation: 'lib' }
    const call = vi.fn().mockResolvedValueOnce({ ...base, state: 'pending' })
      .mockResolvedValueOnce({ ...base, state: 'done', result: { receipt_id: 'submitted' } })
    const result = await runAdmission({ call }, { generation: 'lib', action: 'ocr' })
    expect(result.receipt_id).toBe('submitted')
    expect(call.mock.calls[1]).toEqual(['task.snapshot', { task_id: 'job' }])
    call.mockResolvedValueOnce({ ...base, library_generation: 'changed', state: 'done', result })
    await expect(runAdmission({ call }, { generation: 'lib' })).rejects.toThrow('不一致')
  })

  it('receives all three result lists and rejects a stale page', async () => {
    const entries = Array.from({ length: 260 }, (_, i) => String(i))
    const rows = (count: number, offset: number) => entries.slice(offset, Math.min(offset + 128, count))
    const call = vi.fn().mockImplementation(async (_method: string, { offset = 0 }) => ({
      submission_id: 'one', receipt_offset: offset, accepted_count: 260, rejected_count: 150, skipped_count: 131,
      accepted_ids: rows(260, offset), rejected: rows(150, offset).map(id => ({ id, reason: '未登记' })),
      skipped_ids: rows(131, offset),
    }))
    const result = await receipt({ call }, 'lib', 'one')
    expect(result?.accepted_ids).toEqual(entries)
    expect(result?.rejected).toHaveLength(150)
    expect(result?.skipped_ids).toHaveLength(131)
    expect(call).toHaveBeenCalledTimes(3)
    await expect(receipt({ call }, 'lib', 'other')).rejects.toThrow('不一致')
  })
})
