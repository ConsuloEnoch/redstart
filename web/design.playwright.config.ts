import { defineConfig, devices } from '@playwright/test'
import base from './playwright.config'

const strictDesign = process.env.npm_lifecycle_event === 'design:verify:strict'
const report = strictDesign ? 'browser-strict' : 'browser'

export default defineConfig({
  ...base,
  testDir: './design-e2e',
  workers: 2,
  metadata: { strictDesign },
  outputDir: '../.tmp/gui-design/' + report + '-results',
  reporter: [
    ['list'],
    ['./scripts/design/browser-report.mjs'],
    ['html', { outputFolder: '../.tmp/gui-design/' + report, open: 'never' }],
  ],
  projects: [
    ...base.projects!,
    ...[800, 1024].map(width => ({
      name: 'edge-' + width,
      use: { ...devices['Desktop Edge'], viewport: { width, height: 768 } },
    })),
  ],
})
