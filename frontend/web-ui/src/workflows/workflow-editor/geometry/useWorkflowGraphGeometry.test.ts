import { computed, ref } from 'vue'
import { describe, expect, it } from 'vitest'

import type { WorkflowBoundaryNodeView } from '../bindings/useWorkflowBoundaryNodes'
import type { NodeDefinition, NodeParameterUiField, NodePortDefinition, WorkflowGraphNode } from '../types'
import { useWorkflowGraphGeometry, type WorkflowGraphGeometryLayout, type WorkflowGraphGeometryOptions } from './useWorkflowGraphGeometry'

const imagePort: NodePortDefinition = {
  name: 'image',
  display_name: 'Image',
  payload_type_id: 'image-ref.v1',
  description: '',
  required: true,
  multiple: false,
  metadata: {},
}

const directoryPort: NodePortDefinition = {
  name: 'save_directory',
  display_name: 'Save Directory',
  payload_type_id: 'value.v1',
  description: '',
  required: false,
  multiple: false,
  metadata: {},
}

const outputPort: NodePortDefinition = {
  name: 'saved_image',
  display_name: 'Saved Image',
  payload_type_id: 'image-ref.v1',
  description: '',
  required: true,
  multiple: false,
  metadata: {},
}

const field: NodeParameterUiField = {
  parameter_name: 'save_directory',
  display_name: 'Save Directory',
  description: '',
  group_id: 'save',
  order: 1,
  required: false,
  hidden: false,
  readonly: false,
  default_value: '',
  enum_options: [],
  json_schema: { type: 'string' },
}

const definition: NodeDefinition = {
  format_id: 'amvision.node-definition.v1',
  node_type_id: 'core.io.image-save',
  display_name: 'Save Image',
  category: 'I/O',
  description: '',
  implementation_kind: 'core-node',
  runtime_kind: 'python-callable',
  input_ports: [imagePort, directoryPort],
  output_ports: [outputPort],
  parameter_schema: { type: 'object', properties: { save_directory: field.json_schema } },
  parameter_ui_schema: { groups: [], fields: [field] },
  parameter_input_bindings: [{ parameter_name: 'save_directory', input_port_name: 'save_directory' }],
  capability_tags: [],
  runtime_requirements: {},
  metadata: {},
}

const graphNode: WorkflowGraphNode = {
  node_id: 'save-image',
  node_type_id: definition.node_type_id,
  parameters: { save_directory: 'fallback' },
  enabled: true,
  ui_state: {},
  metadata: {},
}

const node = {
  node: graphNode,
  definition,
  x: 200,
  y: 100,
  width: 256,
  inputs: definition.input_ports,
  outputs: definition.output_ports,
}

const layout: WorkflowGraphGeometryLayout = {
  nodeHeaderHeight: 60,
  portRowHeight: 30,
  portInsetX: 18,
  nodePreviewFrameHeight: 28,
  nodePreviewImageHeight: 140,
  nodePreviewDataHeight: 176,
  nodePreviewGalleryColumns: 2,
  nodePreviewGalleryItemHeight: 72,
  nodePreviewGalleryGap: 6,
  nodeWidgetRowHeight: 34,
  nodeJsonWidgetRowHeight: 126,
  nodeWidgetGap: 6,
  nodeWidgetPaddingTop: 6,
  nodeWidgetPaddingBottom: 10,
}

function createGeometry(overrides: Partial<WorkflowGraphGeometryOptions<typeof node>> = {}) {
  const options: WorkflowGraphGeometryOptions<typeof node> = {
    graphNodes: ref([structuredClone(node), { ...structuredClone(node), node: { ...graphNode, node_id: 'target' }, x: 500 }]),
    graphEdges: ref([{ edge_id: 'edge', source_node_id: 'save-image', source_port: 'saved_image', target_node_id: 'target', target_port: 'image', metadata: {} }]),
    templateInputs: ref([]), templateOutputs: ref([]),
    appBoundaryNodes: computed(() => []), appInputBindings: computed(() => []), appOutputBindings: computed(() => []),
    templateInputById: computed(() => new Map()), templateOutputById: computed(() => new Map()),
    connectionDraft: ref(null), readPreviewDisplay: () => null, readParameterFields: () => [field],
    isJsonParameter: () => false, boundaryPortX: () => 0, boundaryPortY: () => 0,
    layout, clampNumber: (value, min, max) => Math.min(Math.max(value, min), max),
    ...overrides,
  }
  return { options, geometry: useWorkflowGraphGeometry(options) }
}

