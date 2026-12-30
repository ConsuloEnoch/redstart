import { expect, test } from '@playwright/test'
import { execFile } from 'node:child_process'
import { copyFile, mkdir, mkdtemp, readFile, writeFile } from 'node:fs/promises'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'
import ts from 'typescript'

const web = fileURLToPath(new URL('../', import.meta.url))

test('native window menu shortcuts zoom and restore the original viewport, including Ctrl+wheel', async ({}, info) => {
  // CDP's Input.dispatchKeyEvent can reach the DOM without firing Electron's
  // before-input-event. Exercise the actual host module in a private window.
  const tmp = resolve(web, '../.tmp')
  await mkdir(tmp, { recursive: true })
  const dir = await mkdtemp(join(tmp, 'native-window-menu-'))
  const profile = join(dir, 'profile')
  await mkdir(profile)
  // Keep window-menu.js resolvable from native-views' extensionless require.
  for (const name of ['window-menu', 'native-views', 'wheel-zoom']) {
    const source = await readFile(join(web, 'electron', name + '.ts'), 'utf8')
    const compiled = ts.transpileModule(source, {
      fileName: name + '.ts',
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
    })
    await writeFile(join(dir, name + (name === 'window-menu' ? '.js' : '.cjs')), compiled.outputText)
  }
  await copyFile(join(web, 'electron-e2e/window-menu-probe.cjs'), join(dir, 'probe.cjs'))
  const env: NodeJS.ProcessEnv = { ...process.env, TEMP: dir, TMP: dir }
  delete env.ELECTRON_RUN_AS_NODE
  const electron = join(web, 'node_modules/electron/dist/electron.exe')
  await promisify(execFile)(electron, ['--user-data-dir=' + profile, join(dir, 'probe.cjs')], {
    cwd: dir, windowsHide: true, env, timeout: 30_000,
  })
  const report = await readFile(join(dir, 'result.json'), 'utf8')
  await info.attach('native-zoom', { body: report, contentType: 'application/json' })
  const { original, larger, restored, smaller, reset, presses, wheel } = JSON.parse(report)
  expect(presses).toEqual(['=', '0', '-', '0'])
  expect(original).toBeGreaterThan(0)
  expect(larger).toBeLessThan(original)
  expect(restored).toBe(original)
  expect(smaller).toBeGreaterThan(original)
  expect(reset).toBe(original)
  expect(wheel.ordinary.scroll).toBeGreaterThan(0)
  expect(wheel.ordinary.percent).toBe(100)
  expect(wheel.local).toMatchObject({ target: 'inner', count: 1, percent: 100, commands: 0 })
  expect(wheel.up).toEqual([110, 125, 150, 175, 200, 200])
  expect(wheel.down).toEqual([90, 80, 75, 67, 50, 50])
  expect(wheel.resets).toEqual([original, original, original])
  expect(wheel.help).toMatchObject({ percent: 110, viewPercent: 110 })
  expect(wheel.help.width).toBeLessThan(original)
  expect(wheel.intercepted).toBe(0)
  expect(wheel.commands).toEqual([...Array(6).fill('zoomIn'), ...Array(6).fill('zoomOut'), 'zoomIn'])
})
