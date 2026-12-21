import { computed, isReactive, type ComputedRef, type Ref } from 'vue'

import type { WorkflowBoundaryNodeView } from '../bindings/useWorkflowBoundaryNodes'
import type { WorkflowConnectionDraftState, WorkflowPortDirection } from '../canvas/useWorkflowPortConnections'
import { findNodeParameterInputBindingByPort, readRegularNodeInputPorts } from '../parameters/parameter-input-bindings'
import { cloudResourceFieldHeight } from '../parameters/cloud-resource-fields'
import type { WidgetLayout } from './extension-widget-layout'
import type { FlowApplicationBinding, NodeDefinition, NodeParameterUiField, NodePortDefinition, WorkflowGraphEdge, WorkflowGraphInput, WorkflowGraphNode, WorkflowGraphOutput } from '../types'

export interface WorkflowGraphGeometryNodeView {
  node: WorkflowGraphNode
  definition: NodeDefinition | null
  x: number
  y: number
  width: number
  inputs: NodePortDefinition[]
  outputs: NodePortDefinition[]
}

export interface WorkflowGraphLinkView {
  linkKind: 'edge' | 'template-input' | 'template-output'
  edgeId: string
  edge: WorkflowGraphEdge | null
  sourceX: number
  sourceY: number
  targetX: number
  targetY: number
  bindingId?: string
  templatePortId?: string
}

export interface WorkflowGraphGeometryLayout {
  nodeHeaderHeight: number
  portRowHeight: number
  portInsetX: number
  nodePreviewFrameHeight: number
  nodePreviewImageHeight: number
  nodePreviewDataHeight: number
  nodePreviewGalleryColumns: number
  nodePreviewGalleryItemHeight: number
  nodePreviewGalleryGap: number
  nodeWidgetRowHeight: number
  nodeJsonWidgetRowHeight: number
  nodeWidgetGap: number
  nodeWidgetPaddingTop: number
  nodeWidgetPaddingBottom: number
}

interface WorkflowGraphPreviewDisplay {
  kind: string
  galleryItems?: unknown[]
}

export interface WorkflowGraphGeometryOptions<NodeView extends WorkflowGraphGeometryNodeView> {
  graphNodes: Ref<NodeView[]>
  graphEdges: Ref<WorkflowGraphEdge[]>
  templateInputs: Ref<WorkflowGraphInput[]>
  templateOutputs: Ref<WorkflowGraphOutput[]>
  appBoundaryNodes: ComputedRef<WorkflowBoundaryNodeView[]>
  appInputBindings: ComputedRef<FlowApplicationBinding[]>
  appOutputBindings: ComputedRef<FlowApplicationBinding[]>
  templateInputById: ComputedRef<Map<string, WorkflowGraphInput>>
  templateOutputById: ComputedRef<Map<string, WorkflowGraphOutput>>
  connectionDraft: Ref<WorkflowConnectionDraftState | null>
  readPreviewDisplay: (nodeId: string) => WorkflowGraphPreviewDisplay | null
  readParameterFields: (node: NodeView) => NodeParameterUiField[]
  readWidgetLayout?: (node: NodeView, fields: NodeParameterUiField[]) => WidgetLayout | undefined
  isJsonParameter: (field: NodeParameterUiField) => boolean
  boundaryPortX: (boundary: WorkflowBoundaryNodeView) => number
  boundaryPortY: (boundary: WorkflowBoundaryNodeView, bindingId: string) => number
  layout: WorkflowGraphGeometryLayout
  clampNumber: (value: number, minValue: number, maxValue: number) => number
}

