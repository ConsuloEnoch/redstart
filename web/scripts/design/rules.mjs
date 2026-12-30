import { createHash } from 'node:crypto'
import { parse } from 'vue/compiler-sfc'
import { NodeTypes } from '@vue/compiler-dom'
import postcss from 'postcss'
import ts from 'typescript'

export const rules = {
  native: '业务控件应使用 components/ui 中的相应组件',
  color: '使用 theme.css 中的语义颜色',
  space: '固定留白使用 8px 的整数倍',
  size: '普通或紧凑控件使用 40px 或 32px 规格',
  heading: '独立页面只设一个 h1，子页沿用父标题',
  icon: '纯图标操作需要可访问名称和 Tooltip',
  global: '避免全局控件覆盖或穿透其他组件的样式',
  duplicate: '合并同一作用域中重复的选择器',
  important: '从选择器或组件变体解决冲突，移除 !important',
  layout: '业务表单和工具栏按内容容器宽度换列',
  wrapper: '复用 components/ui，不新增平行基础控件',
}

const native = /^(button|input|select|textarea|table|dialog|details|progress)$/
const controls = /^(Button|Input|SelectTrigger)$/
const palette = /^(?:bg|text|border(?:-[trblxyse])?|ring(?:-offset)?|outline|fill|stroke|shadow|decoration|divide|from|via|to|placeholder|accent|caret)-(?:black|white|(?:slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-\d+)(?:\/.+)?$/
const color = /#[\da-f]{3,4}(?:[\da-f]{3,4})?\b|\b(?:rgba?|hsla?|hwb|oklch|oklab|lab|lch|color)\(/i
const colorKeyword = /\b(?:black|white|blue|red|green|yellow|gray|grey|orange|purple|pink|tomato|navy)\b/i
const spacing = /^(?:gap|(?:row|column)-gap|(?:margin|padding)(?:-(?:top|right|bottom|left|(?:block|inline)(?:-(?:start|end))?))?)$/
const viewportCols = /^(?:sm|md|lg|xl|2xl):grid-cols-/
const digest = s => createHash('sha256').update(s).digest('hex').slice(0, 20)
const clean = s => s.replace(/\s+/g, ' ').trim()
const badLength = value => {
  const match = /^(-?(?:\d+\.?\d*|\.\d+))(px|rem)$/i.exec(value)
  return match && (Number(match[1]) * (match[2] === 'rem' ? 16 : 1)) % 8 !== 0
}

function badSpace(value) {
  return postcss.list.space(value).some(v => badLength(v))
}

function literalColor(property, value) {
  const bare = value.replace(/url\([^)]*\)|var\(--[\w-]+\)/gi, '')
  return color.test(bare) ||
    (/(?:color|background|border|outline|shadow|fill|stroke|gradient)|^--/.test(property) &&
      colorKeyword.test(bare))
}

function classRule(token, tag) {
  // Keep colons inside arbitrary values and split off only variant prefixes.
  const name = token.replace(/^(?:(?:[^\s:[\]]+|\[[^\]]+\]):)+/, '').replace(/^!|!$/g, '')
  if (viewportCols.test(token)) return 'layout'
  if (palette.test(name) || (name.includes('[') && color.test(name))) return 'color'
  if (/(?:^|:)!|!$/.test(token)) return 'important'
  const gap = /^-?(?:[mp][xytrblse]?|gap(?:-[xy])?|space-[xy])-(.+)$/.exec(name)?.[1]
  if (gap && (gap === 'px' || Number(gap) % 2 || (gap.startsWith('[') &&
    badSpace(gap.slice(1, -1).replaceAll('_', ' '))))) return 'space'
  if (controls.test(tag) && /^(?:h|size)-(?:\d+(?:\.\d+)?|\[\d+px\])$/.test(name) &&
    !/-(?:8|10|\[(?:32|40)px\])$/.test(name)) return 'size'
}

// Read literal values only. Never evaluate a binding, script, or style as code.
function inspectScript(source, onString, onProperty) {
  const ast = ts.createSourceFile('source.ts', source, ts.ScriptTarget.Latest, false, ts.ScriptKind.TS)
  function visit(node) {
    if (ts.isStringLiteralLike(node)) {
      onString(node.text, ast.getLineAndCharacterOfPosition(node.getStart(ast)).line)
    }
    if (onProperty && ts.isPropertyAssignment(node) && ts.isStringLiteralLike(node.initializer)) {
      const key = node.name.text?.replace(/[A-Z]/g, c => '-' + c.toLowerCase())
      if (key) onProperty(key, node.initializer.text)
    }
    ts.forEachChild(node, visit)
  }
  visit(ast)
}

