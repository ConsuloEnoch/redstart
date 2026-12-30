import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { JSDOM } from 'jsdom'
import { scanSource } from './rules.mjs'
import { check, compare, prune, serialize } from './check.mjs'
import { writeReport } from './report.mjs'

const controls = body => scanSource('src/components/Demo.vue', '<template>' + body + '</template>')
const ids = rows => rows.map(row => row.rule).sort()
const legacy = controls('<button type="button">保存</button>')[0]
const old = { version: 1, entries: { [legacy.file + '|native']: [legacy.id] } }

test('native controls and public components differ, including nested templates and comments', () => {
  assert.deepEqual(ids(controls('<!-- <button> --><Button>保存</Button><Input /><Select />')), [])
  assert.deepEqual(ids(controls('<div><template v-if="x"><input/><select/><table/></template></div>')),
    ['native', 'native', 'native'])
  assert.deepEqual(scanSource('src/components/ui/input/Input.vue', '<template><input /></template>'), [])
  assert.deepEqual(ids(controls('<Button size="icon" title="查看"><Eye/></Button>')), ['icon'])
  assert.deepEqual(ids(controls('<TooltipTrigger><Button size="icon" :aria-label="title"><Eye/></Button></TooltipTrigger>')), [])
})

test('static and bound classes detect variants, arbitrary spacing, palette and height overrides', () => {
  assert.deepEqual(ids(controls('<Button class="h-7 pt-1 gap-3 px-[12px] hover:text-red-600 bg-[#fff]" />')),
    ['color', 'color', 'size', 'space', 'space', 'space'])
  assert.deepEqual(ids(controls('<div :class="{ \'focus:hover:bg-sky-600\': x, \'px-1.5\': y }" />')), ['color', 'space'])
  assert.deepEqual(ids(controls('<div class="sm:grid-cols-2 lg:grid-cols-4"></div>')), ['layout', 'layout'])
  assert.deepEqual(ids(controls('<Input class="h-8 gap-2 px-2 text-muted-foreground border-input @lg:grid-cols-2" />')), [])
  assert.deepEqual(ids(scanSource('src/tone.ts', "export const tone = { warn: 'bg-amber-50 gap-1' }")), ['color', 'space'])
})

test('PostCSS checks declarations, inline styles, duplicates and selectors within their media scope', () => {
  const css = '/* #123 */ .surface button {color:rgb(1 2 3); margin:0 4px !important;} .a{} .a{} @media(min-width:1px){.a{}}'
  assert.deepEqual(ids(scanSource('src/t.css', css)), ['color', 'duplicate', 'global', 'important', 'space'])
  assert.deepEqual(ids(controls('<div style="padding:12px; color:#abcd"/>')), ['color', 'space'])
  assert.deepEqual(ids(controls('<div :style="{backgroundColor: \'#123\', paddingTop:\'4px\'}"/>')), ['color', 'space'])
  assert.deepEqual(ids(scanSource('src/theme.css', ':root {--primary:#123} .x {color:#123}')), ['color'])
  assert.deepEqual(ids(scanSource('src/a.css', '.a{padding:8px 1rem; gap:var(--gap); color:var(--foreground);width:13px;border-width:1px}')), [])
  assert.throws(() => scanSource('src/a.css', 'button{'))
  assert.throws(() => scanSource('src/a.vue', '<template><div></template>'))
})

test('new views need a single h1 and parallel base components are rejected', () => {
  assert.deepEqual(ids(scanSource('src/views/Foo.vue', '<template><div/></template>')), ['heading'])
  assert.deepEqual(ids(scanSource('src/views/Foo.vue', '<template><h1>A</h1><h1>B</h1></template>')), ['heading'])
  assert.deepEqual(ids(scanSource('src/views/Foo.vue', '<template><h1>标题</h1></template>')), [])
  assert.deepEqual(ids(scanSource('src/components/BaseInput.vue', '<template><Input/></template>')), ['wrapper'])
})

test('fingerprints survive line movements but not replacement, copying or transfers across files', () => {
  const moved = controls('\r\n\r\n<button type="button">保存</button>')
  assert.equal(compare(moved, old)[0].state, 'known')
  assert.deepEqual(compare([...moved, ...moved], old).map(x => x.state), ['known', 'new'])
  for (const candidate of [controls('<button type="submit"/>')[0], { ...legacy, file: 'src/B.vue' }]) {
    const diff = compare([candidate], old)
    assert.deepEqual(diff.map(x => x.state), ['new', 'removed'])
    assert.throws(() => prune(diff, old))
  }
  assert.throws(() => compare([], { version: 1, entries: { 'src/views/Foo.vue|native': ['*'] } }))
})

test('missing or stale baseline blocks the gate, pruning never adds debt', () => {
  const root = mkdtempSync(join(tmpdir(), 'gui-gate-'))
  const save = (file, value) => writeFileSync(join(root, file), value)
  mkdirSync(join(root, 'src'))
  save('src/theme.css', ':root {--primary:#000;}')
  save('src/App.vue', '<template><div/></template>')
  assert.throws(() => check(root))
  save('design-baseline.json', serialize(old))
  assert.equal(check(root).ok, false)
  save('src/App.vue', '<template><button/></template>')
  assert.equal(check(root, 'prune').ok, false)
  assert.equal(readFileSync(join(root, 'design-baseline.json'), 'utf8'), serialize(old))
  save('src/App.vue', '<template><Button/></template>')
  assert.equal(check(root, 'prune').ok, true)
  assert.equal(check(root, 'strict').ok, true)
  save('src/App.vue', '<template><button/></template>')
  assert.equal(check(root).ok, false)
  assert.throws(() => check(root, 'refresh'))
})

test('offline monitor safely renders evidence, filters by rule and keeps run summaries', () => {
  const dir = mkdtempSync(join(tmpdir(), 'gui-report-'))
  const result = {
    ok: false, mode: 'check', files: 2, counts: { new: 2, removed: 0, known: 0 },
    rows: [{ ...legacy, state: 'new', evidence: '</script><img src=x>' }, { ...legacy, rule: 'space', state: 'new' }],
  }
  writeReport(dir, result)
  const path = writeReport(dir, result)
  const dom = new JSDOM(readFileSync(path, 'utf8'), { runScripts: 'dangerously' })
  const doc = dom.window.document
  assert.equal(doc.querySelectorAll('#runs tr').length, 2)
  assert.equal(doc.querySelectorAll('#rows tr').length, 2)
  assert.equal(doc.querySelector('img'), null)
  doc.querySelector('#rule').value = 'space'
  doc.querySelector('#rule').dispatchEvent(new dom.window.Event('input', { bubbles: true }))
  assert.equal(doc.querySelectorAll('#rows tr').length, 1)
  dom.window.close()
})
