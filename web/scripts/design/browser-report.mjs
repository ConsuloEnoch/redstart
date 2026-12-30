import { readFileSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { render } from './report.mjs'

// The browser suite follows the guarded production build. Keep the observed
// defects separate from the result of the incremental regression check.
export default class BrowserReport {
  dir = resolve('../.tmp/gui-design')
  latest = () => JSON.parse(readFileSync(join(this.dir, 'latest.json'), 'utf8'))
  observations = []
  projects = new Set()
  passed = 0

  onBegin(config, suite) {
    this.sourceHash = this.latest().sourceHash
    this.strict = config.metadata.strictDesign
    this.total = suite.allTests().length
    this.filtered = Boolean(config.shard || config.grepInverse || config.grep?.source !== '.*' ||
      config.projects.length < 8 || process.argv.includes('--last-failed'))
  }

  onTestEnd(test, result) {
    const project = test.parent.project().name
    this.projects.add(project)
    if (result.status === 'passed') this.passed++
    for (const item of result.annotations ?? test.annotations) {
      if (!item.type.startsWith('GUI-')) continue
      this.observations.push({ project, title: test.title, issue: item.type, detail: item.description })
    }
    if (result.status !== 'passed') {
      this.observations.push({ project, title: test.title, issue: '用例未通过', detail: result.status })
    }
  }

  onEnd({ status }) {
    const record = {
      time: new Date().toISOString(), sourceHash: this.sourceHash, status, strict: this.strict, filtered: this.filtered,
      passed: this.passed, total: this.total, projects: this.projects.size, observations: this.observations,
    }
    writeFileSync(join(this.dir, this.strict ? 'browser-strict.json' : 'browser.json'), JSON.stringify(record, null, 2) + '\n')
    console.log('GUI 页面实测 · ' + record.projects + ' 个视口，' + record.passed + '/' + record.total + ' 项通过')
    for (const [id, items] of Object.entries(Object.groupBy(this.observations, row => row.issue))) {
      console.log('未达标 · ' + id + ' · ' + items.length + ' 次 · ' + items[0].detail)
    }
    console.log('检查报告 · ' + render(this.dir, this.latest()))
  }
}
