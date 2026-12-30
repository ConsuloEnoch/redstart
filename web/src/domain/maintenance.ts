import type { TaskSnapshot } from '../../electron/contracts'

const byteFormat = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 })
const sizeUnits = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB']

export function size(bytes: number) {
  if (!Number.isFinite(bytes) || bytes < 0) return '大小未知'
  let unit = 0
  let amount = bytes
  while (amount >= 1024 && unit < sizeUnits.length - 1) {
    amount /= 1024
    unit++
  }
  return `${byteFormat.format(amount)} ${sizeUnits[unit]}`
}

export function stepAmount(detail: TaskSnapshot['maintenance_detail']) {
  if (!detail || detail.total <= 0) return ''
  const { completed, total, unit } = detail
  if (unit === 'bytes') return size(completed) + ' / ' + size(total)
  const label = unit === 'items' ? '件' : unit === 'indexes' ? '项索引' : unit
  return `${completed.toLocaleString('zh-CN')} / ${total.toLocaleString('zh-CN')} ${label}`.trim()
}

export function duration(seconds: number) {
  const whole = Math.floor(seconds)
  if (whole < 60) return whole + ' 秒'
  const hours = Math.floor(whole / 3600)
  const minutes = Math.floor(whole / 60) % 60
  return (hours ? hours + ' 小时 ' : '') + minutes + ' 分 ' + (whole % 60) + ' 秒'
}