export function useWorkflowGraphGeometry<NodeView extends WorkflowGraphGeometryNodeView>(options: WorkflowGraphGeometryOptions<NodeView>) {
  // 节点位置变化只重算连线坐标；节点索引只依赖成员和 ID。
  const nodesById = computed(() => new Map(options.graphNodes.value.map(node => [node.node.node_id, node])))
  // 每条边只订阅自己的端点；移动一个节点不再重算其余边的参数端口布局。
  const edgeLinks = new WeakMap<WorkflowGraphEdge, ComputedRef<WorkflowGraphLinkView | null>>()
  // 画布范围、节点、分组和定位共用高度；坐标移动不影响参数与预览的高度。
  const nodeHeights = new WeakMap<NodeView, ComputedRef<number>>()
  // 端口渲染共用连接索引，避免每个端口重复扫描全部连线。
  const connectedPorts = computed(() => {
    const input = new Map<string, Set<string>>()
    const output = new Map<string, Set<string>>()
    function add(index: Map<string, Set<string>>, nodeId: string, port: string): void {
      let ports = index.get(nodeId)
      if (!ports) index.set(nodeId, ports = new Set())
      ports.add(port)
    }
    for (const edge of options.graphEdges.value) {
      add(input, edge.target_node_id, edge.target_port)
      add(output, edge.source_node_id, edge.source_port)
    }
    for (const port of options.templateInputs.value) add(input, port.target_node_id, port.target_port)
    for (const port of options.templateOutputs.value) add(output, port.source_node_id, port.source_port)
    return { input, output }
  })
  const graphLinks = computed(() => buildGraphLinks(options.graphEdges.value))
  const draftLinkPath = computed(() => options.connectionDraft.value ? linkPath(buildDraftLink(options.connectionDraft.value)) : '')

  function nodeVisualHeight(node: NodeView): number {
    // 普通对象没有依赖追踪，保留每次按当前内容计算的行为。
    if (!isReactive(node)) return calculateNodeVisualHeight(node)
    let height = nodeHeights.get(node)
    if (!height) {
      height = computed(() => calculateNodeVisualHeight(node))
      nodeHeights.set(node, height)
    }
    return height.value
  }

  function calculateNodeVisualHeight(node: NodeView): number {
    const fields = options.readParameterFields(node)
    const regularInputs = readRegularNodeInputPorts(node.definition, node.inputs, fields)
    const portRowCount = Math.max(regularInputs.length, node.outputs.length)
    const widgetHeight = readNodeWidgetHeight(node)
    const previewHeight = readNodePreviewHeight(node.node.node_id)
    const footerHeight = previewHeight > 0 ? 0 : 22
    return Math.max(116, options.layout.nodeHeaderHeight + portRowCount * options.layout.portRowHeight + widgetHeight + previewHeight + footerHeight)
  }

  function portY(node: NodeView, portName: string, direction: WorkflowPortDirection): number {
    const fields = options.readParameterFields(node)
    const parameterBinding = direction === 'input'
      ? findNodeParameterInputBindingByPort(node.definition, portName)
      : null
    const parameterIndex = parameterBinding
      ? fields.findIndex((field) => field.parameter_name === parameterBinding.parameter_name)
      : -1
    if (parameterIndex >= 0) {
      const center = options.readWidgetLayout?.(node, fields)?.portCenters.get(portName)
      if (center !== undefined) return node.y + center
      const regularInputs = readRegularNodeInputPorts(node.definition, node.inputs, fields)
      const portRowCount = Math.max(regularInputs.length, node.outputs.length)
      const priorFieldHeight = fields.slice(0, parameterIndex).reduce(
        (total, field) => total + readParameterFieldHeight(field) + options.layout.nodeWidgetGap,
        0,
      )
      return node.y
        + options.layout.nodeHeaderHeight
        + portRowCount * options.layout.portRowHeight
        + options.layout.nodeWidgetPaddingTop
        + priorFieldHeight
        + readParameterFieldHeight(fields[parameterIndex]) / 2
    }
    const ports = direction === 'input'
      ? readRegularNodeInputPorts(node.definition, node.inputs, fields)
      : node.outputs
    const index = Math.max(ports.findIndex((port) => port.name === portName), 0)
    return node.y + options.layout.nodeHeaderHeight + index * options.layout.portRowHeight + options.layout.portRowHeight / 2
  }

  function portX(node: NodeView, direction: WorkflowPortDirection): number {
    return direction === 'input' ? node.x + options.layout.portInsetX : node.x + node.width - options.layout.portInsetX
  }

  function isPortConnected(nodeId: string, portName: string, direction: WorkflowPortDirection): boolean {
    return connectedPorts.value[direction].get(nodeId)?.has(portName) ?? false
  }

  function buildDraftLink(draft: WorkflowConnectionDraftState): WorkflowGraphLinkView {
    const sourceX = draft.anchorDirection === 'output' ? draft.anchorX : draft.pointerX
    const sourceY = draft.anchorDirection === 'output' ? draft.anchorY : draft.pointerY
    const targetX = draft.anchorDirection === 'input' ? draft.anchorX : draft.pointerX
    const targetY = draft.anchorDirection === 'input' ? draft.anchorY : draft.pointerY
    return {
      edgeId: 'draft',
      linkKind: 'edge',
      edge: {
        edge_id: 'draft',
        source_node_id: draft.anchorDirection === 'output' ? draft.anchorNodeId : '',
        source_port: draft.anchorDirection === 'output' ? draft.anchorPort : '',
        target_node_id: draft.anchorDirection === 'input' ? draft.anchorNodeId : '',
        target_port: draft.anchorDirection === 'input' ? draft.anchorPort : '',
        metadata: {},
      },
      sourceX,
      sourceY,
      targetX,
      targetY,
    }
  }

  function linkPath(link: WorkflowGraphLinkView): string {
    const control = linkControlPoints(link)
    return `M ${link.sourceX} ${link.sourceY} C ${control.sourceControlX} ${control.sourceControlY}, ${control.targetControlX} ${control.targetControlY}, ${link.targetX} ${link.targetY}`
  }

  function linkPointAt(link: WorkflowGraphLinkView, progress: number): { x: number; y: number } {
    const control = linkControlPoints(link)
    const t = options.clampNumber(progress, 0, 1)
    const inverse = 1 - t
    return {
      x: inverse ** 3 * link.sourceX + 3 * inverse ** 2 * t * control.sourceControlX + 3 * inverse * t ** 2 * control.targetControlX + t ** 3 * link.targetX,
      y: inverse ** 3 * link.sourceY + 3 * inverse ** 2 * t * control.sourceControlY + 3 * inverse * t ** 2 * control.targetControlY + t ** 3 * link.targetY,
    }
  }

  function readNodeWidgetHeight(node: NodeView): number {
    const fields = options.readParameterFields(node)
    if (fields.length === 0) return 0
    const measured = options.readWidgetLayout?.(node, fields)
    if (measured) return measured.height
    const editorsHeight = fields.reduce((total, field) => total + readParameterFieldHeight(field), 0)
    return options.layout.nodeWidgetPaddingTop
      + editorsHeight
      + Math.max(fields.length - 1, 0) * options.layout.nodeWidgetGap
      + options.layout.nodeWidgetPaddingBottom
  }

  function readParameterFieldHeight(field: NodeParameterUiField): number {
    const cloudHeight = cloudResourceFieldHeight(field.json_schema)
    if (cloudHeight !== null) return cloudHeight
    return options.isJsonParameter(field)
      ? options.layout.nodeJsonWidgetRowHeight
      : options.layout.nodeWidgetRowHeight
  }

  function readNodePreviewHeight(nodeId: string): number {
    const display = options.readPreviewDisplay(nodeId)
    if (!display) return 0
    if (display.kind === 'gallery') {
      const galleryItemCount = Array.isArray(display.galleryItems) ? display.galleryItems.length : 0
      const rowCount = Math.max(1, Math.ceil(Math.max(galleryItemCount, 1) / options.layout.nodePreviewGalleryColumns))
      return options.layout.nodePreviewFrameHeight + rowCount * options.layout.nodePreviewGalleryItemHeight + Math.max(0, rowCount - 1) * options.layout.nodePreviewGalleryGap
    }
    if (display.kind === 'table' || display.kind === 'value') return options.layout.nodePreviewDataHeight
    return options.layout.nodePreviewImageHeight
  }

  function buildGraphLinks(edges: WorkflowGraphEdge[]): WorkflowGraphLinkView[] {
    return [
      ...buildGraphEdgeLinks(edges),
      ...buildTemplateInputLinks(),
      ...buildTemplateOutputLinks(),
    ]
  }

  function buildGraphEdgeLinks(edges: WorkflowGraphEdge[]): WorkflowGraphLinkView[] {
    return edges.flatMap((edge) => {
      let cached = edgeLinks.get(edge)
      if (!cached) {
        cached = computed(() => {
          const sourceNode = nodesById.value.get(edge.source_node_id)
          const targetNode = nodesById.value.get(edge.target_node_id)
          if (!sourceNode || !targetNode) return null
          return {
            linkKind: 'edge' as const,
            edgeId: edge.edge_id,
            edge,
            sourceX: portX(sourceNode, 'output'),
            sourceY: portY(sourceNode, edge.source_port, 'output'),
            targetX: portX(targetNode, 'input'),
            targetY: portY(targetNode, edge.target_port, 'input'),
          }
        })
        edgeLinks.set(edge, cached)
      }
      const link = cached.value
      return link ? [link] : []
    })
  }

  function buildTemplateInputLinks(): WorkflowGraphLinkView[] {
    const entryBoundary = options.appBoundaryNodes.value.find((boundary) => boundary.kind === 'entry')
    if (!entryBoundary) return []
    return options.appInputBindings.value.flatMap((binding) => {
      const templateInput = options.templateInputById.value.get(binding.template_port_id)
      const targetNode = templateInput ? nodesById.value.get(templateInput.target_node_id) : null
      if (!templateInput || !targetNode) return []
      return [{
        linkKind: 'template-input' as const,
        edgeId: `template-input-${binding.binding_id}`,
        edge: null,
        sourceX: options.boundaryPortX(entryBoundary),
        sourceY: options.boundaryPortY(entryBoundary, binding.binding_id),
        targetX: portX(targetNode, 'input'),
        targetY: portY(targetNode, templateInput.target_port, 'input'),
        bindingId: binding.binding_id,
        templatePortId: templateInput.input_id,
      }]
    })
  }

  function buildTemplateOutputLinks(): WorkflowGraphLinkView[] {
    const resultBoundary = options.appBoundaryNodes.value.find((boundary) => boundary.kind === 'result')
    if (!resultBoundary) return []
    return options.appOutputBindings.value.flatMap((binding) => {
      const templateOutput = options.templateOutputById.value.get(binding.template_port_id)
      const sourceNode = templateOutput ? nodesById.value.get(templateOutput.source_node_id) : null
      if (!templateOutput || !sourceNode) return []
      return [{
        linkKind: 'template-output' as const,
        edgeId: `template-output-${binding.binding_id}`,
        edge: null,
        sourceX: portX(sourceNode, 'output'),
        sourceY: portY(sourceNode, templateOutput.source_port, 'output'),
        targetX: options.boundaryPortX(resultBoundary),
        targetY: options.boundaryPortY(resultBoundary, binding.binding_id),
        bindingId: binding.binding_id,
        templatePortId: templateOutput.output_id,
      }]
    })
  }

  function linkControlPoints(link: WorkflowGraphLinkView): { sourceControlX: number; sourceControlY: number; targetControlX: number; targetControlY: number } {
    const distanceX = link.targetX - link.sourceX
    const distanceY = Math.abs(link.targetY - link.sourceY)
    const distanceFactor = distanceX < 0 ? 0.26 : 0.34
    const minControlOffset = distanceX < 0 ? 40 : 48
    const maxControlOffset = distanceX < 0 ? 132 : 180
    const shortDistanceOffset = Math.max(Math.abs(distanceX), distanceY) * distanceFactor
    const controlOffset = options.clampNumber(shortDistanceOffset, minControlOffset, maxControlOffset)
    return {
      sourceControlX: link.sourceX + controlOffset,
      sourceControlY: link.sourceY,
      targetControlX: link.targetX - controlOffset,
      targetControlY: link.targetY,
    }
  }

  return {
    graphLinks,
    draftLinkPath,
    nodeVisualHeight,
    portX,
    portY,
    isPortConnected,
    linkPath,
    linkPointAt,
  }
}
