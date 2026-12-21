import { computed, provide, ref, shallowRef, watch } from 'vue'
import { useSessionStore } from '@/app/stores/session.store'
import { resolveContribution } from '@/platform/extensions/runtime'
import { nodeExtensionRevision } from '../nodes/extension-revisions'
import type { WorkflowGraphNodeView } from '../nodes/useWorkflowGraphNodeViews'
import type { WorkflowGraphNode, WorkflowJsonObject } from '../types'
import { readNodeParameterInputPort } from './parameter-input-bindings'
import { extensionEditorKey, prepareExtensionPatch } from './extension-edit'

interface EditorOptions {
  nodes: () => WorkflowGraphNodeView[]
  document: () => unknown
  documentId: () => string
  graphRevision: () => unknown
  projectId: () => string
  applicationId: () => string
  busy: () => boolean
  hasDrafts: () => boolean
  connected: (nodeId: string, port: string) => boolean
  update: (view: WorkflowGraphNodeView, parameters: WorkflowJsonObject, fields: string[]) => void
  invalidate: () => void
}

/** 给每次有效编辑分配独立修订，旧挂载即使遇到同名节点也不能继续提交。 */
export function useExtensionEditor(options: EditorOptions) {
  const session = useSessionStore()
  const revision = ref(0)
  const history = shallowRef<{
    node: WorkflowGraphNode; previous: WorkflowJsonObject; after: WorkflowJsonObject
    fields: string[]; schema: string
  }[]>([])
  watch([options.document, options.documentId, options.projectId, options.applicationId, () => session.currentUser?.principal_id],
    () => { history.value = []; revision.value++ }, { flush: 'sync' })
  watch([options.graphRevision, () => options.nodes().map(({ node }) =>
    [node.node_id, node.node_type_id, node.parameters, node.enabled])],
  () => { revision.value++ }, { deep: true, flush: 'sync' })
  const readonly = computed(() => !options.document() || !options.projectId() || options.busy() ||
    !session.hasScopes(['workflows:write']) || options.hasDrafts())
  const find = (node: WorkflowGraphNode) => options.nodes().find(item => item.node === node)
  const connected = (id: string, field: string) => {
    const view = options.nodes().find(item => item.node.node_id === id)
    const port = readNodeParameterInputPort(view?.definition ?? null, field)
    return !!port && options.connected(id, port.name)
  }
  const canUndo = (node: WorkflowGraphNode) => {
    const item = history.value.at(-1)
    return !readonly.value && item?.node === node && item.after === node.parameters &&
      item.schema === JSON.stringify(find(node)?.definition?.parameter_schema) &&
      !item.fields.some(key => connected(node.node_id, key))
  }
  const versions = new WeakMap<WorkflowGraphNode, Readonly<{ value: string }>>()
  function expectedVersion(node: WorkflowGraphNode) {
    let version = versions.get(node)
    if (!version) {
      version = computed(() => `${revision.value}:${nodeExtensionRevision(node.node_type_id)}`)
      versions.set(node, version)
    }
    return version.value
  }
  provide(extensionEditorKey, target => ({
    documentId: options.documentId(),
    revision: expectedVersion(target), projectId: options.projectId(), applicationId: options.applicationId(),
    readonly: readonly.value, connected, canUndo,
    undo(node) {
      const item = history.value.at(-1)
      const view = find(node)
      if (!item || !view || !canUndo(node)) return
      options.update(view, item.previous, item.fields)
      history.value = history.value.slice(0, -1)
      options.invalidate()
    },
    commit(node, expected, patch, parameter) {
      const view = find(node)
      const binding = resolveContribution(parameter ? 'parameterEditor' : 'inspector', node.node_type_id, parameter)
      if (target !== node || !binding || !view?.definition || view.definition.node_pack_id !== binding.packId ||
          expected !== expectedVersion(node)) return { status: 'conflict', expected: expectedVersion(target) }
      if (readonly.value) return { status: 'readonly' }
      try {
        const previous = node.parameters
        const { next, changed } = prepareExtensionPatch(view.definition, previous, patch,
          key => connected(node.node_id, key), parameter)
        if (!changed.length) return { status: 'unchanged', expected, changed }
        options.update(view, next, changed)
        history.value = [...history.value.slice(-19), { node, previous, after: node.parameters, fields: changed,
          schema: JSON.stringify(view.definition.parameter_schema) }]
        options.invalidate()
        return { status: 'applied', expected: expectedVersion(node), changed }
      } catch (error) {
        return { status: 'invalid', message: error instanceof Error ? error.message : String(error) }
      }
    },
  }))
  return revision
}
