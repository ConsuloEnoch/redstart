/**
 * Windows x64, dev Python with psutil. Use independently extracted portable packages.
 * node web/scripts/bench-desktop-startup.mjs --exe path/to/Redstart.exe
 *   [--compare-exe path/to/Redstart.exe] --output .tmp/timing --rounds 5
 * Output and optional --library must be NEW directories. No existing library is used.
 */
import assert from 'node:assert/strict'
import { spawn, execFileSync } from 'node:child_process'
import { once } from 'node:events'
import { appendFile, mkdir, readFile, realpath, writeFile } from 'node:fs/promises'
import { createServer } from 'node:net'
import { dirname, join, resolve } from 'node:path'
import { createInterface } from 'node:readline'
import { setTimeout as wait } from 'node:timers/promises'
import { parseArgs } from 'node:util'
import { chromium } from '@playwright/test'

const string = { type: 'string' }
const { values: args } = parseArgs({ options: {
  exe: string, 'compare-exe': string, library: string, output: string, python: string,
  rounds: string, docs: string, 'idle-ms': string,
} })
assert.equal(process.platform, 'win32')
assert.ok(args.exe && args.output, 'Supply --exe and a new --output directory')
const root = resolve(import.meta.dirname, '../..')
const python = resolve(args.python ?? join(root, '.venv/Scripts/python.exe'))
const probe = ['-I', '-B', '-X', 'utf8', join(import.meta.dirname, 'desktop_probe.py')]
const output = resolve(args.output)
const library = resolve(args.library ?? join(output, 'library'))
const rounds = Number(args.rounds ?? 5), docs = Number(args.docs ?? 1000), idleMs = Number(args['idle-ms'] ?? 5000)
assert.ok([rounds, docs, idleMs].every(x => Number.isSafeInteger(x) && x > 0))
const hosts = []
for (const file of [args.exe, args['compare-exe']].filter(Boolean)) {
  const exe = await realpath(file)
  const build = JSON.parse((await readFile(join(dirname(exe), 'build-info.json'), 'utf8')).replace(/^\uFEFF/, ''))
  hosts.push({ exe, id: hosts.length ? 'candidate' : 'baseline', version: build.software_version, commit: build.git_commit })
}
await mkdir(dirname(output), { recursive: true })
await mkdir(output)
const base = Object.fromEntries(Object.entries(process.env).filter(([key]) =>
  !/^(SK_|PYTHON|ELECTRON_|NODE_OPTIONS|VIRTUAL_ENV)/i.test(key)))
process.env.NO_PROXY = process.env.no_proxy = '127.0.0.1,localhost'

async function isolated(folder) {
  const tmp = join(folder, 'tmp')
  await mkdir(tmp, { recursive: true })
  return {
    ...base, TEMP: tmp, TMP: tmp, TMPDIR: tmp, PYTHONUTF8: '1', NO_PROXY: '127.0.0.1,localhost',
    SK_RUNTIME_DIR: join(folder, 'runtime'), SK_ZOTERO_BRIDGE_DIR: join(folder, 'bridge'),
    SK_ELECTRON_USER_DATA: join(folder, 'profile'), SK_ELECTRON_TEST_ROOT: output,
    SK_ELECTRON_TEST: '1', SK_ELECTRON_DEMO: '0',
  }
}

const observer = { cwd: root, windowsHide: true, env: await isolated(join(output, 'observer')) }
const uid = execFileSync(python, [...probe, 'seed', library, String(docs)], { ...observer, encoding: 'utf8' }).trim()
assert.ok(uid)

