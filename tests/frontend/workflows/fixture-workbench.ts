/** 只供源码样例的离线回归。正式工作台没有此注册表。 */
import { previewScopeNodeIds } from '@/workflows/workflow-editor/preview/preview-scope'
import type { NodeDefinition, WorkflowGraphTemplate } from '@/workflows/workflow-editor/types'
import type { PreviewReview, WorkbenchExtension } from '@/workflows/workflow-editor/parameters/trusted-workbench'

export const extensions = new Map<string, WorkbenchExtension | null>()

export function trustedNodeInspector(definition: NodeDefinition | null) {
  return trustedExtension(definition)?.inspector
}

export function trustedParameterEditor(nodeType: string, field: string, definition: NodeDefinition | null) {
  return definition?.node_type_id === nodeType ? trustedExtension(definition)?.editor?.(nodeType, field) : undefined
}

type Catalog = ReadonlyMap<string, NodeDefinition>

// 只接受当前目录的定义。草稿中的节点名、metadata 和旧实例快照不能启用扩展。
export function trustedExtension(definition?: NodeDefinition | null) {
  if (!definition?.node_pack_id) return
  const extension = extensions.get(definition.node_pack_id)
  if (extension && extension.version === definition.node_pack_version && extension.supports(definition.node_type_id)) {
    return extension
  }
}

function graphExtensions(graph: WorkflowGraphTemplate, catalog: Catalog) {
  const active = new Set<WorkbenchExtension>()
  for (const node of graph.nodes) {
    if (node.enabled === false) continue
    const extension = trustedExtension(catalog.get(node.node_type_id))
    if (extension) active.add(extension)
  }
  return active
}

export function trustedGraphIssue(graph: WorkflowGraphTemplate, catalog: Catalog) {
  for (const extension of graphExtensions(graph, catalog)) {
    const issue = extension.graphIssue?.(graph)
    if (issue) return issue
  }
  return null
}

export function trustedPreviewReview(
  graph: WorkflowGraphTemplate, catalog: Catalog, target?: string | null,
): PreviewReview | null {
  const scope = previewScopeNodeIds(graph, target)
  const active = new Set<WorkbenchExtension>()
  for (const node of graph.nodes) {
    if (!scope.has(node.node_id)) continue
    const definition = catalog.get(node.node_type_id)
    const extension = trustedExtension(definition)
    if (extension) active.add(extension)
    if (definition?.metadata?.requires_execution_review === true &&
        definition.node_pack_id && extensions.has(definition.node_pack_id) && !extension?.previewReview) {
      return {
        blocked: true, title: '无法确认预览操作', details: '',
        message: `${node.node_id} 缺少与 ${definition.node_pack_id} ${definition.node_pack_version} 匹配的工作台扩展，请更新工作台后再预览。`,
      }
    }
  }
  const reviews: PreviewReview[] = []
  for (const extension of active) {
    const review = extension.previewReview?.(graph, target)
    if (review?.blocked) return review
    if (review) reviews.push(review)
  }
  if (reviews.length < 2) return reviews[0] ?? null
  return {
    blocked: false, title: '确认执行设备操作',
    message: reviews.map(item => item.message).join('　'),
    details: reviews.map(item => item.details).join('　'),
  }
}
