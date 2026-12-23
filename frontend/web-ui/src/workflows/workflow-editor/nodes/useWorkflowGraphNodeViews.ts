import { isLegacyOperation } from '../node-roles'
import { computed, type Ref } from 'vue'

import { cloneWorkflowJson } from '../documents/workflow-app-document'
import type {
  NodeDefinition,
  NodePortDefinition,
  WorkflowGraphEdge,
  WorkflowGraphNode,
  WorkflowNodeCatalogResponse,
} from '../types'

export interface WorkflowGraphNodeView {
  node: WorkflowGraphNode
  definition: NodeDefinition | null
  title: string
  x: number
  y: number
  width: number
  initialView?: { x: number; y: number; width: number }
  inputs: NodePortDefinition[]
  outputs: NodePortDefinition[]
}

export interface WorkflowGraphNodeViewsOptions {
  nodeCatalog: Ref<WorkflowNodeCatalogResponse | null>
  graphEdges: Ref<WorkflowGraphEdge[]>
}

interface WorkflowGraphNodePosition {
  x: number
  y: number
}

type InferredPortIndex = Record<'input' | 'output', Map<string, Set<string>>>

function hasStoredPosition(node: WorkflowGraphNode): boolean {
  const x = node.ui_state.x ?? node.ui_state.pos_x ?? node.ui_state.position_x
  const y = node.ui_state.y ?? node.ui_state.pos_y ?? node.ui_state.position_y
  return typeof x === 'number' && Number.isFinite(x) && typeof y === 'number' && Number.isFinite(y)
}

function readNumber(value: unknown, fallback: number): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback
}

function readNodePosition(
  node: WorkflowGraphNode,
  index: number,
  fallbackByNodeId: Map<string, WorkflowGraphNodePosition>,
): WorkflowGraphNodePosition {
  const rawX = node.ui_state.x ?? node.ui_state.pos_x ?? node.ui_state.position_x
  const rawY = node.ui_state.y ?? node.ui_state.pos_y ?? node.ui_state.position_y
  const fallback = fallbackByNodeId.get(node.node_id) ?? { x: 360 + (index % 3) * 280, y: 120 + Math.floor(index / 3) * 180 }
  return {
    x: readNumber(rawX, fallback.x),
    y: readNumber(rawY, fallback.y),
  }
}

function buildFallbackPositions(
  nodes: WorkflowGraphNode[],
  edges: WorkflowGraphEdge[],
): Map<string, WorkflowGraphNodePosition> {
  const nodeIds = new Set(nodes.map((node) => node.node_id))
  const incomingCounts = new Map(nodes.map((node) => [node.node_id, 0]))
  const outgoingNodes = new Map(nodes.map((node) => [node.node_id, [] as string[]]))
  for (const edge of edges) {
    if (!nodeIds.has(edge.source_node_id) || !nodeIds.has(edge.target_node_id)) continue
    outgoingNodes.get(edge.source_node_id)?.push(edge.target_node_id)
    incomingCounts.set(edge.target_node_id, (incomingCounts.get(edge.target_node_id) ?? 0) + 1)
  }

  const queue = nodes.filter((node) => (incomingCounts.get(node.node_id) ?? 0) === 0).map((node) => node.node_id)
  const depthByNodeId = new Map(nodes.map((node) => [node.node_id, 0]))
  for (let head = 0; head < queue.length; head++) {
    const nodeId = queue[head]
    if (!nodeId) continue
    const nextDepth = (depthByNodeId.get(nodeId) ?? 0) + 1
    for (const targetNodeId of outgoingNodes.get(nodeId) ?? []) {
      depthByNodeId.set(targetNodeId, Math.max(depthByNodeId.get(targetNodeId) ?? 0, nextDepth))
      incomingCounts.set(targetNodeId, (incomingCounts.get(targetNodeId) ?? 1) - 1)
      if ((incomingCounts.get(targetNodeId) ?? 0) === 0) {
        queue.push(targetNodeId)
      }
    }
  }

  const columns = new Map<number, WorkflowGraphNode[]>()
  for (const node of nodes) {
    const depth = depthByNodeId.get(node.node_id) ?? 0
    const columnNodes = columns.get(depth) ?? []
    columnNodes.push(node)
    columns.set(depth, columnNodes)
  }

  const positions = new Map<string, WorkflowGraphNodePosition>()
  for (const [depth, columnNodes] of columns) {
    columnNodes.forEach((node, rowIndex) => {
      positions.set(node.node_id, { x: 360 + depth * 320, y: 120 + rowIndex * 230 })
    })
  }
  return positions
}

