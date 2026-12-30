import {
  createReaderMarkdownWindow, readerMarkdownHeadings, readerMarkdownPreviewSourceLimit,
} from './readerMarkdown'
import type { ReaderMarkdownJob, ReaderMarkdownReply } from './readerMarkdownBackground'

let source = ''
let windowed: ReturnType<typeof createReaderMarkdownWindow> | undefined
const previewWindow = () => windowed ??= createReaderMarkdownWindow(source)

function execute(job: ReaderMarkdownJob) {
  switch (job.task) {
    case 'headings': {
      if (source.length > readerMarkdownPreviewSourceLimit) throw new Error('此 Markdown 超出自动标题提取大小，可在完整源码中查看。')
      const headings = windowed?.headings ?? readerMarkdownHeadings(source)
      if (headings.length > 3000) throw new Error('此 Markdown 标题过多，可在完整源码中查看。')
      return headings
    }
    case 'sourceSelection': return previewWindow().sourceSelection(job.input.ranges)
    case 'windowIndex': return previewWindow().blocks
    case 'windowBlocks': return previewWindow().render(job.input.ids, job.input.marks)
    case 'locateBlock': return previewWindow().locate(job.input.range)
    case 'windowSelection': return previewWindow().windowSelection(job.input.anchor, job.input.head)
    case 'anchorBlock': return previewWindow().anchor(job.input.anchor)
    case 'findInSource': return previewWindow().find(job.input.query, job.input.from, job.input.direction)
  }
}

self.onmessage = ({ data }: MessageEvent<ReaderMarkdownJob | { source: string }>) => {
  if ('source' in data) {
    source = data.source
    windowed = undefined
    return
  }
  let reply: ReaderMarkdownReply
  try { reply = { id: data.id, result: execute(data) } }
  catch (error) { reply = { id: data.id, error: error instanceof Error ? error.message : String(error) } }
  self.postMessage(reply)
}
