import { describe, expect, it } from 'vitest'
import type { NodeDefinition, WorkflowGraphTemplate } from '../types'
import { extensions, trustedExtension, trustedGraphIssue, trustedPreviewReview } from '../../../../../../tests/frontend/workflows/fixture-workbench'

extensions.set('optional.nodes', null)

describe('缺少可选工作台扩展', () => {
  const definition = {
    node_type_id: 'custom.device', node_pack_id: 'optional.nodes', node_pack_version: '1.0',
    metadata: { requires_execution_review: true },
  } as unknown as NodeDefinition
  const catalog = new Map([[definition.node_type_id, definition]])
  const graph = {
    nodes: [
      { node_type_id: 'custom.device', node_id: 'device', enabled: true },
      { node_type_id: 'core.display', node_id: 'view', enabled: true },
      { node_type_id: 'core.input', node_id: 'independent', enabled: true },
    ],
    edges: [{ source_node_id: 'device', target_node_id: 'view' }],
  } as WorkflowGraphTemplate

  it('保留通用编辑，阻止未确认的整图和上游设备操作', () => {
    expect(trustedExtension(definition)).toBeUndefined()
    expect(trustedGraphIssue(graph, catalog)).toBeNull()
    expect(trustedPreviewReview(graph, catalog)?.blocked).toBe(true)
    expect(trustedPreviewReview(graph, catalog, 'view')?.message).toContain('optional.nodes')
    expect(trustedPreviewReview(graph, catalog, 'independent')).toBeNull()
  })

  it('不干预已停用节点、无需确认的节点和其他包', () => {
    const disabled = graph.nodes.map(node => ({ ...node, enabled: node.node_id !== 'device' }))
    expect(trustedPreviewReview({ ...graph, nodes: disabled }, catalog)).toBeNull()
    for (const change of [{ node_pack_id: 'other.nodes' }, { metadata: { requires_execution_review: false } }]) {
      const other = new Map([[definition.node_type_id, { ...definition, ...change }]])
      expect(trustedPreviewReview(graph, other)).toBeNull()
    }
  })
})
