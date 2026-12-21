import { expect, it, vi } from 'vitest'
import { effectScope, nextTick, ref } from 'vue'
import { extensionCatalog, type ExtensionCatalog } from '@/platform/extensions/runtime'
import { getWorkflowNodeCatalog } from '../services/node-catalog.service'
import { rebindCatalog, useExtensionCatalogRefresh } from './useExtensionCatalogRefresh'
import { useWorkflowGraphNodeViews } from './useWorkflowGraphNodeViews'
import type { NodeDefinition, WorkflowGraphEdge, WorkflowNodeCatalogResponse } from '../types'

vi.mock('@/platform/extensions/runtime', async () => {
  const { shallowRef } = await import('vue')
  return { extensionCatalog: shallowRef(null) }
})
vi.mock('../services/node-catalog.service', () => ({ getWorkflowNodeCatalog: vi.fn() }))

it('retries a transient detail failure, ignores UI-only changes and stops after disposal', async () => {
  vi.useFakeTimers()
  const scope = effectScope()
  try {
    const detail: WorkflowNodeCatalogResponse = { node_definitions: [], node_pack_manifests: [], palette_groups: [], payload_contracts: [] }
    const loader = vi.mocked(getWorkflowNodeCatalog)
    loader.mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(detail)
    const catalog = { authorization: 'a', nodes: [], extensions: {} } as unknown as ExtensionCatalog
    scope.run(() => useExtensionCatalogRefresh({
      nodeCatalog: ref(detail), graphNodes: ref([]), buildGraphNodeView: vi.fn(), report: vi.fn(), invalidate: vi.fn(),
    }))
    extensionCatalog.value = catalog
    await nextTick()
    await vi.advanceTimersByTimeAsync(2000)
    expect(loader).toHaveBeenCalledTimes(2)
    extensionCatalog.value = { ...catalog, generation: 3 }
    await nextTick()
    expect(loader).toHaveBeenCalledTimes(2)
    loader.mockRejectedValueOnce(new Error('offline'))
    extensionCatalog.value = { ...catalog, authorization: 'b' }
    await nextTick()
    await vi.advanceTimersByTimeAsync(1)
    scope.stop()
    await vi.advanceTimersByTimeAsync(30000)
    expect(loader).toHaveBeenCalledTimes(3)
  } finally {
    scope.stop()
    vi.useRealTimers()
  }
})

it('keeps graph objects, draft parameters, links and positions while rebinding a removed and restored package', () => {
  const type = 'demo.transform'
  const definition = { node_type_id: type, display_name: 'Demo', input_ports: [], output_ports: [] } as unknown as NodeDefinition
  const catalog = (node_definitions: NodeDefinition[]): WorkflowNodeCatalogResponse =>
    ({ node_definitions, node_pack_manifests: [], palette_groups: [], payload_contracts: [] })
  const nodeCatalog = ref(catalog([definition]))
  const graphEdges = ref([{ source_node_id: 'a', target_node_id: 'b', source_port: 'out', target_port: 'input' }] as WorkflowGraphEdge[])
  const { buildGraphNodeView } = useWorkflowGraphNodeViews({ nodeCatalog, graphEdges })
  const graphNodes = ref([buildGraphNodeView({
    node_id: 'b', node_type_id: type, parameters: { draft: 3 }, enabled: true, ui_state: {}, metadata: {},
  }, 0, new Map())])
  const options = { nodeCatalog, graphNodes, buildGraphNodeView, invalidate: vi.fn(), report: vi.fn() }
  const original = graphNodes.value[0]!
  const node = original.node
  original.x = 791
  expect(rebindCatalog(options, catalog([]))).toBe(true)
  expect(original.definition).toBeNull()
  expect(original.inputs[0]?.name).toBe('input')
  expect(rebindCatalog(options, catalog([{ ...definition, display_name: 'Updated' }]))).toBe(true)
  expect(graphNodes.value[0]).toBe(original)
  expect(original.node).toBe(node)
  expect(original.title).toBe('Updated')
  expect(original.node.parameters.draft).toBe(3)
  expect(original.x).toBe(791)
  expect(graphEdges.value).toHaveLength(1)
})
