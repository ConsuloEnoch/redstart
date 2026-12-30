import { existsSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

const web = fileURLToPath(new URL('../', import.meta.url))

/** Suites requiring an explicit build still check SK_ELECTRON_EXECUTABLE themselves. */
export function desktopExecutable(checkpoint) {
  if (process.env.SK_ELECTRON_EXECUTABLE) return process.env.SK_ELECTRON_EXECUTABLE
  if (process.env.SK_ELECTRON_TEST_APP) return join(web, 'node_modules', 'electron', 'dist', 'electron.exe')
  const current = join(web, 'out', 'Redstart-win32-x64', 'Redstart.exe')
  if (existsSync(current)) return current
  if (checkpoint) {
    const rebuilt = join(web, checkpoint, 'Redstart-win32-x64', 'Redstart.exe')
    if (existsSync(rebuilt)) return rebuilt
    const historical = join(web, checkpoint, 'ShiliaoKB-win32-x64', 'ShiliaoKB.exe')
    if (existsSync(historical)) return historical
  }
  const legacy = join(web, 'out', 'ShiliaoKB-win32-x64', 'ShiliaoKB.exe')
  return existsSync(legacy) ? legacy : current
}

/** A packaged executable takes no app path. Source runs use an isolated compiled host. */
export function desktopAppArgs() {
  return process.env.SK_ELECTRON_TEST_APP ? [process.env.SK_ELECTRON_TEST_APP] : []
}
