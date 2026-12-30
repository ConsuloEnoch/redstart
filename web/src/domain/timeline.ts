import type { DemoDocument } from './catalogue'

export function publicationDistribution(documents: Array<Pick<DemoDocument, 'year'> & { count?: number }>) {
  const counts = new Map<number, number>()
  let unknown = 0
  for (const { year, count = 1 } of documents) {
    if (year === null) unknown += count
    else counts.set(year, (counts.get(year) ?? 0) + count)
  }
  const years = [...counts.keys()].sort((a, b) => a - b)
  const min = years[0] ?? 0; const max = years.at(-1) ?? 0
  const buckets = years.length ? Array.from({ length: max - min + 1 }, (_, index) => ({ year: min + index, count: counts.get(min + index) ?? 0 })) : []
  return { min, max, buckets, unknown, peak: Math.max(1, ...counts.values()) }
}