async function launch(host, scenario, round) {
  const portServer = createServer()
  portServer.listen(0, '127.0.0.1')
  await once(portServer, 'listening')
  const port = portServer.address().port
  await new Promise(done => portServer.close(done))
  const env = await isolated(join(output, host.id, scenario))
  env.SK_ELECTRON_TEST_PORT = String(port)
  const withLibrary = scenario === 'catalogue'
  const watcher = spawn(python, [...probe, 'watch'], { ...observer, stdio: ['pipe', 'pipe', 'inherit'] })
  const lines = createInterface({ input: watcher.stdout })[Symbol.asyncIterator]()
  let child, browser, page, failure, interval, sampling
  const samples = []
  try {
    assert.equal((await lines.next()).value, 'ready')
    const start = performance.now()
    const elapsed = () => Math.round(performance.now() - start)
    child = spawn(host.exe, withLibrary ? ['--library', library] : [], {
      cwd: dirname(host.exe), env, windowsHide: true, stdio: 'ignore',
    })
    child.on('error', err => { failure = err })
    watcher.stdin.write(child.pid + '\n')
    async function sample(detail) {
      watcher.stdin.write(detail ? 'detail\n' : 'sample\n')
      const row = await lines.next()
      assert.ok(!row.done, 'Memory probe exited')
      return { ms: elapsed(), ...JSON.parse(row.value) }
    }
    function tick() {
      if (!sampling) sampling = sample(false).then(value => samples.push(value))
        .catch(err => { failure = err }).finally(() => { sampling = null })
    }
    tick()
    interval = setInterval(tick, 100)
    while (!page && elapsed() < 30000) {
      if (failure) throw failure
      assert.equal(child.exitCode, null, 'App exited before connecting')
      browser ??= await chromium.connectOverCDP('http://127.0.0.1:' + port, { timeout: 1000 }).catch(() => null)
      page = browser?.contexts().flatMap(c => c.pages()).find(p => p.url().startsWith('app://renderer/index.html'))
      if (!page) await wait(20)
    }
    assert.ok(page, 'Renderer did not start')
    const target = withLibrary
      ? '[data-testid="catalogue-scroll"][aria-busy="false"] tr[data-row-id]'
      : '.welcome-action-card[aria-labelledby="welcome-create"] button:enabled'
    // Poll on animation frames to avoid adding a locator retry interval to the result.
    await page.waitForFunction(selector => {
      const connected = document.querySelector('.host-summary')?.textContent.includes('Electron 已连接')
      const element = document.querySelector(selector)
      return connected && element?.checkVisibility() && element.getClientRects().length > 0
    }, target, { polling: 'raf', timeout: 30000 })
    await page.evaluate(async () => {
      await document.fonts.ready
      await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done())))
    })
    const readyMs = elapsed()
    clearInterval(interval)
    await sampling
    if (failure) throw failure
    const ready = await sample(true)
    const snapshot = await page.evaluate(() => window.shiliao.libraries.snapshot())
    assert.equal(snapshot.mode, withLibrary ? 'ready' : 'none')
    if (withLibrary) {
      assert.equal(snapshot.libraryUuid, uid)
      assert.equal(snapshot.counts.documents, docs)
    }
    await wait(Math.max(0, readyMs + idleMs - elapsed()))
    const idle = await sample(true)
    let search
    if (withLibrary) {
      const input = page.getByLabel('全文检索式')
      assert.equal(await page.locator('tr[data-row-id] .hit-snippet').count(), 0, 'Unexpected restored query')
      await input.fill('铁路')
      const submitted = elapsed()
      await input.press('Enter')
      await page.waitForFunction(selector => {
        const hit = document.querySelector(selector + ' .hit-snippet')
        return hit?.checkVisibility() && hit.textContent.includes('铁路')
      }, target, { polling: 'raf', timeout: 30000 })
      await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done()))))
      const queryMs = elapsed() - submitted
      await wait(idleMs)
      search = { queryMs, idle: await sample(true) }
    }
    for (const mem of [ready, idle, search?.idle].filter(Boolean)) {
      assert.ok(mem.breakdown.some(row => row.role === 'sidecar'), 'Missing packaged sidecar')
    }
    const peak = key => Math.max(...samples.map(row => row[key]), ready[key])
    return { host: host.id, scenario, round, freshProfile: round === 1, readyMs, ready, idle, search,
      sampledPeak: { private: peak('private'), workingSet: peak('workingSet') }, samples }
  } finally {
    clearInterval(interval)
    watcher.stdin.end()
    if (page && !page.isClosed()) await page.evaluate(() => window.shiliao.host.quitForTest()).catch(() => {})
    await browser?.close().catch(() => {})
    if (child?.pid && child.exitCode === null) {
      await Promise.race([once(child, 'exit'), wait(10000, null, { ref: false })])
      if (child.exitCode === null) {
        child.kill()
        throw new Error('Test app failed to shut down normally')
      }
    }
  }
}

const results = []
for (let round = 1; round <= rounds; round++) {
  for (const scenario of ['welcome', 'catalogue']) {
    for (const host of round % 2 ? hosts : [...hosts].reverse()) {
      const result = await launch(host, scenario, round)
      results.push(result)
      await appendFile(join(output, 'runs.jsonl'), JSON.stringify(result) + '\n')
      const { private: committed, workingSet, uniqueResident, processes } = result.idle
      console.log(JSON.stringify({ host: host.id, scenario, round, readyMs: result.readyMs, committed, workingSet, uniqueResident, processes }))
    }
  }
}
await writeFile(join(output, 'results.json'), JSON.stringify({
  hosts: hosts.map(({ id, version, commit }) => ({ id, version, commit })),
  docs, rounds, idleMs, memoryUnit: 'bytes', results,
}, null, 2) + '\n', { flag: 'wx' })
