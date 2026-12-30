import type { ModelService, ModelServicePreset, ModelServiceType, TaskSnapshot } from '../../electron/contracts'
import { isBailianProtocol, modelPlatforms } from '../stores/models'

export type ServiceTestBadgeTone = 'valid' | 'invalid' | 'pending' | 'warning' | 'muted'

export interface ServiceTestBadge {
  tone: ServiceTestBadgeTone
  label: string
  detail: string
}

export interface PlatformGroup {
  key: 'native' | 'compatible' | 'custom'
  label: string
  options: Array<{ id: string; label: string; preset?: ModelServicePreset }>
}

const nativeProtocols = new Set(['paddleocr-api', 'mineru-api', 'dashscope', 'dashscope-ocr'])
const pollableProtocols = new Set(['paddleocr-api', 'mineru-api', 'llamaparse', 'baidu-cloud-ocr'])

export function groupModelPlatforms(presets: ModelServicePreset[], type: ModelServiceType): PlatformGroup[] {
  const map = modelPlatforms(presets, type)
  const native: PlatformGroup['options'] = []
  const compatible: PlatformGroup['options'] = []
  const custom: PlatformGroup['options'] = []
  for (const [id, opt] of map) {
    if (id === 'openai-compatible') custom.push({ id, ...opt })
    else if (nativeProtocols.has(id)) native.push({ id, ...opt })
    else compatible.push({ id, ...opt })
  }
  const groups: PlatformGroup[] = []
  if (native.length) groups.push({ key: 'native', label: '官方原生', options: native })
  if (compatible.length) groups.push({ key: 'compatible', label: '兼容与托管平台', options: compatible })
  if (custom.length) groups.push({ key: 'custom', label: '自建与自定义', options: custom })
  return groups
}

export function serviceRoleHint(type: ModelServiceType): string {
  if (type === 'llm') return '辅助切分'
  if (type === 'rerank') return '片段重排'
  if (type === 'multimodal_embedding') return '仅测试'
  return ''
}

export function savedServiceDimension(
  service: ModelService,
  cached?: { revision: string; snapshot: TaskSnapshot },
): number | undefined {
  if (service.type !== 'embedding') return undefined
  const snap = cached?.revision === service.revision ? cached.snapshot : undefined
  const live = snap?.result?.actual_dim ?? snap?.result?.embedding?.actual_dim
  if (typeof live === 'number') return live
  if (service.test?.tested_revision === service.revision && typeof service.test.actual_dim === 'number') {
    return service.test.actual_dim
  }
  return undefined
}

export function serviceTestBadge(
  service: ModelService,
  cached?: { revision: string; snapshot: TaskSnapshot },
): ServiceTestBadge {
  if (service.paused || service.read_only) {
    return { tone: 'muted', label: '已暂停', detail: '本地或旧协议模型已暂停，仅可查看。' }
  }
  if (!service.enabled) {
    return { tone: 'muted', label: '已停用', detail: '此服务已停用，当前不参与新业务。' }
  }
  const snap = cached?.revision === service.revision ? cached.snapshot : undefined
  const cancelled = snap?.state === 'cancelled' || snap?.result?.cancelled === true ||
    /^ProcessingCancelled(?::|$)/.test(snap?.error || '')
  const inconclusive = snap?.result?.inconclusive === true
  const canPoll = service.type === 'ocr' && pollableProtocols.has(service.protocol || '')
  if (snap) {
    if (cancelled) return { tone: 'warning', label: '已取消', detail: '上次合成连接测试已取消。' }
    if (snap.result?.configuration_changed) {
      return { tone: 'warning', label: '需重测', detail: '测试期间配置已变化，请重新测试。' }
    }
    if (['pending', 'running', 'pausing', 'paused', 'stopping'].includes(snap.state)) {
      return { tone: 'pending', label: '测试中', detail: '正在运行合成连接测试。' }
    }
    if (inconclusive) {
      const pending = service.type === 'ocr' && snap.result?.pending_recovery === true
      return {
        tone: 'warning',
        label: pending ? (canPoll ? '待恢复' : '待核对') : '未完成',
        detail: snap.error || snap.result?.error || '连接测试未完成，尚不能确认服务不可用。',
      }
    }
    if (snap.state === 'failed' || snap.state === 'partial' || snap.result?.success === false) {
      return { tone: 'invalid', label: '测试失败', detail: snap.error || snap.result?.error || '合成连接测试失败。' }
    }
    if (snap.state === 'done') {
      return { tone: 'valid', label: '已通过', detail: '当前保存修订已通过合成连接测试。' }
    }
  }
  const recorded = service.test
  if (recorded?.tested_revision === service.revision) {
    if (recorded.cancelled === true) return { tone: 'warning', label: '已取消', detail: '上次合成连接测试已取消。' }
    if (recorded.inconclusive === true) {
      const pending = service.type === 'ocr' && recorded.pending_recovery === true
      return {
        tone: 'warning',
        label: pending ? (canPoll ? '待恢复' : '待核对') : '未完成',
        detail: '上次连接测试未完成，尚不能确认服务不可用。',
      }
    }
    if (recorded.success === true) return { tone: 'valid', label: '已通过', detail: '当前保存修订已通过合成连接测试。' }
    if (recorded.success === false) return { tone: 'invalid', label: '测试失败', detail: '当前保存修订上次连接测试失败。' }
  }
  return { tone: 'muted', label: '未测试', detail: '当前保存修订尚未运行合成连接测试。' }
}

export function badgeClasses(tone: ServiceTestBadgeTone): string {
  if (tone === 'valid') return 'border-success/30 bg-success-soft text-success'
  if (tone === 'invalid') return 'border-destructive/30 bg-destructive-soft text-destructive'
  if (tone === 'warning') return 'border-warning/30 bg-warning-soft text-warning'
  if (tone === 'pending') return 'border-accent bg-info-soft text-info'
  return 'bg-muted text-muted-foreground'
}

export function isOfficialDirectCandidate(protocol?: string): boolean {
  return protocol === 'mineru-api' || isBailianProtocol(protocol)
}
