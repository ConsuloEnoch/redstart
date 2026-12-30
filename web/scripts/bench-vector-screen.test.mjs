import assert from 'node:assert/strict'
import test from 'node:test'
import { compactRows, compare, parseOptions, percentiles, plan, summarize, validateFixture } from './bench-vector-screen.mjs'

test('balanced, seeded, paired orders cover every query without replacement', () => {
  const first = plan(100, '20261227', '1%', 1)
  assert.deepEqual(first, plan(100, '20261227', '1%', 1))
  assert.notDeepEqual(first, plan(100, '20261227', '1%', 2))
  assert.equal(new Set(first.map(x => x.index)).size, 100)
  assert.equal(first.filter(x => x.modes[0] === 'fast').length, 50)
  assert.ok(first.every(x => new Set(x.modes).size === 2))
})

test('rejects remote model configurations and unknown data', () => {
  const fixture = { synthetic: true, port: 48178, libraryUuid: 's', spaceId: 'x',
    dimension: 2, docCount: 1, count: 60, queries: [{ text: 'q000', vector: [1, 0] }],
    scopes: [{ name: 'all', startDocId: 1, endDocId: 1, filters: {} }] }
  const service = 'type="embedding"\nprotocol="openai-compatible"\nid="e"\nkey_env="SK_VECTOR_TEST_KEY"\nbase_url="http://127.0.0.1:48178/v1"\n'
  assert.equal(validateFixture(fixture, service), 'e')
  assert.throws(() => validateFixture(fixture, service.replace('127.0.0.1', 'example.invalid')))
  assert.throws(() => validateFixture({ ...fixture, synthetic: false }, service))
  assert.throws(() => validateFixture({ ...fixture, dimension: 3 }, service))
  assert.throws(() => parseOptions(['--fixture', 'example', '--rounds', '-1']))
})

test('source identity, ranks 20/50, duplicates and out-of-scope rows are checked separately', () => {
  const raw = Array.from({ length: 50 }, (_, i) => ({
    doc: 7, id: 'chunk:' + i, rank: i + 1, score: 1 / (1 + i), members: 1,
    spans: [[7, 101, 1, 'page-1', 'version-1', [[i, i + 1]]]],
  }))
  const bounds = { startDocId: 1, endDocId: 7 }
  const exact = { ok: true, rows: compactRows(raw, bounds) }
  const fast = structuredClone(exact)
  fast.rows[21].location = 'changed'
  ;[fast.rows[22], fast.rows[23]] = [fast.rows[23], fast.rows[22]]
  const result = compare(exact, fast)
  assert.equal(result.top20.ordered, true)
  assert.equal(result.top50.ordered, false)
  assert.equal(result.top50.sourceDifferences, 1)
  assert.equal(result.top50.recall, 1)
  assert.throws(() => compactRows(raw, { ...bounds, endDocId: 6 }))
  assert.throws(() => compactRows([...raw.slice(0, 49), raw[0]], bounds))
})

test('nearest rank percentiles and failed/fallback comparisons keep all attempts in denominators', () => {
  assert.equal(percentiles(Array.from({ length: 100 }, (_, i) => i + 1)).p95, 95)
  const exact = { ok: true, mode: 'exact', localMs: 50 }
  const summary = summarize([
    { scope: 'all', comparable: false, exact, fast: { ok: false } },
    { scope: 'all', comparable: false, exact: { ok: false }, fast: { ...exact, fallbackReason: 'missing' } },
  ]).all
  assert.equal(summary.fast.errorRate, .5)
  assert.equal(summary.fast.fallbackRate, .5)
  assert.equal(summary.fast.directLocalMs, null)
  assert.equal(summary.compared, 0)
})
