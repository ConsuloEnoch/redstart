import type { ReaderSelection, TextRange } from '../../electron/reader-contracts'
import type { MarkdownMark, ReaderMarkdownBlock, ReaderMarkdownHeading, ReaderMarkdownPoint, ReaderMarkdownWindowBlock } from './readerMarkdown'

export type { ReaderMarkdownBlock, ReaderMarkdownPoint, ReaderMarkdownWindowBlock } from './readerMarkdown'

export interface ReaderMarkdownPreviewPart { leafId: string; from: number; to: number }
export interface ReaderMarkdownTasks {
  headings: { input: null; output: ReaderMarkdownHeading[] }
  sourceSelection: { input: { ranges: TextRange[] }; output: ReaderSelection }
  windowIndex: { input: null; output: ReaderMarkdownBlock[] }
  windowBlocks: { input: { ids: number[]; marks: MarkdownMark[] }; output: ReaderMarkdownWindowBlock[] }
  locateBlock: { input: { range: TextRange }; output: { blockId: number; leafId?: string } | undefined }
  windowSelection: { input: { anchor: ReaderMarkdownPoint; head: ReaderMarkdownPoint }; output: ReaderSelection }
  anchorBlock: { input: { anchor: string }; output: number | undefined }
  findInSource: { input: { query: string; from: number; direction: 1 | -1 }; output: { from: number; to: number; range: TextRange } | undefined }
}
export type ReaderMarkdownJob = {
  [Task in keyof ReaderMarkdownTasks]: {
    id: number
    task: Task
    input: ReaderMarkdownTasks[Task]['input']
  }
}[keyof ReaderMarkdownTasks]
export type ReaderMarkdownReply = { id: number; result: unknown } | { id: number; error: string }

export function startReaderMarkdownWork(source: string) {
  const worker = new Worker(new URL('./readerMarkdown.worker.ts', import.meta.url), { type: 'module' })
  let nextId = 0
  const pending = new Map<number, { resolve: (value: unknown) => void; reject: (error: Error) => void }>()
  let stopped = false
  function stop(error = new DOMException('排版处理已取消。', 'AbortError')) {
    if (stopped) return
    stopped = true
    worker.terminate()
    for (const entry of pending.values()) entry.reject(error)
    pending.clear()
  }
  worker.onmessage = ({ data }: MessageEvent<ReaderMarkdownReply>) => {
    const entry = pending.get(data.id)
    if (!entry) return
    pending.delete(data.id)
    if ('error' in data) entry.reject(new Error(data.error))
    else entry.resolve(data.result)
  }
  worker.onerror = () => stop(new DOMException('后台 Markdown 处理无法启动。', 'OperationError'))
  worker.postMessage({ source })
  return {
    stop,
    run<Task extends keyof ReaderMarkdownTasks>(task: Task, input: ReaderMarkdownTasks[Task]['input']) {
      return new Promise<ReaderMarkdownTasks[Task]['output']>((resolve, reject) => {
        if (stopped) { reject(new DOMException('排版处理已取消。', 'AbortError')); return }
        const id = ++nextId
        pending.set(id, { resolve: value => resolve(value as ReaderMarkdownTasks[Task]['output']), reject })
        try { worker.postMessage({ id, task, input }) }
        catch (error) {
          pending.delete(id)
          reject(error)
        }
      })
    },
  }
}
