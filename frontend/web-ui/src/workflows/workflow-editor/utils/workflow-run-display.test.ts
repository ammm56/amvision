import { describe, expect, it } from 'vitest'
import type { WorkflowRun } from '../types'
import { extractRunResponseBody, extractRunResponseStatusCode } from './workflow-run-display'

function run(outputs: WorkflowRun['outputs']): WorkflowRun {
  return { outputs } as WorkflowRun
}

describe('workflow run response display', () => {
  it('保留直接三维输出及其他命名端口，不虚构 HTTP 状态', () => {
    const outputs = {
      body: { type: 'point-cloud-preview', measurements: { items: [{ valid: false, value: null }] } },
      dimensions: { type: 'point-cloud-preview' },
    }
    expect(extractRunResponseBody(run(outputs))).toBe(outputs)
    expect(extractRunResponseStatusCode(run(outputs))).toBeNull()
  })

  it('HTTP Response 仍使用显式 body 和状态，不混入其他输出', () => {
    const body = { status: 'NG' }
    const result = run({ http_response: { body, status_code: 422 }, auxiliary: {} })
    expect(extractRunResponseBody(result)).toBe(body)
    expect(extractRunResponseStatusCode(result)).toBe(422)
  })

  it('空输出和错误结构不冒充可渲染响应', () => {
    expect(extractRunResponseBody(null)).toBeNull()
    expect(extractRunResponseBody(run({}))).toBeNull()
    expect(extractRunResponseBody(run({ http_response: { body: null } }))).toBeNull()
  })
})
