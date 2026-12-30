// This is a per-page estimate only. No unit price is inferred from the provider.
export function estimatedCost(input: string, pages: number) {
  const price = input.trim()
  if (!/^\d{1,7}(?:\.\d{1,6})?$/.test(price)) return '未知'
  const amount = Number(price) * pages
  return '约 ' + amount.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 6 }) + ' 元'
}

export function estimatedDuration(seconds: number | null) {
  if (seconds === null || !Number.isFinite(seconds)) return '未知'
  if (seconds <= 0) return '不足 1 秒'
  if (seconds < 60) return '约 ' + seconds + ' 秒'
  return '约 ' + Math.ceil(seconds / 60).toLocaleString('zh-CN') + ' 分钟'
}
