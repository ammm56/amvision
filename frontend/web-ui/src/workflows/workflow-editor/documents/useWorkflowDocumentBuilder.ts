import { cloneWorkflowJson } from './workflow-app-document'
import { computed, type ComputedRef, type Ref, type ShallowRef } from 'vue'
import { workflowDocumentKey } from './workflow-document-key'

import type { WorkflowLiteGraphAdapter } from '../canvas/graph-engine/litegraph-adapter'
import { snapshotNodeToGraphNode, type WorkflowCanvasGraphSnapshot, type WorkflowCanvasNodeSnapshot } from '../canvas/graph-engine/workflow-graph-conversion'
import type { WorkflowAppDocument } from '../services/workflow-app.service'
import type {
  FlowApplication,
  FlowApplicationBinding,
  WorkflowGraphEdge,
  WorkflowGraphGroup,
  WorkflowGraphInput,
  WorkflowGraphNote,
  WorkflowGraphOutput,
  WorkflowGraphTemplate,
  WorkflowJsonObject,
} from '../types'

export interface WorkflowDocumentBuilderNodeView {
  node: {
    node_id: string
    node_type_id: string
    parameters: WorkflowJsonObject
    enabled: boolean
    metadata: WorkflowJsonObject
    ui_state: WorkflowJsonObject
  }
  x: number
  y: number
  width: number
  initialView?: { x: number; y: number; width: number }
}

export interface WorkflowDocumentBuilderOptions<NodeView extends WorkflowDocumentBuilderNodeView> {
  workflowApp: Ref<WorkflowAppDocument | null>
  graphNodes: Ref<NodeView[]>
  graphEdges: Ref<WorkflowGraphEdge[]>
  graphGroups: Ref<WorkflowGraphGroup[]>
  graphNotes: Ref<WorkflowGraphNote[]>
  templateInputs: Ref<WorkflowGraphInput[]>
  templateOutputs: Ref<WorkflowGraphOutput[]>
  applicationBindingsDraft: Ref<FlowApplicationBinding[]>
  liteGraphAdapter: ShallowRef<WorkflowLiteGraphAdapter | null>
  applyNewWorkflowTemplateSettings: (template: WorkflowGraphTemplate) => WorkflowGraphTemplate
  buildNewWorkflowApplicationPatch: (sourceApplication: FlowApplication, template: WorkflowGraphTemplate) => FlowApplication
  writeBoundaryPositionsToMetadata: (metadata: WorkflowJsonObject) => WorkflowJsonObject
}

export function useWorkflowDocumentBuilder<NodeView extends WorkflowDocumentBuilderNodeView>(
  options: WorkflowDocumentBuilderOptions<NodeView>,
) {
  /** 比较与保存使用同一节点快照，避免回退布局、别名坐标的语义分叉。 */
  function createNodeSnapshot(node: NodeView): WorkflowCanvasNodeSnapshot {
    return {
      node_id: node.node.node_id,
      node_type_id: node.node.node_type_id,
      enabled: node.node.enabled !== false,
      x: node.x, y: node.y, width: node.width,
      parameters: { ...node.node.parameters },
      metadata: { ...node.node.metadata },
      ui_state: {
        ...node.node.ui_state,
        ...(!node.initialView || node.x !== node.initialView.x ? { x: node.x } : {}),
        ...(!node.initialView || node.y !== node.initialView.y ? { y: node.y } : {}),
        ...(!node.initialView || node.width !== node.initialView.width ? { width: node.width } : {}),
      },
      preserveUiState: true,
    }
  }
  const nodeKeys = new WeakMap<NodeView, ComputedRef<string>>()
  const savedNodeKeys = computed(() => options.workflowApp.value?.graphDocument.template.nodes.map(workflowDocumentKey) ?? [])
  // 只重算变化节点；第一个差异即可证明未保存，仍可在还原后恢复完整比较。
  const hasNodeChanges = computed(() => {
    if (!options.workflowApp.value || !options.liteGraphAdapter.value) return false
    const nodes = options.graphNodes.value
    const saved = savedNodeKeys.value
    if (nodes.length !== saved.length) return true
    return nodes.some((node, index) => {
      let key = nodeKeys.get(node)
      if (!key) {
        key = computed(() => workflowDocumentKey(snapshotNodeToGraphNode(createNodeSnapshot(node))))
        nodeKeys.set(node, key)
      }
      return key.value !== saved[index]
    })
  })
  function createCanvasSnapshot(): WorkflowCanvasGraphSnapshot {
    return {
      nodes: options.graphNodes.value.map(createNodeSnapshot),
      edges: options.graphEdges.value.map((edge) => ({ ...edge, metadata: { ...edge.metadata } })),
      template_inputs: options.templateInputs.value.map((input) => ({ ...input, metadata: { ...input.metadata } })),
      template_outputs: options.templateOutputs.value.map((output) => ({ ...output, metadata: { ...output.metadata } })),
      groups: options.graphGroups.value.map((group) => ({
        ...group,
        rect: { ...group.rect },
        member_node_ids: [...group.member_node_ids],
        member_note_ids: [...group.member_note_ids],
        metadata: { ...group.metadata },
      })),
      notes: options.graphNotes.value.map((note) => ({
        ...note,
        rect: { ...note.rect },
        metadata: { ...note.metadata },
      })),
    }
  }

  function buildCurrentTemplate(): WorkflowGraphTemplate | null {
    const sourceTemplate = options.workflowApp.value?.graphDocument.template
    if (!sourceTemplate) return null
    const snapshot = createCanvasSnapshot()
    const template = options.liteGraphAdapter.value?.exportTemplate(sourceTemplate, snapshot) ?? sourceTemplate
    return cloneWorkflowJson(options.applyNewWorkflowTemplateSettings(template))
  }

  function buildCurrentApplication(template: WorkflowGraphTemplate): FlowApplication | null {
    const sourceApplication = options.workflowApp.value?.applicationDocument.application
    if (!sourceApplication) return null
    return cloneWorkflowJson({
      ...options.buildNewWorkflowApplicationPatch(sourceApplication, template),
      bindings: options.applicationBindingsDraft.value.map((binding) => ({
        ...binding,
        config: { ...binding.config },
        metadata: { ...binding.metadata },
      })),
      metadata: options.writeBoundaryPositionsToMetadata(sourceApplication.metadata),
    })
  }

  return {
    hasNodeChanges,
    createCanvasSnapshot,
    buildCurrentTemplate,
    buildCurrentApplication,
  }
}
