// @vitest-environment node
import { afterEach, expect, it } from 'vitest'
import { mkdtemp, readFile, readdir, rm } from 'node:fs/promises'
import path from 'node:path'
import { tmpdir } from 'node:os'
import { WorkspaceStore } from '../../electron/workspace'

let directory = ''
afterEach(async () => {
  const target = path.resolve(directory)
  if (directory && target.startsWith(`${path.resolve(tmpdir())}${path.sep}`) && path.basename(target).startsWith('shiliao-workspace-')) await rm(target, { recursive: true, force: true })
  directory = ''
})

it('serializes concurrent layout writes and flushes the final snapshot without partial-file races', async () => {
  directory = await mkdtemp(path.join(tmpdir(), 'shiliao-workspace-'))
  const store = new WorkspaceStore(directory)
  const writes = Array.from({ length: 30 }, (_, revision) => store.save({ preferences: { sidebarCollapsed: true }, layout: { revision, page: revision + 1 } }))
  await store.flush()
  await Promise.all(writes)
  const raw = JSON.parse(await readFile(path.join(directory, 'workspace-layout.v1.json'), 'utf8'))
  expect(raw.layout).toEqual({ revision: 29, page: 30 })
  expect(await store.load()).toEqual({ values: raw, warning: '' })
  expect(await readdir(directory)).toEqual(['workspace-layout.v1.json'])
})

it('saves Dockview v2 separately and preserves the exact v1 migration input', async () => {
  directory = await mkdtemp(path.join(tmpdir(), 'shiliao-workspace-'))
  const store = new WorkspaceStore(directory)
  const previous = { preferences: { sidebarCollapsed: true }, layout: { version: 1, root: null } }
  await store.save(previous)
  const before = await readFile(path.join(directory, 'workspace-layout.v1.json'), 'utf8')
  const modern = { preferences: previous.preferences, layout: { version: 2, engine: 'dockview', engineVersion: '8.6.1', dockOpen: true, dockWidth: 420, dockExpanded: false, sessionTabs: [],
    dockview: { grid: { root: { type: 'branch', data: [] }, width: 420, height: 800, orientation: 'HORIZONTAL' }, panels: {} } } }
  await store.save(modern)
  await store.flush()
  expect(await store.load()).toEqual({ values: modern, warning: '' })
  expect(await readFile(path.join(directory, 'workspace-layout.v1.json'), 'utf8')).toBe(before)
  expect(await readFile(path.join(directory, 'workspace-layout.v1.before-dockview.json'), 'utf8')).toBe(before)
})
