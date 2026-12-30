/** Build snapshots only at the save boundary, coalescing scroll/layout changes. */
export function workspaceAutosave(save: () => Promise<void>, failed: (error: unknown) => void) {
  let idle: ReturnType<typeof setTimeout> | undefined, maximum: ReturnType<typeof setTimeout> | undefined
  let dirty = false, writing: Promise<void> | undefined
  const clear = () => { clearTimeout(idle); clearTimeout(maximum); idle = undefined; maximum = undefined }
  async function flush(): Promise<void> {
    clear()
    if (writing) await writing
    if (!dirty) return
    dirty = false
    writing = save()
    try { await writing } catch (error) { dirty = true; throw error } finally { writing = undefined }
    if (dirty) await flush()
  }
  const run = () => { void flush().catch(failed) }
  return {
    schedule() { dirty = true; clearTimeout(idle); idle = setTimeout(run, 500); maximum ??= setTimeout(run, 2000) },
    flush,
    dispose() { clear() },
  }
}
