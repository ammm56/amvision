import { displayRole } from '../node-roles'
import type { FlowApplication, NodeDefinition, WorkflowGraphNode, WorkflowGraphEdge, WorkflowJsonObject } from '../types'


export const WORKFLOW_APP_MODE_FORMAT = 'amvision.workflow-app-mode.v1' as const
export const WORKFLOW_APP_MODE_METADATA_KEY = 'app_mode'

export const GRID_FORMAT = 'amvision.workflow-app-mode.v2'
export const panelColumns = { quarter: 3, small: 4, medium: 6, wide: 8, 'three-quarters': 9, large: 12 } as const
export type WorkflowAppModeDisplaySize = keyof typeof panelColumns
export const panelSizes = Object.keys(panelColumns) as WorkflowAppModeDisplaySize[]

/** 编排缩略图与现场页共用同一折行规则，不改变保存的尺寸。 */
export function panelStyle(display: WorkflowAppModeDisplay) {
  const span = panelColumns[display.size]
  return {
    '--cols-4': span,
    '--cols-3': span === 3 ? 4 : span === 9 ? 8 : span,
    '--cols-2': span > 6 ? 12 : 6,
    '--panel-rows': display.rows ?? 1,
  }
}

export const panelWidths = { quarter: '1/4', small: '1/3', medium: '1/2', wide: '2/3', 'three-quarters': '3/4', large: '100%' } as const

export function needsGrid(display: Pick<WorkflowAppModeDisplay, 'size' | 'rows'>) {
  return !['small', 'medium', 'large'].includes(display.size) || (display.rows ?? 1) !== 1
}

export interface WorkflowAppModeDisplay {
  node_id: string
  output_port: string
  title: string
  size: WorkflowAppModeDisplaySize
  rows?: number
}

export interface WorkflowAppModeConfig {
  format_id: typeof WORKFLOW_APP_MODE_FORMAT | typeof GRID_FORMAT
  title: string
  displays: WorkflowAppModeDisplay[]
}

export interface AppWidget {
  kind: string
  parameters: WorkflowJsonObject
  interactive: boolean
  entryId?: string
}

/** 只在运行页生成，发布配置不携带代码或调用目标。 */
export interface RuntimeWidget extends AppWidget {
  extension?: {
    binding: import('@/platform/extensions/types').ExtensionBinding
    nodeId: string
    projectId: string
    send: (value: string | number | boolean) => Promise<boolean>
  }
}

export interface WorkflowAppModeDisplayCandidate extends WorkflowAppModeDisplay {
  renderer?: string
  widget?: AppWidget
  presentationSource?: { nodeId: string; title: string; enabled: boolean }
  resultSource?: {nodeId:string;title:string;enabled:boolean}
  connectedImages?: Array<{ nodeId: string; title: string; enabled: boolean }>
  node_type_id?: string
  node_title: string
  output_title: string
}

export interface WorkflowAppContractInput {
  binding_id: string
  template_port_id: string
  payload_type_id: string
  binding_kind: string
  required: boolean
  config: WorkflowJsonObject
  payload_schema: WorkflowJsonObject
  request_schema: WorkflowJsonObject
  allowed_media_types: string[]
  max_inline_bytes: number | null
  max_file_bytes: number | null
  max_files: number | null
  transports: string[]
  charset: string | null
}

export interface WorkflowAppContract {
  entry_routes_v2?: Array<{
    entry_id: string; kind: string; display_name: string; group_id: string; inputs: string[]; node_ids: string[]
  }>
  format_id: 'amvision.workflow-app-contract.v1'
  application_id: string
  inputs: WorkflowAppContractInput[]
  outputs: WorkflowJsonObject[]
}

/** 按 App Entry 的显式 binding 顺序排列发布契约输入，不依赖 Contract 内部序列化顺序。 */
export function orderWorkflowAppContractInputs(
  application: FlowApplication | null | undefined,
  contract: WorkflowAppContract | null | undefined,
): WorkflowAppContractInput[] {
  if (!contract) return []
  const inputsById = new Map(contract.inputs.map((input) => [input.binding_id, input]))
  const ordered: WorkflowAppContractInput[] = []
  for (const binding of application?.bindings ?? []) {
    if (binding.direction !== 'input') continue
    const input = inputsById.get(binding.binding_id)
    if (!input) continue
    ordered.push(input)
    inputsById.delete(binding.binding_id)
  }
  ordered.push(...contract.inputs.filter((input) => inputsById.has(input.binding_id)))
  return ordered
}

function isObject(value: unknown): value is WorkflowJsonObject {
  return Boolean(value && typeof value === 'object' && !Array.isArray(value))
}

function readText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function readSize(value: unknown): WorkflowAppModeDisplaySize | null {
  return panelSizes.find(size => size === value) ?? null
}

