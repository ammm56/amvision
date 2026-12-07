import { expect, it } from 'vitest'
import { createWorkflowLiteGraphAdapter } from './litegraph-adapter'
import { workflowTemplateToCanvasSnapshot } from './workflow-graph-conversion'
import type { WorkflowGraphTemplate } from '../../types'

it('只更新统计的加载不读取节点内容，默认加载仍返回完整快照', () => {
  const node = { node_id: 'n', node_type_id: 'missing', enabled: true, ui_state: { x: 1, y: 2 }, parameters: { value: 3 }, metadata: {} }
  const template = { nodes: [node], edges: [], groups: [], notes: [], template_inputs: [], template_outputs: [] } as unknown as WorkflowGraphTemplate
  const adapter = createWorkflowLiteGraphAdapter({ nodeDefinitions: [] })
  adapter.graph.vars.custom = 'preserved'
  let reads = 0
  Object.defineProperty(node, 'parameters', { get: () => { reads++; return { value: 3 } }, enumerable: true })
  expect(adapter.loadTemplate(template, { includeSnapshot: false })).toBeUndefined()
  expect(reads).toBe(0)
  expect(adapter.graph.vars).toEqual({ custom: 'preserved', nodeDefinitionCount: 0, workflowNodeCount: 1, workflowEdgeCount: 0 })
  expect(adapter.loadTemplate(template)).toEqual(workflowTemplateToCanvasSnapshot(template))
  expect(reads).toBeGreaterThan(0)
})
