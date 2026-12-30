// @vitest-environment node
import { afterEach, describe, expect, it, vi } from 'vitest'
import { SidecarClient } from '../../electron/sidecar'

function fixture() {
  const messages: Array<{ id: string; method: string; params: Record<string, unknown> }> = []
  const client = new SidecarClient('D:/synthetic-reader')
  const wire = client as unknown as {
    child: unknown
    acceptLine: (line: string) => void
    pending: Map<string, unknown>
  }
  wire.child = { stdin: { writable: true, write: (line: string) => { messages.push(JSON.parse(line)); return true } } }
  const respond = (index: number, result: unknown = {}) => wire.acceptLine(JSON.stringify({ v: 1, id: messages[index]!.id, ok: true, result }))
  return { client, messages, respond, wire }
}

afterEach(() => vi.useRealTimers())

describe('sidecar read cancellation', () => {
  it('sends cancellation with the stable request ID on abort and ignores late data', async () => {
    const { client, messages, respond, wire } = fixture()
    const controller = new AbortController()
    const pending = client.callCancellable('reader.page', { generation: 'synthetic' }, { requestId: 'navigation-1', signal: controller.signal })
    const rejected = expect(pending).rejects.toMatchObject({ name: 'AbortError', code: 'cancelled' })
    controller.abort()
    await rejected
    expect(messages.map(message => message.method)).toEqual(['reader.page', 'reader.cancel'])
    expect(messages[1]!.params.request_id).toBe('navigation-1')
    respond(0, { text: 'stale' })
    respond(1, { cancelled: true })
    expect(wire.pending.size).toBe(0)
  })

  it.each(['catalogue.page', 'catalogue.query'])('cancels backend work when %s times out', async (method) => {
    vi.useFakeTimers()
    const { client, messages, respond } = fixture()
    const pending = client.call(method, {}, 100)
    const rejected = expect(pending).rejects.toMatchObject({ code: 'timeout' })
    await vi.advanceTimersByTimeAsync(100)
    await rejected
    expect(messages[1]!.method).toBe('reader.cancel')
    expect(messages[1]!.params.request_id).toBe(messages[0]!.params.request_id)
    respond(1, { cancelled: true })
  })

  it('uses the renderer request ID to stop remaining Zotero writes on timeout', async () => {
    vi.useFakeTimers()
    const { client, messages, respond } = fixture()
    const pending = client.callCancellable('zotero.commit-create', { selected_ids: [5, 7] }, { requestId: 'zbatch-1' }, 100)
    const rejected = expect(pending).rejects.toMatchObject({ code: 'timeout' })
    await vi.advanceTimersByTimeAsync(100)
    await rejected
    expect(messages).toMatchObject([
      { method: 'zotero.commit-create', params: { selected_ids: [5, 7], request_id: 'zbatch-1' } },
      { method: 'zotero.cancel', params: { request_id: 'zbatch-1' } },
    ])
    respond(1, { cancelled: true })
  })

  it('removes the abort listener after a successful read', async () => {
    const { client, messages, respond, wire } = fixture()
    const controller = new AbortController()
    const pending = client.callCancellable('reader.page', {}, { signal: controller.signal })
    respond(0, { page: 1 })
    await expect(pending).resolves.toEqual({ page: 1 })
    controller.abort()
    expect(messages).toHaveLength(1)
    expect(wire.pending.size).toBe(0)
  })

  it('does not send an already cancelled read or accept cancellation for mutations', async () => {
    const { client, messages } = fixture()
    const controller = new AbortController()
    controller.abort()
    await expect(client.callCancellable('reader.page', {}, { signal: controller.signal })).rejects.toMatchObject({ code: 'cancelled' })
    await expect(client.call('reader.commit', {}, 100, { signal: controller.signal })).rejects.toThrow('只有正文读取')
    expect(messages).toHaveLength(0)
  })
})
