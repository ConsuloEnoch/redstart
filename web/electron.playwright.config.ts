import{defineConfig}from'@playwright/test'
process.env.NO_PROXY='127.0.0.1,localhost';process.env.no_proxy='127.0.0.1,localhost'
export default defineConfig({testDir:'./electron-e2e',outputDir:'electron-test-results',workers:1,fullyParallel:false,retries:0,timeout:45_000,reporter:[['list']]})