/** 读取编辑器 metadata 中的App Mode 配置，旧版不接受扩展尺寸。 */
export function readWorkflowAppModeConfig(metadata: WorkflowJsonObject): WorkflowAppModeConfig | null {
  const rawConfig = metadata[WORKFLOW_APP_MODE_METADATA_KEY]
  if (!isObject(rawConfig) || (rawConfig.format_id !== WORKFLOW_APP_MODE_FORMAT && rawConfig.format_id !== GRID_FORMAT) || !Array.isArray(rawConfig.displays)) return null
  const displays: WorkflowAppModeDisplay[] = []
  const identities = new Set<string>()
  for (const rawDisplay of rawConfig.displays) {
    if (!isObject(rawDisplay)) return null
    const nodeId = readText(rawDisplay.node_id)
    const outputPort = readText(rawDisplay.output_port)
    const displayTitle = readText(rawDisplay.title)
    const size = readSize(rawDisplay.size)
    const identity = `${nodeId}\u0000${outputPort}`
    if (!nodeId || !outputPort || displayTitle.length > 128 || !size || identities.has(identity)) return null
    if ('rows' in rawDisplay && ![1, 2, 3].some(n => rawDisplay.rows === n)) return null
    if (rawConfig.format_id === WORKFLOW_APP_MODE_FORMAT && ('rows' in rawDisplay || needsGrid({ size }))) return null
    identities.add(identity)
    if ('overlay' in rawDisplay) return null // 旧配置必须显式迁移，不能静默丢失绑定。
    displays.push({
      node_id: nodeId,
      output_port: outputPort,
      title: displayTitle,
      size,
      ...(typeof rawDisplay.rows === 'number' && rawDisplay.rows > 1 ? { rows: rawDisplay.rows } : {}),
    })
  }
  const title = readText(rawConfig.title)
  if (displays.length === 0 || title.length > 128) return null
  return {
    format_id: rawConfig.format_id,
    title,
    displays,
  }
}

/** 写入或移除 App Mode 配置，不修改 Application 其他 metadata。 */
export function writeWorkflowAppModeConfig(
  metadata: WorkflowJsonObject,
  config: WorkflowAppModeConfig | null,
): WorkflowJsonObject {
  const nextMetadata = { ...metadata }
  if (config === null) {
    delete nextMetadata[WORKFLOW_APP_MODE_METADATA_KEY]
    return nextMetadata
  }
  nextMetadata[WORKFLOW_APP_MODE_METADATA_KEY] = {
    format_id: config.displays.some(needsGrid) ? GRID_FORMAT : config.format_id,
    title: config.title.trim(),
    displays: config.displays.map((display) => ({
      node_id: display.node_id,
      output_port: display.output_port,
      title: display.title.trim(),
      size: display.size,
      ...(display.rows && display.rows > 1 ? { rows: display.rows } : {}),
    })),
  }
  return nextMetadata
}

/** 从当前画布生成可发布的 Preview 输出候选项。 */
export function buildWorkflowAppModeDisplayCandidates(
  nodes: WorkflowGraphNode[],
  definitionsById: Map<string, NodeDefinition>,
  edges: WorkflowGraphEdge[] = [],
): WorkflowAppModeDisplayCandidate[] {
  const candidates: WorkflowAppModeDisplayCandidate[] = []
  const nodesById = new Map(nodes.map(node => [node.node_id, node]))
  const nodeTitle = (node: WorkflowGraphNode): string => readText(node.ui_state?.title) || readText(node.parameters?.title)
    || definitionsById.get(node.node_type_id)?.display_name || node.node_id
  for (const node of nodes) {
    if (node.enabled === false) continue
    const definition = definitionsById.get(node.node_type_id)
    if (!definition?.capability_tags?.includes('ui.preview')) continue
    const renderer = displayRole(node.node_type_id, definition)
    const display = definition.metadata?.display_v1
    let widget: AppWidget | undefined
    if (isObject(display) && typeof display.widget === 'string') {
      const port = readText(display.event_input)
      widget = { kind: display.widget, parameters: node.parameters, interactive: Boolean(port) }
      const links = edges.filter(e => e.target_node_id === node.node_id && e.target_port === port)
      const link = links.length === 1 ? links[0] : undefined
      const entry = link && nodesById.get(link.source_node_id)
      if (port && entry?.node_type_id === 'core.event.sdk' && entry.enabled !== false && link?.source_port === 'value'
        && (!entry.parameters.target_node_id || entry.parameters.target_node_id === node.node_id)
        && !edges.some(e => e.source_node_id === entry.node_id && e !== link)) {
        widget.entryId = entry.node_id
      }
    }
    for (const output of definition.output_ports) {
      if (display && typeof display === 'object' && 'output' in display && display.output !== output.name) continue
      const edge = renderer === 'image-preview'
        ? edges.find(item => item.target_node_id === node.node_id && item.target_port === 'presentation') : undefined
      const source = edge ? nodesById.get(edge.source_node_id) : undefined
      const resultEdge=renderer === 'image-preview'?edges.find(item=>item.target_node_id===node.node_id&&item.target_port==='results'):undefined
      const resultSource=resultEdge?nodesById.get(resultEdge.source_node_id):undefined
      const connectedImages = ['value-display', 'value-preview'].includes(renderer) ? edges
        .filter(item => item.source_node_id === node.node_id && item.source_port === output.name && (item.target_port === 'presentation'||item.target_port==='results'))
        .map(item => nodesById.get(item.target_node_id))
        .filter((item): item is WorkflowGraphNode => !!item && displayRole(item.node_type_id, definitionsById.get(item.node_type_id)) === 'image-preview')
        .map(item => ({ nodeId: item.node_id, title: nodeTitle(item), enabled: item.enabled !== false })) : undefined
      candidates.push({
        ...(widget ? { widget } : {}),
        ...(resultEdge?{resultSource:{nodeId:resultEdge.source_node_id,title:resultSource?nodeTitle(resultSource):resultEdge.source_node_id,enabled:Boolean(resultSource&&resultSource.enabled!==false)}}:{}),
        ...(edge ? { presentationSource: { nodeId: edge.source_node_id, title: source ? nodeTitle(source) : edge.source_node_id, enabled: Boolean(source && source.enabled !== false) } } : {}),
        ...(connectedImages ? { connectedImages } : {}),
        ...(renderer ? { renderer } : {}),
        node_type_id: node.node_type_id,
        node_id: node.node_id,
        output_port: output.name,
        title: nodeTitle(node),
        size: 'medium',
        node_title: nodeTitle(node),
        output_title: output.display_name || output.name,
      })
    }
  }
  return candidates
}
