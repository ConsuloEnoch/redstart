import { readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { createHash } from 'node:crypto'
import { join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { rules, scanSource } from './rules.mjs'
import { writeReport } from './report.mjs'

const web = fileURLToPath(new URL('../../', import.meta.url))
const baselineName = 'design-baseline.json'

export function scanTree(root) {
  const files = readdirSync(join(root, 'src'), { recursive: true })
    .map(file => 'src/' + file.replaceAll('\\', '/'))
    .filter(file => /\.(?:vue|css|ts)$/.test(file) && !/\.(?:spec|test|d)\.ts$/.test(file))
    .filter(file => !file.startsWith('src/reference/') && file !== 'src/pdf-text-layer.css')
    .sort()
  if (!files.includes('src/App.vue') || !files.includes('src/theme.css')) throw Error('设计检查缺少应用入口或主题')
  const hash = createHash('sha256')
  const findings = files.flatMap(file => {
    const source = readFileSync(join(root, file), 'utf8').replaceAll('\r\n', '\n')
    hash.update(file).update('\0').update(source).update('\0')
    return scanSource(file, source)
  })
  return { files, findings, sourceHash: hash.digest('hex') }
}

// One allowance per occurrence, scoped to both file and rule. Never match by line number
// or let removing a violation in one component pay for a new one elsewhere.
const keyFor = ({ file, rule }) => file + '|' + rule
export function compare(findings, baseline) {
  if (baseline?.version !== 1 || !baseline.entries || Array.isArray(baseline.entries) ||
      typeof baseline.entries !== 'object') throw Error('设计基线缺失或格式不符')
  const pending = new Map()
  for (const [key, ids] of Object.entries(baseline.entries)) {
    const [file, rule, extra] = key.split('|')
    if (!file.startsWith('src/') || !Object.hasOwn(rules, rule) || extra !== undefined ||
        !Array.isArray(ids) || !ids.every(id => typeof id === 'string' && /^[a-f0-9]{20}$/.test(id))) {
      throw Error('无效的设计基线条目 ' + key)
    }
    pending.set(key, ids.slice())
  }
  const rows = findings.map(f => {
    const ids = pending.get(keyFor(f))
    const match = ids?.indexOf(f.id) ?? -1
    if (match !== -1) ids.splice(match, 1)
    return { ...f, state: match === -1 ? 'new' : 'known' }
  })
  for (const [key, ids] of pending) {
    const [file, rule] = key.split('|')
    for (const id of ids) rows.push({ file, rule, id, state: 'removed', line: 0, evidence: '基线中的原命中已消失' })
  }
  return rows
}

export function prune(rows, baseline) {
  if (rows.some(row => row.state === 'new')) throw Error('有新增命中，禁止更新基线')
  const entries = {}
  for (const row of rows) {
    if (row.state === 'known') (entries[keyFor(row)] ??= []).push(row.id)
  }
  const candidate = { ...baseline, entries }
  if (compare(rows.filter(row => row.state === 'known'), baseline).some(row => row.state === 'new')) {
    throw Error('禁止扩大基线')
  }
  return candidate
}

export function serialize(baseline) {
  const lines = Object.keys(baseline.entries).sort().map(key =>
    '    ' + JSON.stringify(key) + ': ' + JSON.stringify(baseline.entries[key].slice().sort()))
  return '{\n  "version": 1,\n  "entries": {' + (lines.length ? '\n' + lines.join(',\n') + '\n  ' : '') + '}\n}\n'
}

export function check(root, mode = 'check') {
  if (!['check', 'strict', 'prune'].includes(mode)) throw Error('未知的设计检查参数 ' + mode)
  const { files, findings, sourceHash } = scanTree(root)
  const path = join(root, baselineName)
  const baseline = JSON.parse(readFileSync(path, 'utf8'))
  let rows = compare(findings, baseline)
  if (mode === 'prune' && !rows.some(row => row.state === 'new')) {
    const reduced = prune(rows, baseline)
    writeFileSync(path, serialize(reduced))
    rows = compare(findings, reduced)
  }
  const counts = { new: 0, known: 0, removed: 0 }
  for (const row of rows) counts[row.state]++
  const ok = !counts.new && !counts.removed && (mode !== 'strict' || !counts.known)
  return { mode, ok, files: files.length, counts, rows, sourceHash }
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  try {
    if (process.argv.length > 3) throw Error('只接受 --strict 或 --prune')
    const result = check(web, process.argv[2]?.replace(/^--/, ''))
    const { counts, files, rows, ok, mode } = result
    const path = writeReport(join(web, '..', '.tmp', 'gui-design'), result)
    console.log('GUI · ' + files + ' 个文件，新增 ' + counts.new + '，存量 ' + counts.known + '，已消失 ' + counts.removed)
    console.log(Object.entries(rules).map(([id]) => id + ' ' + rows.filter(r => r.rule === id && r.state !== 'removed').length).join(' · '))
    const blocked = rows.filter(r => r.state !== 'known' || mode === 'strict')
    for (const row of blocked.slice(0, 20)) {
      console.error(row.file + (row.line ? ':' + row.line : ''), '[' + row.rule + ']', row.evidence, '·', rules[row.rule])
    }
    if (counts.removed) console.log('确认旧命中已清除后运行 npm run design:prune，只能收紧基线。')
    const name = { strict: '全量静态检查', prune: '基线收紧检查', check: '增量检查' }[mode]
    console.log((ok ? '通过' : '未通过') + name, '·', path)
    if (!ok) process.exitCode = 1
  } catch (error) {
    console.error('无法完成 GUI 检查 ·', error.message)
    process.exitCode = 2
  }
}