export function scanSource(file, source) {
  const issues = []
  const ui = file.startsWith('src/components/ui/')
  const add = (rule, line, evidence, identity = evidence) => {
    const id = digest(clean(identity))
    issues.push({ file, line, rule, id, evidence: clean(evidence).slice(0, 145) })
  }

  function checkClasses(value, line, tag) {
    for (const token of value.split(/\s+/)) {
      if (!token) continue
      const rule = classRule(token, tag)
      if (rule) add(rule, line, token, tag + ' ' + token + ' · ' + value)
    }
  }

  function checkValue(prop, value, line, context) {
    const message = context + ' · ' + prop + ': ' + value
    if (literalColor(prop, value) && !(file === 'src/theme.css' && prop.startsWith('--'))) {
      add('color', line, message)
    }
    if (spacing.test(prop) && badSpace(value)) add('space', line, message)
  }

  function styles(text, offset, scoped) {
    const selectors = new Set()
    const css = postcss.parse(text, { from: file })
    css.walkRules(rule => {
      let scope = ''
      for (let p = rule.parent; p && p.type !== 'root'; p = p.parent) {
        scope = (p.selector || '@' + p.name + ' ' + p.params) + ' ' + scope
      }
      const key = clean(scope + rule.selector)
      const line = offset + rule.source.start.line
      if (selectors.has(key)) add('duplicate', line, key)
      selectors.add(key)
      if (!ui && ((!scoped && /(?:^|[\s,>+~(])(?:button|input|select|textarea)(?![\w-])/.test(rule.selector)) ||
          /:(?:deep|global)\(/.test(rule.selector))) {
        add('global', line, key, key + ' ' + rule.nodes.map(n => n.toString()).join(' '))
      }
      rule.each(decl => {
        if (decl.type !== 'decl') return
        const row = offset + decl.source.start.line
        checkValue(decl.prop, decl.value, row, key)
        if (decl.important) add('important', row, key + ' · ' + decl.toString())
        if (decl.prop === 'grid-template-columns' && scope.includes('@media')) {
          add('layout', row, key + ' · ' + decl.toString())
        }
      })
    })
    css.walkAtRules('apply', at => checkClasses(at.params, offset + at.source.start.line, '@apply'))
  }

  function script(source, start) {
    inspectScript(source, (literal, delta) => {
      if (literal.includes('-')) checkClasses(literal, start + delta, 'script')
    })
  }

  if (file.endsWith('.css')) styles(source, 0, false)
  else if (file.endsWith('.ts')) script(source, 1)
  else {
    const { descriptor, errors } = parse(source, { filename: file })
    if (errors.length) throw new Error(file + ' · ' + errors.join('\n'))
    if (descriptor.template?.src || descriptor.template?.lang && descriptor.template.lang !== 'html') {
      throw new Error(file + ' · 无法核查外部模板或非 HTML 模板')
    }
    if (!ui && /\/(?:Base|App|Universal)(?:Button|Input|Modal|Dialog|Select|Checkbox)\.vue$/i.test(file)) {
      add('wrapper', 1, file)
    }
    for (const block of descriptor.styles) {
      if (block.src || block.lang && block.lang !== 'css') throw new Error(file + ' · 需要可检查的内联 CSS')
      styles(block.content, block.loc.start.line - 1, block.scoped)
    }
    for (const block of [descriptor.scriptSetup, descriptor.script]) {
      if (block) script(block.content, block.loc.start.line)
    }
    let headings = 0
    function walk(node, tooltip = false) {
      if (node.type !== NodeTypes.ELEMENT) return
      const { tag, props, children, loc } = node
      const attr = name => props.find(p => p.type === NodeTypes.ATTRIBUTE
        ? p.name === name : p.name === 'bind' && p.arg?.content === name)
      const opening = '<' + tag + ' ' + props.map(p => p.loc.source).join(' ') + '>'
      if (tag === 'h1') headings++
      if (!ui && native.test(tag)) add('native', loc.start.line, '<' + tag + '>', opening)
      const iconSize = attr('size')?.value?.content?.startsWith('icon')
      if (!ui && (tag === 'Button' || tag === 'button') && (iconSize ||
          attr('class')?.value?.content?.split(/\s+/).includes('icon-button'))) {
        const name = attr('aria-label') || attr('aria-labelledby')
        const label = (name?.value?.content ?? name?.exp?.content)?.trim()
        if (!label || !tooltip) add('icon', loc.start.line, !label ? '缺可访问名称' : '缺 TooltipTrigger', opening + Boolean(label) + tooltip)
      }
      for (const p of props) {
        const bound = p.type === NodeTypes.DIRECTIVE && p.name === 'bind'
        const key = bound ? p.arg?.content : p.name
        const value = bound ? p.exp?.content : p.value?.content
        if (!value) continue
        const line = p.loc.start.line
        if (key === 'class') {
          if (bound) inspectScript('(' + value + ')', (v, n) => checkClasses(v, line + n, tag))
          else checkClasses(value, line, tag)
        } else if (key === 'style') {
          const inline = v => styles(tag + ' {' + v + '}', line - 1, true)
          if (!bound) inline(value)
          else inspectScript('(' + value + ')', v => {
            if (/^[\w-]+\s*:/.test(v)) inline(v)
          }, (k, v) => checkValue(k, v, line, tag))
        } else if (['fill', 'stroke', 'color'].includes(key)) checkValue(key, value, line, tag)
      }
      for (const child of children) walk(child, tooltip || tag === 'TooltipTrigger')
    }
    for (const node of descriptor.template?.ast?.children || []) walk(node)
    if (file.startsWith('src/views/')) {
      const expected = ['src/views/LibraryWelcome.vue', 'src/views/TaskHistoryView.vue'].includes(file) ? 0 : 1
      if (headings !== expected) add('heading', 1, 'h1 × ' + headings + '，预期 ' + expected)
    }
  }
  return issues
}
