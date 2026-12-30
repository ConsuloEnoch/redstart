import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import type { Plugin } from 'vite'

// Both production renderers use this hook, including direct Vite and Forge builds.
// Dev and watch mode stay available while a change is being worked on.
export function designGuard(): Plugin {
  return {
    name: 'shiliao:design-check',
    apply: 'build',
    enforce: 'pre',
    configResolved() {
      const script = fileURLToPath(new URL('./scripts/design/check.mjs', import.meta.url))
      execFileSync(process.execPath, [script], { stdio: 'inherit' })
    },
  }
}