describe('图节点与连接索引', () => {
  it('异步扩展改变大小只影响对应节点高度和参数端口，拖动保留原始偏移', () => {
    const measured = ref<{ height: number; portCenters: Map<string, number> }>()
    const { geometry, options } = createGeometry({
      readWidgetLayout: item => item.node.node_id === 'target' ? measured.value : undefined,
    })
    const [source, target] = options.graphNodes.value
    options.graphEdges.value[0].target_port = 'save_directory'
    expect(geometry.nodeVisualHeight(target)).toBe(162)
    measured.value = { height: 184, portCenters: new Map([['save_directory', 155]]) }
    expect(geometry.nodeVisualHeight(target)).toBe(296)
    expect(geometry.nodeVisualHeight(source)).toBe(162)
    expect(geometry.graphLinks.value[0].targetY).toBe(255)
    target.y += 30
    expect(geometry.graphLinks.value[0].targetY).toBe(285)
    expect(geometry.portY(target, 'image', 'input')).toBe(205)
    measured.value = undefined
    expect(geometry.graphLinks.value[0].targetY).toBe(243)
    expect(geometry.nodeVisualHeight(target)).toBe(162)
  })

  it('拖动、重连、删除与替换图节点后连线坐标保持实时更新', () => {
    const { options, geometry } = createGeometry()
    expect(geometry.graphLinks.value[0]).toMatchObject({ sourceX: 438, targetX: 518 })
    options.graphNodes.value[0].x = 300
    expect(geometry.graphLinks.value[0].sourceX).toBe(538)
    options.graphEdges.value[0].source_node_id = 'target'
    expect(geometry.graphLinks.value[0].sourceX).toBe(738)
    options.graphNodes.value.splice(1, 1)
    expect(geometry.graphLinks.value).toEqual([])
    options.graphNodes.value = [{ ...structuredClone(node), node: { ...graphNode, node_id: 'target' }, x: 900 }]
    expect(geometry.graphLinks.value[0]).toMatchObject({ sourceX: 1138, targetX: 918 })
    options.graphNodes.value[0].node.node_id = 'renamed'
    expect(geometry.graphLinks.value).toEqual([])
  })

  it('删除重复连线、修改端口和修改模板边界后连接状态不残留', () => {
    const { options, geometry } = createGeometry()
    expect(geometry.isPortConnected('target', 'image', 'input')).toBe(true)
    expect(geometry.isPortConnected('target', 'image', 'output')).toBe(false)
    options.graphEdges.value.push({ ...options.graphEdges.value[0], edge_id: 'duplicate' })
    options.graphEdges.value.shift()
    expect(geometry.isPortConnected('target', 'image', 'input')).toBe(true)
    options.graphEdges.value[0].target_port = 'save_directory'
    expect(geometry.isPortConnected('target', 'image', 'input')).toBe(false)
    expect(geometry.isPortConnected('target', 'save_directory', 'input')).toBe(true)
    options.templateInputs.value.push({ input_id: 'input', display_name: '', payload_type_id: 'image-ref.v1', target_node_id: 'target', target_port: 'image', required: true, metadata: {} })
    options.templateOutputs.value.push({ output_id: 'output', display_name: '', payload_type_id: 'image-ref.v1', source_node_id: 'target', source_port: 'saved_image', metadata: {} })
    options.graphEdges.value = []
    expect(geometry.isPortConnected('target', 'save_directory', 'input')).toBe(false)
    expect(geometry.isPortConnected('target', 'image', 'input')).toBe(true)
    expect(geometry.isPortConnected('target', 'saved_image', 'output')).toBe(true)
    options.templateInputs.value[0].target_node_id = 'save-image'
    options.templateOutputs.value = []
    expect(geometry.isPortConnected('target', 'image', 'input')).toBe(false)
    expect(geometry.isPortConnected('save-image', 'image', 'input')).toBe(true)
    expect(geometry.isPortConnected('target', 'saved_image', 'output')).toBe(false)
  })

  it('相同字符组成的不同节点和端口不会串联', () => {
    const { options, geometry } = createGeometry()
    options.graphEdges.value = [{ edge_id: 'edge', source_node_id: 'a:b', source_port: 'c', target_node_id: 'a', target_port: 'b:c', metadata: {} }]
    expect(geometry.isPortConnected('a:b', 'c', 'output')).toBe(true)
    expect(geometry.isPortConnected('a', 'b:c', 'output')).toBe(false)
    expect(geometry.isPortConnected('a', 'b:c', 'input')).toBe(true)
  })

  it('500 节点拖动只重算相邻连线，并保留其他连线对象', () => {
    let idReads = 0
    let fieldReads = 0
    const nodes = Array.from({ length: 500 }, (_, index) => ({
      ...node, node: { ...graphNode, get node_id() { idReads++; return `n${index}` } }, x: index * 300,
    }))
    const edges = Array.from({ length: 499 }, (_, index) => ({
      edge_id: `e${index}`, source_node_id: `n${index}`, source_port: 'saved_image',
      target_node_id: `n${index + 1}`, target_port: 'image', metadata: {},
    }))
    const { options, geometry } = createGeometry({ graphNodes: ref(nodes), graphEdges: ref(edges),
      readParameterFields: () => { fieldReads++; return [field] } })
    expect(geometry.graphLinks.value).toHaveLength(499)
    expect(idReads).toBeLessThan(500 * 4)
    expect(fieldReads).toBe(998)
    const unaffected = geometry.graphLinks.value[250]
    idReads = 0
    fieldReads = 0
    options.graphNodes.value[0].x = 50
    expect(geometry.graphLinks.value[0].sourceX).toBe(288)
    expect(idReads).toBeLessThan(20)
    expect(fieldReads).toBe(2)
    expect(geometry.graphLinks.value[250]).toBe(unaffected)
    fieldReads = 0
    options.graphNodes.value[100].y += 20
    expect(geometry.graphLinks.value[99].targetY).toBe(195)
    expect(geometry.graphLinks.value[100].sourceY).toBe(195)
    expect(fieldReads).toBe(4)
    expect(geometry.graphLinks.value[250]).toBe(unaffected)
  })

  it('参数端口布局、宽度、同 ID 节点替换和边替换不会沿用旧坐标', () => {
    const fields = ref([structuredClone(field)])
    const { options, geometry } = createGeometry({ readParameterFields: () => fields.value })
    options.graphEdges.value[0].target_port = 'save_directory'
    expect(geometry.graphLinks.value[0].targetY).toBe(213)
    fields.value.unshift({ ...structuredClone(field), parameter_name: 'extra' })
    expect(geometry.graphLinks.value[0].targetY).toBe(253)
    options.graphNodes.value[0].width += 40
    expect(geometry.graphLinks.value[0].sourceX).toBe(478)
    options.graphNodes.value[1] = { ...structuredClone(node), node: { ...graphNode, node_id: 'target' }, y: 200 }
    expect(geometry.graphLinks.value[0].targetY).toBe(353)
    const original = geometry.graphLinks.value[0]
    options.graphEdges.value = [{ ...options.graphEdges.value[0], target_port: 'image' }]
    expect(geometry.graphLinks.value[0]).not.toBe(original)
    expect(geometry.graphLinks.value[0].targetY).toBe(275)
    options.graphEdges.value[0].edge_id = 'renamed-edge'
    expect(geometry.graphLinks.value[0].edgeId).toBe('renamed-edge')
  })
})

