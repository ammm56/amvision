import { ref } from 'vue'
import { describe, expect, it } from 'vitest'

import { useWorkflowGraphNodeViews } from './useWorkflowGraphNodeViews'
import type { NodeDefinition, WorkflowGraphEdge, WorkflowGraphNode, WorkflowNodeCatalogResponse } from '../types'

function node(id: string, ui_state: WorkflowGraphNode['ui_state'] = {}): WorkflowGraphNode {
  return { node_id: id, node_type_id: 'missing', enabled: true, parameters: { nested: { value: 1 } }, metadata: {}, ui_state }
}
function edge(id: string, source: string, target: string, input = 'in', output = 'out'): WorkflowGraphEdge {
  return { edge_id: id, source_node_id: source, target_node_id: target, source_port: output, target_port: input, metadata: {} }
}

describe('图编辑批量初始化', () => {
  it('保留坐标别名、无效值优先级和缺失节点的原有整图布局', () => {
    const views = useWorkflowGraphNodeViews({ graphEdges: ref([]), nodeCatalog: ref(null) })
    const nodes = [node('a', { pos_x: 12, position_y: 34 }), node('b', { x: 'invalid', pos_x: 99, y: 7 }), node('c')]
    const result = views.buildGraphNodeViews(nodes, [edge('ab', 'a', 'b'), edge('bc', 'b', 'c')])
    expect(result.map(n => [n.x, n.y])).toEqual([[12, 34], [680, 7], [1000, 120]])
    expect(result[1]!.node.ui_state).toEqual(nodes[1]!.ui_state)
    ;(result[0]!.node.parameters.nested as { value: number }).value = 2
    expect(nodes[0]!.parameters.nested).toEqual({ value: 1 })
    const cycle = views.buildGraphNodeViews([node('a'), node('b')], [edge('ab', 'a', 'b'), edge('ba', 'b', 'a')])
    expect(cycle.map(n => [n.x, n.y])).toEqual([[360, 120], [360, 350]])
  })

  it('端口保持连线顺序、去重和定义优先；再次构建与单节点新增读取当前连线', () => {
    const edges = ref([edge('1', 'a', 'b', 'z'), edge('2', 'a', 'b', 'a'), edge('3', 'a', 'b', 'z')])
    const definedPort = { name: 'declared', metadata: {} }
    const catalog = ref({ node_definitions: [{ node_type_id: 'known', display_name: 'Known', input_ports: [definedPort], output_ports: [], metadata: {} } as unknown as NodeDefinition] } as WorkflowNodeCatalogResponse)
    const views = useWorkflowGraphNodeViews({ graphEdges: edges, nodeCatalog: catalog })
    const nodes = [node('a', { x: 0, y: 0 }), node('b', { x: 10, y: 10 }), { ...node('b'), node_type_id: 'known' }]
    const result = views.buildGraphNodeViews(nodes)
    expect(result[1]!.inputs.map(p => p.name)).toEqual(['z', 'a'])
    expect(result[0]!.outputs.map(p => p.name)).toEqual(['out'])
    expect(result[2]!.inputs.map(p => p.name)).toEqual(['declared'])
    edges.value = [edge('4', 'a', 'b', 'new')]
    expect(views.buildGraphNodeViews(nodes)[1]!.inputs.map(p => p.name)).toEqual(['new'])
    expect(views.buildGraphNodeView(nodes[1]!, 1, new Map()).inputs.map(p => p.name)).toEqual(['new'])
  })

  it('完整坐标的未知节点批量加载只遍历一次连线', () => {
    const nodes = Array.from({ length: 20 }, (_, i) => node(String(i), { x: i, y: 0 }))
    let scans = 0
    const edges = [edge('1', '0', '1')]
    const iterate = edges[Symbol.iterator].bind(edges)
    edges[Symbol.iterator] = function () { scans++; return iterate() }
    const views = useWorkflowGraphNodeViews({ graphEdges: ref([]), nodeCatalog: ref(null) })
    expect(views.buildGraphNodeViews(nodes, edges)).toHaveLength(20)
    expect(scans).toBe(1)
  })
})
