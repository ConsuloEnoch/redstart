import { describe, expect, it } from 'vitest'
import cases from '../../../tests/fixtures/search-expressions.json'
import { emptyQuery, filterDocuments, parseKeywordExpression, queryTextTerms, validateQuery } from './catalogue'

describe('expression validation shared with the Python core', () => {
  it.each(cases.valid)('accepts %s', (source) => {
    expect(() => parseKeywordExpression(source)).not.toThrow()
  })
  it.each(cases.invalid)('rejects $query', ({ query, error }) => {
    expect(() => parseKeywordExpression(query)).toThrow(error)
  })
  it('bounds nesting, input length, token count and NEAR branch expansion', () => {
    const sources = [
      ['a'.repeat(2049), '2048'],
      [Array(257).fill('a').join(' '), '256'],
      ['('.repeat(17) + 'a' + ')'.repeat(17), '16'],
      [`(${Array.from({ length: 9 }, (_, i) => `a${i}`).join(' OR ')}) NEAR (${Array.from({ length: 8 }, (_, i) => `b${i}`).join(' OR ')})`, '64'],
    ]
    for (const [source, error] of sources) expect(() => parseKeywordExpression(source)).toThrow(error)
    expect(() => parseKeywordExpression('('.repeat(16) + 'a' + ')'.repeat(16))).not.toThrow()
    expect(() => parseKeywordExpression(Array(256).fill('a').join(' '))).not.toThrow()
  })
  it('uses parentheses to change precedence in the synthetic catalogue', () => {
    expect(filterDocuments({ ...emptyQuery(), keyword: '(铁路 OR 教育) AND 师资' }, null)).toHaveLength(31)
    expect(filterDocuments({ ...emptyQuery(), keyword: '铁路 OR 教育 AND 师资' }, null)).toHaveLength(62)
    expect(filterDocuments({ ...emptyQuery(), keyword: '铁路 NEAR/2 (建设 OR 不存在)' }, null)).toHaveLength(31)
  })
  it('validates negative expressions with their own field identity', () => {
    expect(() => validateQuery({ ...emptyQuery(), keyword: '()', keywordOp: 'not' })).toThrow('括号内')
    try {
      validateQuery({ ...emptyQuery(), conditions: [{ id: 'negative', field: 'fulltext', op: 'not', value: '(铁路 OR)' }] })
      throw new Error('expected validation to fail')
    } catch (error) {
      expect(error).toMatchObject({ field: 'condition-negative' })
    }
  })
  it('keeps metadata parentheses and fulltext equality/prefix values literal', () => {
    for (const query of [
      { ...emptyQuery(), keyword: '(题名)', keywordField: 'title' as const },
      { ...emptyQuery(), keyword: '(', keywordOp: 'eq' as const },
      { ...emptyQuery(), keyword: '(', keywordOp: 'prefix' as const },
    ]) expect(() => validateQuery(query)).not.toThrow()
    expect(queryTextTerms({ ...emptyQuery(), keyword: '(铁路 OR 教育) AND "地方经济"' })).toEqual(['铁路', '教育', '地方经济'])
  })
})
