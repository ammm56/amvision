import { mount } from '@vue/test-utils'
import { defineComponent, h, inject, nextTick, ref } from 'vue'
import WorkflowNodeExtension from '../components/WorkflowNodeExtension.vue'
import { expect, it, vi } from 'vitest'
import type { WorkflowGraphNodeView } from '../nodes/useWorkflowGraphNodeViews'
import { useExtensionEditor } from './useExtensionEditor'
import { extensionEditorKey, type ExtensionEditorContext } from './extension-edit'

vi.mock('@/app/stores/session.store', () => ({
  useSessionStore: () => ({ currentUser: { principal_id: 'principal' }, hasScopes: () => true }),
}))
vi.mock('@/platform/extensions/runtime', async () => {
  const { ref } = await import('vue')
  return { extensionCatalog: ref(null), resolveContribution: () => ({ packId: 'demo' }) }
})

vi.mock('@/platform/extensions/ExtensionOutlet.vue', () => ({
  default: {
    props: ['snapshot'],
    template: '<input :data-document="snapshot.documentId" />',
  },
}))

it('keeps a field draft across save but remounts the same ID on document replacement', async () => {
  const node = () => ({
    node: { node_id: 'same', node_type_id: 'measure', parameters: { value: 1 } },
    definition: { node_type_id: 'measure', node_pack_id: 'demo', metadata: {} },
  } as unknown as WorkflowGraphNodeView)
  const graph = ref([node()])
  const documentId = ref('one')
  const wrapper = mount(defineComponent({ setup() {
    useExtensionEditor({
      nodes: () => graph.value, document: () => graph.value, documentId: () => documentId.value, graphRevision: () => null,
      projectId: () => 'project', applicationId: () => 'app', busy: () => false, hasDrafts: () => false,
      connected: () => false, update: vi.fn(), invalidate: vi.fn(),
    })
    return () => h(WorkflowNodeExtension, { node: graph.value[0]! })
  } }))
  await wrapper.get('input').setValue('draft')
  graph.value = [node()]
  await nextTick()
  expect(wrapper.get('input').element.value).toBe('draft')
  documentId.value = 'two'
  graph.value = [node()]
  await nextTick()
  expect(wrapper.get('input').attributes('data-document')).toBe('two')
  expect(wrapper.get('input').element.value).toBe('')
  wrapper.unmount()
})

it('conflicts on upstream edits, rejects pending JSON and undoes an applied batch once', () => {
  const schema = { type: 'integer' }
  const graph = ref([{
    node: { node_id: 'n1', node_type_id: 'demo.source', parameters: { value: 1 } },
    definition: {
      node_pack_id: 'demo', parameter_schema: { properties: { value: schema } },
      parameter_ui_schema: { fields: [{ parameter_name: 'value', json_schema: schema }] },
    },
  }, { node: { node_id: 'n0', node_type_id: 'demo.parent', parameters: { value: 2 } } }] as unknown as WorkflowGraphNodeView[])
  const draft = ref(false)
  const invalidate = vi.fn()
  let read!: () => ExtensionEditorContext
  const child = defineComponent({ setup() {
    const editor = inject(extensionEditorKey)!
    read = () => editor(graph.value[0]!.node)
    return () => null
  } })
  const wrapper = mount(defineComponent({ setup() {
    useExtensionEditor({
      nodes: () => graph.value, document: () => 'doc', documentId: () => 'document', graphRevision: () => null,
      projectId: () => 'project', applicationId: () => 'app', busy: () => false,
      hasDrafts: () => draft.value, connected: () => false,
      update: (view, parameters) => { view.node.parameters = parameters }, invalidate,
    })
    return () => h(child)
  } }))
  const first = read()
  const target = graph.value[0]!.node
  const patch = { set: { value: 3 } }
  graph.value[1]!.node.parameters.value = 6
  expect(first.commit(target, first.revision, patch)).toMatchObject({ status: 'conflict' })
  draft.value = true
  expect(read().commit(target, read().revision, patch)).toMatchObject({ status: 'readonly' })
  draft.value = false
  expect(read().commit(target, read().revision, patch)).toMatchObject({ status: 'applied', changed: ['value'] })
  expect(target.parameters.value).toBe(3)
  expect(read().canUndo(target)).toBe(true)
  read().undo(target)
  expect(target.parameters.value).toBe(1)
  expect(invalidate).toHaveBeenCalledTimes(2)
  expect(read().canUndo(target)).toBe(false)
  wrapper.unmount()
})
