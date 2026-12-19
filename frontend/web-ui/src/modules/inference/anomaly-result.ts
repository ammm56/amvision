import type { AnomalyInferencePayload } from './services/inference.service'

type AnomalySource = Record<string, unknown> | AnomalyInferencePayload | null | undefined
export type AnomalyVerdict = 'normal' | 'anomaly' | 'unknown'

// 旧记录可能只含一个判定字段。缺失、格式错误或冲突时均不计入合格数。
export function anomalyVerdict(result: AnomalySource): AnomalyVerdict {
  const verdict = result?.verdict
  const flag = result?.is_anomalous
  if (flag != null && typeof flag !== 'boolean') return 'unknown'
  if (verdict == null) return flag == null ? 'unknown' : flag ? 'anomaly' : 'normal'
  if (verdict !== 'normal' && verdict !== 'anomaly') return 'unknown'
  return flag == null || flag === (verdict === 'anomaly') ? verdict : 'unknown'
}

export const verdictLabel = { normal: '正常 (OK)', anomaly: '异常 (NG)', unknown: '未判定' }
export const verdictTone = { normal: 'is-ok', anomaly: 'is-danger', unknown: 'is-warn' }

export function anomalySummary(result: AnomalySource): string {
  const verdict = verdictLabel[anomalyVerdict(result)]
  return result?.gray_zone === true ? `${verdict} · 灰区` : verdict
}

export function formatAnomalyThreshold(value: unknown): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0 || value > 1) return '—'
  return Number(value.toFixed(2)) === value ? value.toFixed(2) : String(value)
}
