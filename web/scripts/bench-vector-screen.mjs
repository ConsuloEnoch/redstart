/**
 * Offline Electron acceptance probe. Only synthetic fixtures and a loopback
 * OpenAI-compatible encoder are supported. Run separately from test discovery.
 *
 * node web/scripts/bench-vector-screen.mjs --fixture .tmp/example --queries 2 --rounds 1
 * Select SK_ELECTRON_EXECUTABLE. For source hosts also set SK_ELECTRON_TEST_APP.
 * Reuse --output to resume completed pairs. Attempts (including cold runs and
 * failed queries) are append-only. A new process never reuses a warm-up result.
 */
import { chromium } from '@playwright/test'
import { spawn } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
import { appendFile, mkdir, readFile, readdir, realpath, stat, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { createServer as socketServer } from 'node:net'
import { once } from 'node:events'
import { resolve, dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { setTimeout as delay } from 'node:timers/promises'
import { parseArgs } from 'node:util'
import assert from 'node:assert/strict'

const here = fileURLToPath(import.meta.url)
const web = resolve(dirname(here), '..')
const root = resolve(web, '..')
const digest = value => createHash('sha256').update(value).digest('hex')
const ms = x => +x.toFixed(3)
const message = error => (error instanceof Error ? error.message : String(error)).slice(0, 600)
const json = async path => JSON.parse(await readFile(path, 'utf8'))
const log = (path, item) => appendFile(path, JSON.stringify(item) + '\n')
const save = (path, item) => writeFile(path, JSON.stringify(item, null, 2) + '\n', { flag: 'wx' })

export function plan(count, seed, scope, round) {
  let state = Number.parseInt(digest(JSON.stringify({ seed, scope, round })).slice(0, 8), 16)
  const sample = () => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0
    return state / 4294967296
  }
  const ids = Array.from({ length: count }, (_, i) => i)
  for (let i = count - 1; i > 0; i--) {
    const j = Math.floor(sample() * (i + 1))
    ;[ids[i], ids[j]] = [ids[j], ids[i]]
  }
  const offset = sample() < .5 ? 1 : 0
  return ids.map((index, i) => ({
    index, modes: (offset + i) % 2 ? ['fast', 'exact'] : ['exact', 'fast'],
  }))
}

export function compare(first, second) {
  if (!first.ok || !second.ok) return { comparable: false }
  const a = first.rows, b = second.rows
  const check = n => {
    const ids = new Map(b.slice(0, n).map(row => [row.id, row]))
    const matches = a.slice(0, n).filter(row => ids.has(row.id))
    return {
      ordered: a.slice(0, n).every((row, i) => row.id === b[i].id),
      recall: matches.length / n,
      sourceDifferences: matches.filter(row => row.location !== ids.get(row.id).location).length,
      countDifferences: matches.filter(row => row.members !== ids.get(row.id).members).length,
      maxScoreDifference: matches.length ? Math.max(...matches.map(row => Math.abs(row.score - ids.get(row.id).score))) : null,
    }
  }
  return { comparable: true, top20: check(20), top50: check(50) }
}

export function percentiles(numbers) {
  const sorted = numbers.filter(Number.isFinite).sort((a, b) => a - b)
  if (!sorted.length) return null
  const p = quantile => sorted[Math.ceil(sorted.length * quantile) - 1]
  return { n: sorted.length, min: sorted[0], p50: p(.5), p95: p(.95), p99: p(.99), max: sorted.at(-1) }
}

export function summarize(pairs) {
  const group = {}
  for (const scope of new Set(pairs.map(row => row.scope))) {
    const data = pairs.filter(row => row.scope === scope)
    const compared = data.filter(row => row.comparable)
    const quality = key => {
      const stats = compared.map(row => row[key])
      return {
        orderedDifferences: stats.filter(row => !row.ordered).length,
        meanRecall: stats.length ? stats.reduce((sum, row) => sum + row.recall, 0) / stats.length : null,
        sourceDifferences: stats.reduce((sum, row) => sum + row.sourceDifferences, 0),
        countDifferences: stats.reduce((sum, row) => sum + row.countDifferences, 0),
        maxScoreDifference: stats.length ? Math.max(...stats.map(row => row.maxScoreDifference ?? 0)) : null,
      }
    }
    group[scope] = { pairs: data.length, compared: compared.length, top20: quality('top20'), top50: quality('top50') }
    for (const mode of ['fast', 'exact']) {
      const all = data.map(pair => pair[mode])
      const success = all.filter(a => a.ok)
      const direct = success.filter(a => a.mode === mode && !a.fallbackReason)
      group[scope][mode] = {
        attempts: all.length, errors: all.length - success.length, fallbacks: success.length - direct.length,
        errorRate: 1 - success.length / all.length, fallbackRate: (success.length - direct.length) / all.length,
        localMs: percentiles(success.map(row => row.localMs)), directLocalMs: percentiles(direct.map(row => row.localMs)),
        wallMs: percentiles(success.map(row => row.wallMs)), encodeMs: percentiles(success.map(row => row.encodeMs)),
        scanMs: percentiles(success.map(row => row.scanMs)), paintMs: percentiles(success.map(row => row.paintMs)),
      }
    }
  }
  return group
}

export function validateFixture(b, service) {
  assert.equal(b.synthetic, true, 'Requires an explicitly synthetic fixture')
  assert.ok(b.spaceId && b.libraryUuid && b.docCount && b.dimension && b.count)
  assert.ok(Number.isSafeInteger(b.port) && b.port >= 1024 && b.port <= 65535)
  const setting = key => service.match(new RegExp('^' + key + '\\s*=\\s*"([^"]+)"\\s*$', 'm'))?.[1]
  assert.equal(setting('type'), 'embedding')
  assert.equal(setting('protocol'), 'openai-compatible')
  assert.equal(setting('base_url'), 'http://127.0.0.1:' + b.port + '/v1')
  assert.equal(setting('key_env'), 'SK_VECTOR_TEST_KEY')
  assert.ok(b.queries.length > 0 && b.scopes.length > 0)
  assert.equal(new Set(b.queries.map(q => q.text)).size, b.queries.length)
  assert.equal(new Set(b.scopes.map(s => s.name)).size, b.scopes.length)
  for (const q of b.queries) {
    assert.match(q.text, /^q\d+$/)
    assert.equal(q.vector.length, b.dimension)
    assert.ok(q.vector.every(Number.isFinite) && q.vector.some(Boolean))
  }
  for (const s of b.scopes) {
    assert.ok(s.startDocId >= 1 && s.endDocId <= b.docCount && s.endDocId >= s.startDocId)
    assert.ok(Object.keys(s.filters).every(key => key === 'pubTo'))
  }
  return setting('id')
}

function encoder(b, requests) {
  const responses = new Map(b.queries.map(q => [
    q.text, Buffer.from(JSON.stringify({ data: [{ index: 0, embedding: q.vector }] })),
  ]))
  return createServer(async (req, res) => {
    const started = performance.now()
    const event = { receivedAt: Date.now(), valid: false }
    requests.push(event)
    try {
      assert.equal(req.method, 'POST')
      assert.equal(req.url, '/v1/embeddings')
      const parts = []
      for await (const part of req) parts.push(part)
      const { input } = JSON.parse(Buffer.concat(parts))
      assert.ok(Array.isArray(input) && input.length === 1 && responses.has(input[0]))
      const payload = responses.get(input[0])
      Object.assign(event, { valid: true, query: input[0], responseMs: ms(performance.now() - started) })
      res.writeHead(200, { 'Content-Type': 'application/json', 'Content-Length': payload.length })
      res.end(payload)
    } catch {
      res.writeHead(400)
      res.end()
    }
  })
}

async function start(host, fixture, output, b) {
  process.env.NO_PROXY = process.env.no_proxy = '127.0.0.1,localhost'
  const probe = socketServer()
  probe.listen(0, '127.0.0.1')
  await once(probe, 'listening')
  const port = probe.address().port
  await new Promise(resolve => probe.close(resolve))
  const env = {
    ...process.env, SK_ELECTRON_TEST: '1', SK_ELECTRON_TEST_PORT: String(port),
    SK_ELECTRON_TEST_ROOT: fixture, SK_ELECTRON_USER_DATA: join(output, 'user'),
    SK_RUNTIME_DIR: join(fixture, 'runtime'), SK_ELECTRON_DEMO: '0',
    SK_ZOTERO_BRIDGE_DIR: join(output, 'bridge'), SK_VECTOR_TEST_KEY: 'synthetic-loopback-only',
    NO_PROXY: '127.0.0.1,localhost', no_proxy: '127.0.0.1,localhost', PYTHONUTF8: '1',
  }
  delete env.ELECTRON_RUN_AS_NODE
  delete env.SK_STARTUP_LIBRARY
  delete env.SK_PYTHON
  delete env.SK_REPOSITORY_ROOT
  if (host.source) env.SK_REPOSITORY_ROOT = root
  host.child = spawn(host.exe, [...(host.source ? [host.source] : []), '--library', join(fixture, 'library')], {
    cwd: web, env, windowsHide: true, stdio: 'ignore',
  })
  let failure
  host.child.once('error', err => { failure = err })
  let page
  for (let i = 0; i < 240 && !page; i++) {
    if (failure) throw failure
    assert.equal(host.child.exitCode, null, 'Electron exited before the test could start')
    if (!host.browser) {
      host.browser = await chromium.connectOverCDP('http://127.0.0.1:' + port, { timeout: 1000 }).catch(() => null)
    }
    page = host.browser?.contexts().flatMap(c => c.pages()).find(p => p.url().startsWith('app://renderer/index.html'))
    if (!page) await delay(100)
  }
  assert.ok(page, 'Missing real Electron renderer')
  host.page = page
  page.setDefaultTimeout(30000)
  await page.setViewportSize({ width: 1366, height: 768 })
  await page.getByText('Electron 已连接', { exact: true }).waitFor({ timeout: 30000 })
  await page.locator('tr[data-row-id]').first().waitFor({ timeout: 60000 })
  const snapshot = await page.evaluate(() => window.shiliao.libraries.snapshot())
  assert.equal(snapshot.libraryUuid, b.libraryUuid)
  assert.equal(snapshot.counts.documents, b.docCount)
  assert.equal(snapshot.mode, 'ready')
  await page.getByRole('tab', { name: '向量检索' }).click()
  await page.getByRole('button', { name: '按片段', exact: true }).click()
  await page.evaluate(() => document.fonts.ready.then(() => undefined))
  return page
}

async function shutdown({ child, page, browser }) {
  if (page && !page.isClosed()) await page.evaluate(() => window.shiliao.host.quitForTest()).catch(() => {})
  await browser?.close().catch(() => {})
  if (child && child.exitCode === null) {
    await Promise.race([once(child, 'exit').catch(() => {}), delay(5000, null, { ref: false })])
    if (child.exitCode === null) child.kill()
  }
}

// Only read the production store to observe the completed request and scope.
// All query input, mode and submit actions travel through the real controls.
async function selectScope(page, scope, b, serviceId) {
  const started = performance.now()
  const toggle = page.getByRole('button', { name: '调整筛选', exact: true })
  await toggle.click()
  const end = page.getByLabel('出版年止', { exact: true })
  const target = String(scope.filters.pubTo ?? '')
  if (await end.inputValue() !== target) await end.fill(target)
  await toggle.click()
  await page.waitForFunction(({ target, expected }) => {
    const s = document.querySelector('#app').__vue_app__.config.globalProperties.$pinia._s.get('vectorSearch')
    if (!s.statusLoading && s.error) throw new Error('Scope check failed: ' + JSON.stringify(s.error))
    if (s.statusLoading || s.filters.pubTo !== target || s.status?.coverage?.totalDocs !== expected) return false
    return s.canSubmit && s.supplementReady
  }, { target, expected: scope.endDocId - scope.startDocId + 1 }, { timeout: 180000, polling: 100 }).catch(async error => {
    const state = await page.evaluate(() => {
      const s = document.querySelector('#app').__vue_app__.config.globalProperties.$pinia._s.get('vectorSearch')
      return { progress: s.statusProgress, loading: s.statusLoading, state: s.status?.state,
        docs: s.coverage?.totalDocs, error: s.error?.code, ready: s.supplementReady, canSubmit: s.canSubmit }
    })
    throw new Error(error.message + ' ' + JSON.stringify(state))
  })
  const ready = await page.evaluate(() => {
    const s = document.querySelector('#app').__vue_app__.config.globalProperties.$pinia._s.get('vectorSearch')
    return {
      rankBy: s.rankBy, retrieval: s.retrieval, limit: s.limit, rerank: s.wantsRerank, scopeIds: s.scopeIds,
      space: s.status.spaceId, uuid: s.status.libraryUuid, service: s.status.service?.serviceId,
      dimension: s.status.dimension, docs: s.coverage.totalDocs, vectors: s.coverage.vectorUnits,
      allVectors: s.coverage.libraryVectorUnits,
    }
  })
  assert.equal(ready.rankBy, 'passage')
  assert.equal(ready.retrieval, 'vector')
  assert.equal(ready.limit, 20)
  assert.equal(ready.rerank, false)
  assert.equal(ready.scopeIds, null)
  assert.equal(ready.space, b.spaceId)
  assert.equal(ready.uuid, b.libraryUuid)
  assert.equal(ready.service, serviceId)
  assert.equal(ready.dimension, b.dimension)
  assert.equal(ready.vectors, ready.docs * b.count / b.docCount)
  return { ...ready, setupMs: ms(performance.now() - started) }
}

// Runs in the actual renderer, using its monotonic clock so CDP round trips,
// controller scheduling, and reading ranks 21–50 stay outside the timed region.
async function screenQuery({ text, mode }) {
  const s = document.querySelector('#app').__vue_app__.config.globalProperties.$pinia._s.get('vectorSearch')
  const workspace = document.querySelector('[data-testid="vector-search-workspace"]')
  const submit = workspace.querySelector('button.vector-submit')
  const input = workspace.querySelector('input[aria-label="向量检索问题"]')
  // Keep the benchmark on the visible controls, with the default compact layout at submit.
  const toggle = workspace.querySelector('[data-testid="vector-options-toggle"]')
  const folded = toggle?.getAttribute('aria-expanded') === 'false'
  if (folded) {
    toggle.click()
    await Promise.resolve()
  }
  const choice = Array.from(workspace.querySelectorAll('[aria-label="向量检索方式"] button'))
    .find(el => el.textContent.trim() === (mode === 'fast' ? '快速' : '精确'))
  choice.click()
  if (folded) toggle.click()
  input.value = text
  input.dispatchEvent(new Event('input', { bubbles: true }))
  await Promise.resolve()
  if (s.searchMode !== mode || s.queryDraft !== text || s.searching || submit.disabled || s.wantsRerank ||
      s.retrieval !== 'vector' || s.limit !== 20 || s.rankBy !== 'passage' || s.statusLoading) {
    throw new Error('Query controls did not settle')
  }
  if (document.visibilityState !== 'visible') throw new Error('Renderer hidden before timed query')
  const previous = s.lastResult?.queryId
  const frame = () => new Promise(resolve => requestAnimationFrame(resolve))
  const begin = performance.now()
  submit.click()
  if (!s.searching) throw new Error('Form did not initiate a real search')
  const completed = await new Promise(resolve => {
    const check = () => {
      if (s.searching) return
      observer.disconnect()
      clearTimeout(timeout)
      resolve(performance.now())
    }
    const observer = new MutationObserver(check)
    const timeout = setTimeout(() => { observer.disconnect(); resolve(null) }, 48000)
    observer.observe(submit, { attributes: true })
    check()
  })
  if (completed === null) throw new Error('No terminal renderer event after the application timeout')
  const result = s.lastResult
  if (s.error || !result || result.queryId === previous) {
    return { ok: false, error: s.error?.code ?? 'no_new_result', wallMs: completed - begin }
  }
  await frame()
  await frame()
  const dom = Array.from(workspace.querySelectorAll('[data-vector-row]'))
  const usable = dom.length === 20 && dom.every((element, i) =>
    element.dataset.vectorRow === result.rows[i]?.hitId && element.getBoundingClientRect().height > 0 &&
    element.tabIndex === 0 && element.querySelector('button[title^="定位至扫描"]:not([disabled])'))
  const finished = performance.now()
  const measurements = {
    wallMs: finished - begin, localMs: finished - begin - result.encodeMs,
    encodeMs: result.encodeMs, paintMs: finished - completed, scanMs: result.scanMs,
    mode: result.searchMode, requested: result.requestedMode, backend: result.indexBackend,
    fallbackReason: result.fallbackReason ?? null, scanned: result.scannedUnits,
  }
  if (!usable || document.visibilityState !== 'visible' || s.isStale || result.query !== text ||
    result.requestedMode !== mode || !result.queryId || !result.rows.length || result.reusedCache ||
    result.rerankStatus !== 'off' || result.retrieval !== 'vector') {
    return { ok: false, ...measurements, error: 'wrong_or_unusable_first_screen', displayed: dom.length }
  }
  const cached = await window.shiliao.vector.search({
    generation: result.generation, query: text, requestId: 'bench-' + crypto.randomUUID(),
    reuseQueryId: result.queryId, rankBy: 'passage', limit: 50, scope: null, filters: {},
  })
  if (!cached.ok || !cached.result.reusedCache || cached.result.stale || cached.result.queryId !== result.queryId ||
    cached.result.rows.length !== 50 || result.rows.some((row, i) =>
      row.hitId !== cached.result.rows[i].hitId || row.score !== cached.result.rows[i].score)) {
    return { ok: false, ...measurements, error: 'inconsistent_cached_prefix' }
  }
  const rows = cached.result.rows.map(row => ({
    id: row.hitId, doc: row.docId, rank: row.rank, score: row.score, members: row.passageCount,
    spans: row.bestPassage.spans.map(span => [
      span.docId, span.pageId, span.pageNo, span.pageUuid, span.textVersion, span.ranges.map(x => [x.start, x.end]),
    ]),
  }))
  return { ok: true, ...measurements, rows }
}

export function compactRows(rows, scope) {
  assert.equal(rows.length, 50)
  assert.equal(new Set(rows.map(r => r.id)).size, 50)
  return rows.map(({ doc, id, score, members, spans, rank }, index) => {
    assert.equal(rank, index + 1)
    assert.ok(Number.isFinite(score) && id && members > 0)
    assert.ok(doc >= scope.startDocId && doc <= scope.endDocId, 'Out-of-scope document')
    assert.ok(spans.length && spans.every(([did, pid, page, uuid, version, ranges]) =>
      did === doc && pid > 0 && page > 0 && uuid && version && ranges.length &&
      ranges.every(([lo, hi]) => Number.isInteger(lo) && Number.isInteger(hi) && lo >= 0 && hi > lo)),
    'Invalid location')
    return { doc, id, score, members, location: digest(JSON.stringify(spans)) }
  })
}

async function locateTop(page) {
  const first = page.locator('[data-vector-row]').first()
  const target = await page.evaluate(async () => {
    const result = document.querySelector('#app').__vue_app__.config.globalProperties.$pinia._s.get('vectorSearch').lastResult
    const row = result.rows[0]
    const span = row.bestPassage.spans[0]
    const body = await window.shiliao.reader.request('page', {
      generation: result.generation, doc_id: row.docId, page: span.pageNo, offset: 0, query: {},
    })
    if (span.pageUuid !== body.pageUuid || span.pageId !== body.pageId || span.textVersion !== body.textVersion ||
        span.documentUuid !== body.documentUuid || span.libraryUuid !== body.libraryUuid) {
      throw new Error('Stale or misdirected reader location')
    }
    const chars = Array.from(body.segments.map(part => part.text).join(''))
    const expected = span.ranges.map(r => chars.slice(r.start, r.end).join('')).join('').replace(/\s/g, '')
    return { expected, title: row.document.title, page: span.pageNo, hit: row.hitId, pageId: span.pageId }
  })
  assert.ok(target.expected.length)
  await first.press('Enter')
  try {
    // CodeMirror splits highlights on line breaks. Compare the actual selected
    // page's codepoint range, not the normalized (possibly cross-page) preview.
    await page.waitForFunction(({ title, page, expected }) => {
      const panes = Array.from(document.querySelectorAll('.reader-session[aria-busy="false"]'))
      return panes.some(el => el.offsetHeight > 0 && el.getAttribute('aria-label') === title + ' · 阅览' &&
        Number(el.querySelector('[aria-label="扫描页序号"]')?.value) === page &&
        Array.from(el.querySelectorAll('.cm-content .reader-search-hit'), mark => mark.textContent)
          .join('').replace(/\s/g, '') === expected)
    }, target, { timeout: 15000 })
  } finally {
    const close = page.getByRole('main').getByRole('button', { name: '收起工作区', exact: true })
    if (await close.isVisible()) await close.click()
  }
  return { pageId: target.pageId, hit: target.hit, chars: target.expected.length }
}

async function attempt(page, requests, scope, text, mode) {
  const start = requests.length
  const timestamp = new Date().toISOString()
  const raw = await page.evaluate(screenQuery, { text, mode })
  for (const key of ['wallMs', 'localMs', 'encodeMs', 'scanMs', 'paintMs']) {
    if (Number.isFinite(raw[key])) raw[key] = ms(raw[key])
  }
  const events = requests.slice(start)
  const sample = { ...raw, timestamp, requests: events.length, mockMs: events[0]?.responseMs }
  if (!raw.ok) return sample
  try {
    assert.ok(events.length === 1 && events[0].valid && events[0].query === text, 'Unexpected encoder requests')
    assert.ok(raw.localMs > 0 && Number.isFinite(raw.scanMs), 'Invalid timing')
    sample.rows = compactRows(raw.rows, scope)
  } catch (error) {
    Object.assign(sample, { ok: false, error: message(error) })
  }
  return sample
}

export function parseOptions(args) {
  const { values } = parseArgs({ args, options: {
    fixture: { type: 'string' }, output: { type: 'string' },
    queries: { type: 'string', default: '100' }, rounds: { type: 'string', default: '3' },
    'first-round': { type: 'string', default: '1' }, seed: { type: 'string', default: '20261227' },
    scopes: { type: 'string' }, 'max-pairs': { type: 'string' },
  } })
  assert.ok(values.fixture, 'Pass --fixture <isolated directory containing bench.json, library, runtime>')
  const integer = name => {
    const x = Number(values[name])
    assert.ok(Number.isSafeInteger(x) && x >= 1, 'Invalid --' + name)
    return x
  }
  const fixture = resolve(values.fixture)
  return {
    fixture, output: resolve(values.output ?? join(fixture, 'screen')),
    queries: integer('queries'), rounds: integer('rounds'), start: integer('first-round'),
    maxPairs: values['max-pairs'] ? integer('max-pairs') : Infinity,
    seed: values.seed, select: values.scopes?.split(',').map(k => k.trim()),
  }
}

async function loadPairs(path) {
  const data = await readFile(path, 'utf8').catch(error => {
    if (error.code === 'ENOENT') return ''
    throw error
  })
  return data.split('\n').filter(Boolean).map(s => JSON.parse(s))
}

async function hostId(host) {
  const files = host.source
    ? [
      join(host.source, '.vite/build/main.cjs'), join(host.source, '.vite/build/preload.cjs'),
      join(host.source, '.vite/renderer/main_window/index.html'),
      ...['gui/vector_service.py', 'src/vector_search.py', 'src/vector_retrieval.py',
        'src/vector_acceleration.py', 'migrations/018_vector_spaces.sql'].map(file => join(root, file)),
    ]
    : [join(dirname(host.exe), 'resources/app.asar'), join(dirname(host.exe), 'resources/sidecar/shiliao-sidecar.exe')]
  const hash = createHash('sha256')
  for (const file of files) hash.update(await readFile(file))
  return hash.digest('hex')
}

async function main(options) {
  const { fixture, output, select, queries, rounds, start: firstRound, maxPairs, seed } = options
  const b = await json(join(fixture, 'bench.json'))
  const services = join(fixture, 'runtime/models/services')
  const configs = (await readdir(services)).filter(name => name.endsWith('.toml'))
  assert.equal(configs.length, 1, 'One synthetic encoder service is required')
  const serviceId = validateFixture(b, await readFile(join(services, configs[0]), 'utf8'))
  assert.ok(queries <= b.queries.length, 'Fewer vectors in fixture than requested queries')
  const scopes = select ? select.map(key => b.scopes.find(scope => scope.name === key)) : b.scopes
  assert.ok(scopes.length && scopes.every(Boolean) && new Set(scopes).size === scopes.length, 'Invalid --scopes')
  assert.ok(process.env.SK_ELECTRON_EXECUTABLE, 'Specify SK_ELECTRON_EXECUTABLE')
  const host = {
    exe: await realpath(process.env.SK_ELECTRON_EXECUTABLE),
    source: process.env.SK_ELECTRON_TEST_APP ? await realpath(process.env.SK_ELECTRON_TEST_APP) : undefined,
  }
  const manifest = {
    version: 1, inputHash: digest(JSON.stringify(b)), buildHash: await hostId(host),
    runnerHash: digest(await readFile(here)), source: !!host.source, seed, queries,
    dimension: b.dimension, count: b.count, docCount: b.docCount, scopes: b.scopes,
    libraryUuid: b.libraryUuid, spaceId: b.spaceId, screen: [1366, 768],
  }
  await mkdir(output, { recursive: true })
  const manifestPath = join(output, 'manifest.json')
  await save(manifestPath, manifest).catch(async error => {
    if (error.code !== 'EEXIST') throw error
    assert.deepEqual(await json(manifestPath), manifest, 'Cannot resume with a different fixture, query plan, runner or build')
  })
  const series = join(output, 'pairs.jsonl')
  const pairs = await loadPairs(series)
  const complete = new Set(pairs.map(pair => pair.key))
  assert.equal(complete.size, pairs.length, 'Duplicate pair keys')
  const runId = Date.now() + '-' + randomUUID().slice(0, 8)
  const run = join(output, runId)
  await mkdir(run)
  const mockRequests = []
  const mock = encoder(b, mockRequests)
  const attempts = join(run, 'attempts.jsonl')
  const setups = join(run, 'scopes.jsonl')
  const warm = join(run, 'warmup.jsonl')
  const startup = performance.now()
  let added = 0
  let halted = false
  let hadError = false
  const stopping = () => { halted = true }
  process.on('SIGINT', stopping)
  process.on('SIGTERM', stopping)
  console.log(JSON.stringify({ runId, ...manifest, completed: complete.size }))
  try {
    mock.listen(b.port, '127.0.0.1')
    await once(mock, 'listening')
    const page = await start(host, fixture, run, b)
    const startupMs = ms(performance.now() - startup)
    const identity = await page.evaluate(async () => ({
      userAgent: navigator.userAgent, viewport: [innerWidth, innerHeight], dpi: devicePixelRatio,
      state: document.visibilityState, version: (await window.shiliao.host.bootstrap()).version,
      schema: (await window.shiliao.libraries.snapshot()).schema_version,
    }))
    assert.equal(identity.schema, 18)
    await save(join(run, 'startup.json'), { ...identity, startupMs })
    const warmed = new Set()
    outer: for (let round = firstRound; round < firstRound + rounds; round++) {
      for (const scope of scopes) {
        const todo = plan(queries, seed, scope.name, round)
          .map(task => ({ ...task, key: [scope.name, round, task.index].join('/') }))
          .filter(task => !complete.has(task.key))
        if (!todo.length) continue
        if (halted || added >= maxPairs) break outer
        const ready = await selectScope(page, scope, b, serviceId)
        await log(setups, { round, scope: scope.name, ...ready })
        console.log(JSON.stringify({ round, scope: scope.name, todo: todo.length, setupMs: ready.setupMs }))
        if (!warmed.has(scope.name)) {
          const warmup = { scope: scope.name, query: b.queries[0].text, startupMs }
          for (const mode of ['fast', 'exact']) {
            warmup[mode] = await attempt(page, mockRequests, scope, warmup.query, mode)
          }
          Object.assign(warmup, compare(warmup.exact, warmup.fast))
          await log(warm, warmup)
          const status = ['fast', 'exact'].map(mode => {
            const { rows, ...item } = warmup[mode]
            return item
          })
          console.log(JSON.stringify({ warmup: scope.name, status }))
          const located = { scope: scope.name, ok: false }
          try {
            assert.ok(warmup.exact.ok || warmup.fast.ok, 'No result to locate')
            Object.assign(located, await locateTop(page), { ok: true })
          } catch (error) {
            located.error = message(error)
            hadError = true
          }
          await log(join(run, 'reader.jsonl'), located)
          warmed.add(scope.name)
        }
        for (const task of todo) {
          if (halted || added >= maxPairs || await stat(join(output, 'STOP')).catch(() => null)) break outer
          const query = b.queries[task.index].text
          const pair = { key: task.key, query, round, scope: scope.name, runId, order: task.modes }
          for (const mode of task.modes) {
            const sample = await attempt(page, mockRequests, scope, query, mode)
            await log(attempts, { key: task.key, query, requested: mode, ...sample })
            const { rows, ...record } = sample
            pair[mode] = record
            if (!sample.ok) console.warn(JSON.stringify({ failure: task.key, requested: mode, ...record }))
            pair[mode].rows = rows
          }
          Object.assign(pair, compare(pair.exact, pair.fast))
          delete pair.exact.rows
          delete pair.fast.rows
          await log(series, pair)
          pairs.push(pair)
          complete.add(task.key)
          added++
          if (added === 1 || added % 10 === 0) {
            console.log(JSON.stringify({ added, completed: pairs.length, key: task.key,
              fast: pair.fast.localMs, exact: pair.exact.localMs, matched: pair.top50?.ordered ?? false }))
          }
        }
      }
    }
  } catch (error) {
    hadError = true
    await log(join(run, 'errors.jsonl'), { error: message(error) })
    throw error
  } finally {
    await shutdown(host)
    mock.closeAllConnections()
    mock.close()
    process.off('SIGINT', stopping)
    process.off('SIGTERM', stopping)
    const summary = {
      runId, added, completed: pairs.length, requests: mockRequests.length,
      invalidRequests: mockRequests.filter(x => !x.valid).length, interrupted: halted,
      summaries: summarize(pairs),
    }
    await save(join(run, 'summary.json'), summary)
    console.log(JSON.stringify(summary))
    if (hadError || summary.invalidRequests || pairs.some(pair => !pair.comparable || !pair.top50.ordered ||
      pair.top50.sourceDifferences || pair.top50.countDifferences || pair.fast.mode !== 'fast')) process.exitCode = 2
  }
}

if (process.argv[1] && resolve(process.argv[1]) === here) {
  main(parseOptions(process.argv.slice(2))).catch(error => {
    console.error(message(error))
    process.exitCode = 1
  })
}
