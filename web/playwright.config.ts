import { defineConfig, devices } from '@playwright/test'

process.env.NO_PROXY = '127.0.0.1,localhost'
process.env.no_proxy = '127.0.0.1,localhost'

export default defineConfig({
  testDir: './e2e',
  outputDir: 'test-results',
  fullyParallel: false,
  forbidOnly: true,
  retries: 0,
  reporter: [['list']],
  globalSetup: './e2e/global-setup.ts',
  use: {
    baseURL: 'http://127.0.0.1:4174',
    channel: 'msedge',
    locale: 'zh-CN',
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
  },
  projects: [
    { name: 'edge-1366', use: { ...devices['Desktop Edge'], viewport: { width: 1366, height: 768 } } },
    { name: 'edge-1920', use: { ...devices['Desktop Edge'], viewport: { width: 1920, height: 1080 } } },
    { name: 'edge-1366-dpi125', use: { ...devices['Desktop Edge'], viewport: { width: 1093, height: 614 }, deviceScaleFactor: 1.25 } },
    { name: 'edge-1366-dpi150', use: { ...devices['Desktop Edge'], viewport: { width: 911, height: 512 }, deviceScaleFactor: 1.5 } },
    { name: 'edge-1920-dpi125', use: { ...devices['Desktop Edge'], viewport: { width: 1536, height: 864 }, deviceScaleFactor: 1.25 } },
    { name: 'edge-1920-dpi150', use: { ...devices['Desktop Edge'], viewport: { width: 1280, height: 720 }, deviceScaleFactor: 1.5 } },
  ],
})
