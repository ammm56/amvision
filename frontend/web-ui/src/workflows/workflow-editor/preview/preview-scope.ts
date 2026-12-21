import type { WorkflowGraphTemplate } from '../types'

/** 预览输入、设备操作确认共用同一组已启用的上游节点。 */
export function previewScopeNodeIds(
  graph: Pick<WorkflowGraphTemplate, 'nodes' | 'edges'>, target?: string | null,
): Set<string> {
  const enabled = new Set(graph.nodes.filter(node => node.enabled !== false).map(node => node.node_id))
  if (!target) return enabled
  const upstream = new Map<string, string[]>()
  for (const edge of graph.edges) {
    const sources = upstream.get(edge.target_node_id) ?? []
    sources.push(edge.source_node_id)
    upstream.set(edge.target_node_id, sources)
  }
  const selected = new Set<string>()
  const pending = [target]
  while (pending.length) {
    const id = pending.pop()!
    if (selected.has(id) || !enabled.has(id)) continue
    selected.add(id)
    pending.push(...(upstream.get(id) ?? []))
  }
  return selected
}
