import { computed } from 'vue'
import { extensionCatalog } from '@/platform/extensions/runtime'
import { previewScopeNodeIds } from '../preview/preview-scope'
import type { WorkflowGraphTemplate } from '../types'

interface TypeRevision {
  identity: string
  revision: number
}

// 只保留当前目录的索引。上游包未提供 UI 时仍检查节点定义和版本，传递依赖由服务端复核。
let serial = 0
const revisions = computed<Map<string, TypeRevision>>(previous => {
  const catalog = extensionCatalog.value
  const index = new Map<string, TypeRevision>()
  for (const node of catalog?.nodes ?? []) {
    const pack = node.node_pack_id ? catalog?.extensions[node.node_pack_id] : undefined
    const identity = JSON.stringify([catalog?.authorization, node, pack?.activation, pack?.backend_digest, pack?.ui_digest])
    const old = previous?.get(node.node_type_id)
    index.set(node.node_type_id, old?.identity === identity ? old : { identity, revision: ++serial })
  }
  return index
})

export function nodeExtensionRevision(type: string) {
  return revisions.value.get(type)?.revision ?? 0
}

/** 输入检查只经过选中端口和对应的检查器，整图和局部预览分别绑定自己的执行范围。 */
export function previewExtensionRevision(
  template: Pick<WorkflowGraphTemplate, 'nodes' | 'edges'>, target?: string | null, port?: string,
) {
  const edges = port ? template.edges.filter(edge => edge.target_node_id !== target || edge.target_port === port) : template.edges
  const ids = previewScopeNodeIds({ nodes: template.nodes, edges }, target)
  const types = new Set(template.nodes.filter(node => ids.has(node.node_id)).map(node => node.node_type_id))
  return JSON.stringify([extensionCatalog.value?.authorization, [...types].map(nodeExtensionRevision)])
}
