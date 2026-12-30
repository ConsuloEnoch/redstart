import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { rules } from './rules.mjs'

// Local, offline output only. Neither project sources nor collected strings are HTML.
export function writeReport(dir, result) {
  mkdirSync(dir, { recursive: true })
  const historyPath = join(dir, 'history.json')
  const recent = existsSync(historyPath) ? JSON.parse(readFileSync(historyPath, 'utf8')) : []
  const { rows, ...summary } = result
  const time = new Date().toISOString()
  const totals = Object.fromEntries(Object.keys(rules).map(id =>
    [id, rows.filter(r => r.rule === id && r.state !== 'removed').length]))
  const history = [{ time, ...summary, totals }, ...recent].slice(0, 50)
  const data = { ...result, time, rules, history }
  writeFileSync(historyPath, JSON.stringify(history, null, 2) + '\n')
  return render(dir, data)
}

export function render(dir, data) {
  for (const key of ['browser', 'browser-strict']) {
    const path = join(dir, key + '.json')
    if (existsSync(path)) data[key] = JSON.parse(readFileSync(path, 'utf8'))
  }
  writeFileSync(join(dir, 'latest.json'), JSON.stringify(data, null, 2) + '\n')
  const report = join(dir, 'index.html')
  writeFileSync(report, html.replace('/*DATA*/', () => JSON.stringify(data).replaceAll('<', '\\u003c')))
  return report
}

const html = `<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>水渠 · 界面检查</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f8fafc;color:#0f172a;font:14px/24px "Microsoft YaHei UI",sans-serif}
main{max-width:1280px;margin:auto;padding:24px}h1{font-size:24px;line-height:32px;margin:0}p{color:#475569;margin:8px 0 16px}
header,form{display:flex;align-items:center;gap:16px;flex-wrap:wrap}form{margin:24px 0 16px}
label{display:grid;gap:8px}input,select{height:40px;padding:0 8px;background:white;border:1px solid #64748b;color:inherit;font:inherit;border-radius:8px}
label:last-child{flex:auto;min-width:0}input{min-width:0}details{margin-top:16px}summary{cursor:pointer;color:#1d4ed8}
section{background:white;overflow:auto;border:1px solid #e2e8f0;border-radius:8px;max-height:60vh}table{width:100%;border-collapse:collapse;text-align:left;font-variant-numeric:tabular-nums}
td,th{border-bottom:1px solid #e2e8f0;padding:8px 16px;height:48px}th{background:#f1f5f9;position:sticky;top:0}
td:first-child{white-space:nowrap}td{overflow-wrap:anywhere}td:nth-child(3){min-width:192px}td:last-child{min-width:232px}
.new,.error{color:#b91c1c}.removed{color:#1d4ed8}.pass{color:#166534}strong{font-weight:600}
</style>
<main><header><h1>界面检查</h1><strong id="result"></strong></header>
<p id="meta"></p><div id="counts"></div>
<p id="browser"></p><p id="strict"></p>
<details id="visual" hidden><summary>页面实测与未达标项目</summary>
<p><a href="browser/index.html">查看浏览器截图和检查详情</a></p>
<section><table><thead><tr><th>问题</th><th>视口</th><th>场景</th><th>实测结果</th></tr></thead><tbody id="observations"></tbody></table></section></details>
<details><summary>最近 50 次静态检查</summary><section><table><thead><tr><th>本地时间</th><th>模式</th><th>文件</th><th>新增</th><th>存量</th><th>已消失</th><th>结果</th></tr></thead><tbody id="runs"></tbody></table></section></details>
<form onsubmit="return false">
<label>状态<select id="state"><option value="">全部</option><option value="new">新增</option><option value="known">存量</option><option value="removed">已消失</option></select></label>
<label>设计规则<select id="rule"><option value="">全部规则</option></select></label>
<label>筛选文件或内容<input id="filter" type="search" placeholder="例如 VectorSearchWorkspace"></label>
</form>
<p id="total" role="status"></p>
<section tabindex="0" aria-label="静态检查结果"><table><thead><tr><th>状态</th><th>规则</th><th>位置</th><th>命中内容</th></tr></thead><tbody id="rows"></tbody></table></section>
<p>存量是首次盘点中仍存在的匹配项，可能包含已批准的局部例外。数量按匹配次数统计，具体问题与验收结论见项目 QA 清单。</p>
</main><script>
const data=/*DATA*/
const el=id=>document.getElementById(id)
const names={new:'新增',known:'存量',removed:'已消失'}
const modes={check:'增量',prune:'收紧',strict:'全量'}
const date=str=>new Date(str).toLocaleString('zh-CN',{hour12:false})
function append(target,values,status){
 const tr=document.createElement('tr')
 for(const value of values) tr.insertCell().textContent=value
 tr.cells[0].className=status||''
 el(target).append(tr)
}
el('result').textContent=modes[data.mode]+(data.ok?'检查通过':'检查未通过')
el('result').className=data.ok?'pass':'error'
el('meta').textContent=date(data.time)+'  ·  '+data.files+' 个源码文件  ·  静态扫描记录，人工验收单独记录'
const b=data.browser
if(b && b.sourceHash && b.sourceHash===data.sourceHash){
 el('visual').hidden=false
 el('browser').textContent=date(b.time)+'  ·  浏览器增量检查'+(b.filtered?'（选跑）':'')+' '+b.passed+'/'+b.total+' 项通过，'+b.projects+' 个视口，'+b.observations.length+' 处观测未达标'
 el('browser').className=b.observations.length||b.status!=='passed'?'error':'pass'
 for(const r of b.observations) append('observations',[r.issue,r.project,r.title,r.detail],'new')
}else{
 el('browser').textContent=b?'上次浏览器结果与当前扫描源码不匹配，请重新运行 design:verify。':'尚无页面实测记录。'
}
const full=data['browser-strict']
if(full && full.sourceHash===data.sourceHash){
 const link=document.createElement('a')
 link.href='browser-strict/index.html'
 link.textContent='查看严格检查证据'
 el('strict').textContent=date(full.time)+'  ·  正式页面标准'+(full.filtered?'（选跑）':'')+' '+full.passed+'/'+full.total+' 项通过　'
 el('strict').className=full.status==='passed'?'pass':'error'
 el('strict').append(link)
}
el('counts').textContent=Object.entries(names).map(([id,name])=>name+' '+data.counts[id]).join('　/　')
for(const h of data.history) append('runs',[date(h.time),modes[h.mode],h.files,h.counts.new,h.counts.known,h.counts.removed,h.ok?'通过':'未通过'])
for(const [id,label] of Object.entries(data.rules)) el('rule').add(new Option(id+' · '+data.history[0].totals[id],id))
const priority={new:0,removed:1,known:2}
data.rows.sort((a,b)=>priority[a.state]-priority[b.state]||a.file.localeCompare(b.file)||a.line-b.line)
function draw(){
 const term=el('filter').value.trim().toLowerCase()
 const rows=data.rows.filter(r=>(!el('rule').value||el('rule').value===r.rule)&&(!el('state').value||el('state').value===r.state)&&
  (r.file+' '+r.evidence+' '+data.rules[r.rule]).toLowerCase().includes(term))
 el('total').textContent=rows.length+' 项　'+(data.rules[el('rule').value]||'按文件和行号定位，新增项优先')
 el('rows').replaceChildren()
 for(const r of rows) append('rows',[names[r.state],r.rule,r.file+(r.line?':'+r.line:''),r.evidence],r.state)
}
document.querySelector('form').addEventListener('input',draw)
draw()
</script></html>`
