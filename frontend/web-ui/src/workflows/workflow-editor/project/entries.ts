import type { InjectionKey } from 'vue'
import type { WorkflowGraphEdge, WorkflowGraphNode, WorkflowGraphTemplate } from '../types'

export type ExecutionGroup = { group_id: string; name: string; required: boolean }
export const groupEditorKey: InjectionKey<{
  edit: (id: string) => void
  label: (group: string) => string
}> = Symbol('workflow-group-editor')
export const defaultGroup = 'default'

export function executionGroups(template: WorkflowGraphTemplate | undefined): ExecutionGroup[] {
  const items = template?.metadata.execution_groups
  const groups = Array.isArray(items) ? items.map(item => ({ ...item } as ExecutionGroup)) : []
  if (!groups.some(item => item.group_id === defaultGroup)) {
    groups.unshift({ group_id: defaultGroup, name: '', required: true })
  }
  return groups
}

export function groupOf(node: WorkflowGraphNode) {
  return String(node.parameters.group_id || defaultGroup)
}

/** 与发布图一致，先取入口下游，再补齐所有必要上游。 */
export function entryBranch(id: string, nodes: WorkflowGraphNode[], edges: WorkflowGraphEdge[]) {
  const enabled = new Set(nodes.filter(node => node.enabled !== false).map(node => node.node_id))
  if (!enabled.has(id)) return new Set<string>()
  const previous = new Map<string, string[]>()
  const next = new Map<string, string[]>()
  function connect(from: string, to: string) {
    if (!enabled.has(from) || !enabled.has(to)) return
    if (!next.has(from)) next.set(from, [])
    if (!previous.has(to)) previous.set(to, [])
    next.get(from)!.push(to)
    previous.get(to)!.push(from)
  }
  for (const edge of edges) connect(edge.source_node_id, edge.target_node_id)
  for (const n of nodes) {
    if (n.node_type_id.startsWith('core.event.') && typeof n.parameters.target_node_id === 'string') {
      connect(n.node_id, n.parameters.target_node_id)
    }
  }
  const scope = new Set([id])
  for (const key of scope) for (const item of next.get(key) ?? []) scope.add(item)
  for (const key of scope) for (const item of previous.get(key) ?? []) scope.add(item)
  return scope
}

export function usingGroups(resource: string, nodes: WorkflowGraphNode[], edges: WorkflowGraphEdge[]) {
  return new Set(nodes.filter(node => node.node_type_id.startsWith('core.event.') && node.enabled !== false
    && entryBranch(node.node_id, nodes, edges).has(resource)).map(groupOf))
}