function inferPortsFromEdges(
  node: WorkflowGraphNode,
  direction: 'input' | 'output',
  graphEdges: WorkflowGraphEdge[],
  portIndex?: InferredPortIndex,
): NodePortDefinition[] {
  const edgeNames = portIndex?.[direction].get(node.node_id) ?? new Set<string>()
  if (!portIndex) {
    for (const edge of graphEdges) {
      if (direction === 'input' && edge.target_node_id === node.node_id) {
        edgeNames.add(edge.target_port)
      }
      if (direction === 'output' && edge.source_node_id === node.node_id) {
        edgeNames.add(edge.source_port)
      }
    }
  }
  return [...edgeNames].map((name) => ({
    name,
    display_name: name,
    payload_type_id: '',
    description: '',
    required: true,
    multiple: false,
    metadata: {},
  }))
}

/** 批量加载共用一次连线扫描；索引只在本次构建内使用，避免编辑后的旧缓存。 */
function indexInferredPorts(edges: WorkflowGraphEdge[]): InferredPortIndex {
  const index: InferredPortIndex = { input: new Map(), output: new Map() }
  function add(direction: 'input' | 'output', nodeId: string, port: string): void {
    let names = index[direction].get(nodeId)
    if (!names) index[direction].set(nodeId, names = new Set())
    names.add(port)
  }
  for (const edge of edges) {
    add('input', edge.target_node_id, edge.target_port)
    add('output', edge.source_node_id, edge.source_port)
  }
  return index
}

export function buildDefaultGraphNodeWidth(definition: NodeDefinition): number {
  if (definition.metadata?.device_resource_v1) return 304
  if (definition.metadata?.device_operation_v1) return 304
  return 256
}


export function useWorkflowGraphNodeViews(options: WorkflowGraphNodeViewsOptions) {
  const nodeDefinitionsById = computed(() => new Map((options.nodeCatalog.value?.node_definitions ?? []).map((definition) => [definition.node_type_id, definition])))
  const nodePickerDefinitions = computed(() => (
    options.nodeCatalog.value?.node_definitions ?? []
  ).filter((definition) => definition.metadata.palette_hidden !== true && !isLegacyOperation(definition.node_type_id)))

  function buildGraphNodeView(
    node: WorkflowGraphNode,
    index: number,
    fallbackByNodeId: Map<string, WorkflowGraphNodePosition>,
    edges = options.graphEdges.value,
    portIndex?: InferredPortIndex,
  ): WorkflowGraphNodeView {
    const definition = nodeDefinitionsById.value.get(node.node_type_id) ?? null
    const normalizedNode = cloneWorkflowJson(node)
    const position = readNodePosition(normalizedNode, index, fallbackByNodeId)
    const defaultWidth = definition ? buildDefaultGraphNodeWidth(definition) : 256
    return {
      node: normalizedNode,
      definition,
      title: definition?.display_name || normalizedNode.node_type_id,
      x: position.x,
      y: position.y,
      width: readNumber(normalizedNode.ui_state.width, defaultWidth),
      initialView: { ...position, width: readNumber(normalizedNode.ui_state.width, defaultWidth) },
      inputs: definition?.input_ports.length ? definition.input_ports : inferPortsFromEdges(normalizedNode, 'input', edges, portIndex),
      outputs: definition?.output_ports.length ? definition.output_ports : inferPortsFromEdges(normalizedNode, 'output', edges, portIndex),
    }
  }

  function buildGraphNodeViews(nodes: WorkflowGraphNode[], edges = options.graphEdges.value): WorkflowGraphNodeView[] {
    // 有任何缺失坐标时仍按整图计算原有布局，保留混合新旧节点的相对位置。
    const fallbackByNodeId = nodes.every(hasStoredPosition) ? new Map<string, WorkflowGraphNodePosition>() : buildFallbackPositions(nodes, edges)
    const needsInferredPorts = nodes.some(node => {
      const definition = nodeDefinitionsById.value.get(node.node_type_id)
      return !definition?.input_ports.length || !definition?.output_ports.length
    })
    const portIndex = needsInferredPorts ? indexInferredPorts(edges) : undefined
    return nodes.map((node, index) => buildGraphNodeView(node, index, fallbackByNodeId, edges, portIndex))
  }

  return {
    nodeDefinitionsById,
    nodePickerDefinitions,
    buildDefaultGraphNodeWidth,
    buildGraphNodeView,
    buildGraphNodeViews,
  }
}
