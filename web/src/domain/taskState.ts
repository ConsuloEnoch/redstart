import type { TaskSnapshot } from '../../electron/contracts'

export const taskStateLabels: Record<TaskSnapshot['state'], string> = {
  idle: '未运行',
  pending: '排队中',
  running: '运行中',
  pausing: '暂停中',
  paused: '已暂停',
  stopping: '停止中',
  done: '已完成',
  partial: '部分完成',
  cancelled: '已取消',
  failed: '失败',
  interrupted: '已中断',
}
