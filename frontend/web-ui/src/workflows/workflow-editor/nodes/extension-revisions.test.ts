import { computed, watch } from 'vue'
import { expect, it, vi } from 'vitest'
import { extensionCatalog, type ExtensionCatalog } from '@/platform/extensions/runtime'
import { nodeExtensionRevision, previewExtensionRevision } from './extension-revisions'
import type { WorkflowGraphTemplate } from '../types'

vi.mock('@/platform/extensions/runtime', async () => {
  const { shallowRef } = await import('vue')
  return { extensionCatalog: shallowRef(null) }
})

const graph = {
  nodes: ['source', 'ignored', 'target'].map(id => ({ node_id: id, node_type_id: id })),
  edges: ['source', 'ignored'].map(id => ({ source_node_id: id, target_node_id: 'target', target_port: id })),
} as unknown as WorkflowGraphTemplate

function install(id: string, activation: number, authorization = 'current') {
  const catalog = extensionCatalog.value
  const keys = [...new Set([...(catalog?.nodes.map(node => node.node_type_id) ?? []), id])]
  extensionCatalog.value = {
    authorization, nodes: keys.map(key => ({ node_pack_id: key, node_type_id: key })),
    extensions: { ...catalog?.extensions, [id]: { activation, ui_digest: 'ui', backend_digest: 'backend' } },
  } as unknown as ExtensionCatalog
}

it('keeps unrelated UI changes out of the active editor and preview review, including individual input checks', () => {
  for (const node of graph.nodes) install(node.node_type_id, 1)
  const target = computed(() => nodeExtensionRevision('target'))
  const review = computed(() => previewExtensionRevision(graph, 'target', 'source'))
  const editChanged = vi.fn(), cancel = vi.fn()
  const stopEditor = watch(target, editChanged, { flush: 'sync' })
  const stopReview = watch(review, cancel, { flush: 'sync' })
  const initial = previewExtensionRevision(graph)
  install('unrelated', 1)
  expect(previewExtensionRevision(graph)).toBe(initial)
  install('ignored', 2)
  expect(previewExtensionRevision(graph)).not.toBe(initial)
  expect(cancel).not.toHaveBeenCalled()
  install('source', 2)
  expect(cancel).toHaveBeenCalledOnce()
  expect(editChanged).not.toHaveBeenCalled()
  install('target', 2)
  expect(cancel).toHaveBeenCalledTimes(2)
  expect(editChanged).toHaveBeenCalledOnce()
  install('unrelated', 2, 'new-user')
  expect(cancel).toHaveBeenCalledTimes(3)
  expect(editChanged).toHaveBeenCalledTimes(2)
  stopEditor()
  stopReview()
})
