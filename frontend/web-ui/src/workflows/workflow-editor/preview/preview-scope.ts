import type { WorkflowGraphTemplate } from '../types'

/** 预览输入、设备操作确认共用同一组已启用的上游节点。 */
export function previewScopeNodeIds(
  graph: Pick<WorkflowGraphTemplate, 'nodes' | 'edges'>, target?: string | null, entryId?: string,
): Set<string> {
  const enabled = new Set(graph.nodes.filter(node => node.enabled !== false).map(node => node.node_id))
  if (!target && !entryId) return enabled
  const upstream = new Map<string, string[]>()
  const downstream = new Map<string, string[]>()
  for (const edge of graph.edges) {
    if (!enabled.has(edge.source_node_id) || !enabled.has(edge.target_node_id)) continue
    const sources = upstream.get(edge.target_node_id) ?? []
    sources.push(edge.source_node_id)
    upstream.set(edge.target_node_id, sources)
    if (entryId) {
      const targets = downstream.get(edge.source_node_id) ?? []
      targets.push(edge.target_node_id)
      downstream.set(edge.source_node_id, targets)
    }
  }
  if (entryId) {
    const entry = graph.nodes.find(node => node.node_id === entryId && node.node_type_id.startsWith('core.event.'))
    if (!entry || !enabled.has(entryId)) return new Set()
    const start = entry.parameters.target_node_id
    if (typeof start === 'string' && enabled.has(start)) {
      downstream.set(entryId, [...(downstream.get(entryId) ?? []), start])
    }
    // 先选中入口下游，再补齐共享上游，不能从共享输入跳到相邻流程。
    return reachable([...reachable([entryId], downstream)], upstream)
  }
  return target && enabled.has(target) ? reachable([target], upstream) : new Set()
}

function reachable(pending: string[], links: Map<string, string[]>): Set<string> {
  const selected = new Set<string>()
  while (pending.length) {
    const id = pending.pop()!
    if (selected.has(id)) continue
    selected.add(id)
    pending.push(...(links.get(id) ?? []))
  }
  return selected
}