describe('useWorkflowGraphGeometry parameter input positions', () => {
  it('500 节点重复读取高度与拖动不再重算参数布局', () => {
    let fieldReads = 0
    const nodes = ref(Array.from({ length: 500 }, (_, i) => ({ ...structuredClone(node), node: { ...structuredClone(graphNode), node_id: `height-${i}` } })))
    const { geometry } = createGeometry({ graphNodes: nodes, graphEdges: ref([]), readParameterFields: () => { fieldReads++; return [field] } })
    expect(nodes.value.map(geometry.nodeVisualHeight)).toEqual(Array(500).fill(162))
    expect(fieldReads).toBe(1000)
    fieldReads = 0
    nodes.value[0].x += 20
    nodes.value[0].y += 20
    expect(nodes.value.map(geometry.nodeVisualHeight)).toEqual(Array(500).fill(162))
    expect(fieldReads).toBe(0)
    nodes.value[250].outputs.push({ ...outputPort, name: 'second' })
    expect(geometry.nodeVisualHeight(nodes.value[250])).toBe(192)
    expect(fieldReads).toBe(2)
    nodes.value.map(geometry.nodeVisualHeight)
    expect(fieldReads).toBe(2)
  })

  it('预览画廊、JSON 控件和参数可见性变化仍立即更新高度', () => {
    const fields = ref([structuredClone(field)])
    const preview = ref<{ kind: string; galleryItems?: unknown[] } | null>(null)
    const { options, geometry } = createGeometry({
      readPreviewDisplay: () => preview.value,
      readParameterFields: n => n.node.parameters.show === false ? [] : fields.value,
      isJsonParameter: f => f.json_schema.type === 'object',
    })
    const target = options.graphNodes.value[0]
    expect(geometry.nodeVisualHeight(target)).toBe(162)
    preview.value = { kind: 'gallery', galleryItems: ['a'] }
    expect(geometry.nodeVisualHeight(target)).toBe(240)
    preview.value.galleryItems!.push('b', 'c')
    expect(geometry.nodeVisualHeight(target)).toBe(318)
    fields.value[0].json_schema.type = 'object'
    expect(geometry.nodeVisualHeight(target)).toBe(410)
    target.node.parameters.show = false
    expect(geometry.nodeVisualHeight(target)).toBe(298)
    preview.value = null
    expect(geometry.nodeVisualHeight(target)).toBe(142)
    target.node.parameters.show = true
    expect(geometry.nodeVisualHeight(target)).toBe(254)
    const replacement = { ...structuredClone(node), node: { ...structuredClone(graphNode), node_id: target.node.node_id } }
    options.graphNodes.value[0] = replacement
    expect(geometry.nodeVisualHeight(options.graphNodes.value[0])).toBe(254)
  })

  it('普通非响应式节点仍按当前端口计算高度', () => {
    const { geometry } = createGeometry()
    const plain = structuredClone(node)
    expect(geometry.nodeVisualHeight(plain)).toBe(162)
    plain.outputs.push({ ...outputPort, name: 'extra' })
    expect(geometry.nodeVisualHeight(plain)).toBe(192)
  })

  it('参数端口连接到对应控件中心，且不会重复占用普通端口行', () => {
    const geometry = useWorkflowGraphGeometry({
      graphNodes: ref([node]),
      graphEdges: ref([]),
      templateInputs: ref([]),
      templateOutputs: ref([]),
      appBoundaryNodes: computed(() => [] as WorkflowBoundaryNodeView[]),
      appInputBindings: computed(() => []),
      appOutputBindings: computed(() => []),
      templateInputById: computed(() => new Map()),
      templateOutputById: computed(() => new Map()),
      connectionDraft: ref(null),
      readPreviewDisplay: () => null,
      readParameterFields: () => [field],
      isJsonParameter: () => false,
      boundaryPortX: () => 0,
      boundaryPortY: () => 0,
      layout,
      clampNumber: (value, minValue, maxValue) => Math.min(Math.max(value, minValue), maxValue),
    })

    expect(geometry.portY(node, 'image', 'input')).toBe(175)
    expect(geometry.portY(node, 'save_directory', 'input')).toBe(213)
    expect(geometry.portY(node, 'saved_image', 'output')).toBe(175)
    expect(geometry.nodeVisualHeight(node)).toBe(162)
  })
})
