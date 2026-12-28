import { describe, expect, it } from 'vitest'
import { anomalyBuildIssue, anomalyPrecisionAllowed } from './anomaly-precision'

describe('异常模型精度能力', () => {
  const catalog = { fre: { default: { tensorrt: ['fp32', 'fp16'], onnxruntime: ['fp32'] } } }
  const model = { task_type: 'anomaly', model_type: 'fre', model_scale: 'default' }
  it('只允许当前模型、规格和后端通过验收的精度', () => {
    expect(anomalyPrecisionAllowed(catalog, 'fre', 'default', 'tensorrt', 'FP16')).toBe(true)
    expect(anomalyPrecisionAllowed(catalog, 'fre', 'default', 'onnxruntime', 'fp16')).toBe(false)
    expect(anomalyPrecisionAllowed(catalog, 'fre', 'other', 'tensorrt', 'fp16')).toBe(false)
    expect(anomalyPrecisionAllowed(undefined, 'fre', 'default', 'tensorrt', 'int8')).toBe(false)
  })
  it('展示旧构建被拒绝的原因，不影响其他任务', () => {
    const build = { runtime_backend: 'tensorrt', runtime_precision: 'int8' }
    expect(anomalyBuildIssue(catalog, model, build, true)).toContain('未通过验收')
    expect(anomalyBuildIssue(catalog, { ...model, task_type: 'detection' }, build, true)).toBe('')
    expect(anomalyBuildIssue(catalog, model, { ...build, runtime_precision: 'fp16' }, true)).toBe('')
  })
})
