import { extensionCatalog, resolveContribution } from '@/platform/extensions/runtime'
import type { WorkflowJsonObject } from '../types'

export interface OutputSource {
  package_digests?: Record<string, string>
}

/** 只接受服务端实际执行锁中的归属，不能从当前启用的包推断历史运行的来源。 */
export function resolveOutputBinding(
  source: OutputSource, nodeType: string, port: string, preview: boolean,
) {
  if (!source.package_digests || !nodeType || !port) return null
  const binding = (preview && resolveContribution('previewDisplay', nodeType)) || resolveContribution('resultView', nodeType)
  if (!binding || !Object.hasOwn(source.package_digests, binding.packId) ||
      source.package_digests[binding.packId] !== binding.backendDigest) return null
  const definition = extensionCatalog.value?.nodes.find(item => item.node_type_id === nodeType)
  if (definition?.node_pack_id !== binding.packId || !definition.output_ports?.some(item => item.name === port)) return null
  return binding
}

/** 仅传递有界内联结果。分页、执行期文件及图像句柄仍归工作台管理。 */
export function inlineOutput(source: OutputSource, item: WorkflowJsonObject, preview: boolean) {
  const { node_id, node_type_id, output_port, value } = item
  if (item.stale || typeof node_id !== 'string' || !node_id || typeof node_type_id !== 'string' ||
      typeof output_port !== 'string' || !value || typeof value !== 'object' || Array.isArray(value) ||
      !('kind' in value) || value.kind !== 'inline' || 'reference_scope' in value || !('value' in value)) return null
  const binding = resolveOutputBinding(source, node_type_id, output_port, preview)
  if (!binding) return null
  return {
    binding, nodeId: node_id, nodeType: node_type_id, outputName: output_port,
    payload: { type: 'value-preview', value: value.value },
  }
}
