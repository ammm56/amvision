// 判定阈值可能来自标定工作点。展示和回填都保留原值，0 是有效边界。
export function isAnomalyThreshold(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 1
}

export function formatAnomalyThreshold(value: unknown): string {
  if (!isAnomalyThreshold(value)) return '—'
  return Number(value.toFixed(2)) === value ? value.toFixed(2) : String(value)
}

// 临界分数不能因四舍五入看似等于阈值或翻转判定。常规分数仍按页面精度显示。
export function formatAnomalyScore(value: unknown, threshold: unknown, digits = 2): string {
  if (!isAnomalyThreshold(value)) return '—'
  const nearBoundary = isAnomalyThreshold(threshold) && Math.abs(value - threshold) < 0.01
  const rounded = nearBoundary && Number(value.toFixed(digits)) !== value
    ? String(Number(value.toFixed(Math.max(4, digits)))) : value.toFixed(digits)
  return isAnomalyThreshold(threshold) && Math.sign(Number(rounded) - threshold) !== Math.sign(value - threshold)
    ? String(value) : rounded
}

export function anomalyVersionThresholds(metadata?: Record<string, unknown> | null) {
  const artifact = metadata?.anomaly_artifact as Record<string, unknown> | undefined
  const active = (artifact?.active_thresholds ?? metadata?.active_thresholds) as Record<string, unknown> | undefined
  return {
    image: isAnomalyThreshold(active?.image_threshold) ? active.image_threshold : null,
    pixel: isAnomalyThreshold(active?.pixel_threshold) ? active.pixel_threshold : null,
  }
}
