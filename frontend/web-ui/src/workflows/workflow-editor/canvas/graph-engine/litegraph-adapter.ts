import type { NodeDefinition, WorkflowGraphTemplate } from '../../types'
import {
  canvasSnapshotToWorkflowTemplate,
  workflowTemplateToCanvasSnapshot,
  type WorkflowCanvasGraphSnapshot,
} from './workflow-graph-conversion'

export interface WorkflowLiteGraphAdapterInput {
  nodeDefinitions: NodeDefinition[]
}

export interface WorkflowLiteGraphGraphState {
  vars: Record<string, unknown>
}

export interface WorkflowLiteGraphAdapter {
  readonly graph: WorkflowLiteGraphGraphState
  loadTemplate(template: WorkflowGraphTemplate): WorkflowCanvasGraphSnapshot
  loadTemplate(template: WorkflowGraphTemplate, options: { includeSnapshot: false }): void
  exportTemplate(sourceTemplate: WorkflowGraphTemplate, snapshot: WorkflowCanvasGraphSnapshot): WorkflowGraphTemplate
}

export function createWorkflowLiteGraphAdapter(input: WorkflowLiteGraphAdapterInput): WorkflowLiteGraphAdapter {
  const graph: WorkflowLiteGraphGraphState = { vars: {} }
  const nodeDefinitionById = new Map(input.nodeDefinitions.map((definition) => [definition.node_type_id, definition]))

  function loadTemplate(template: WorkflowGraphTemplate): WorkflowCanvasGraphSnapshot
  function loadTemplate(template: WorkflowGraphTemplate, options: { includeSnapshot: false }): void
  function loadTemplate(template: WorkflowGraphTemplate, options?: { includeSnapshot: false }): WorkflowCanvasGraphSnapshot | undefined {
    // 文档加载器已经建立编辑视图，只更新统计即可；其他调用仍返回原有快照。
    const snapshot = options?.includeSnapshot === false ? undefined : workflowTemplateToCanvasSnapshot(template)
    graph.vars = {
      ...graph.vars,
      nodeDefinitionCount: nodeDefinitionById.size,
      workflowNodeCount: template.nodes.length,
      workflowEdgeCount: template.edges.length,
    }
    return snapshot
  }

  return {
    graph,
    loadTemplate,
    exportTemplate(sourceTemplate, snapshot) {
      return canvasSnapshotToWorkflowTemplate(sourceTemplate, snapshot)
    },
  }
}
