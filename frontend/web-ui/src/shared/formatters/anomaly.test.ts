import { expect, it } from 'vitest'
import { formatAnomalyScore, formatAnomalyThreshold } from './anomaly'

it('preserves the comparison between a displayed anomaly score and the frozen threshold', () => {
  expect(formatAnomalyScore(0.499999605797432, 0.5)).toBe('0.499999605797432')
  expect(formatAnomalyScore(0.5000001, 0.5, 3)).toBe('0.5000001')
  expect(formatAnomalyScore(0.501, 0.5005)).toBe('0.501')
  expect(formatAnomalyScore(0.4679231215, 0.466)).toBe('0.4679')
  expect(formatAnomalyScore(0.501, 0.9)).toBe('0.50')
  expect(formatAnomalyScore(0, 0)).toBe('0.00')
  expect(formatAnomalyThreshold(0.49999999)).toBe('0.49999999')
  expect(formatAnomalyScore(null, 0)).toBe('—')
})
