import { mount } from '@vue/test-utils'
import { defineComponent, h, provide, ref } from 'vue'
import { expect, it, vi } from 'vitest'
import { parameterCloudPreviewsKey, parameterEditorSourcesKey, parameterPreviewStateKey } from './editor-context'
import { useCloudExtension } from './useCloudExtension'
import type { WorkflowNodeParameterView } from './useWorkflowNodeParameters'

vi.mock('../point-cloud/CloudViewer.vue', () => ({
  default: defineComponent({
    props: ['payload'],
    emits: ['candidate'],
    setup(props, { emit }) {
      return () => h('button', { onClick: () => emit('candidate', { payload: props.payload, xyz: [1,2,3] }) })
    },
  }),
}))

it('only exposes matched displays, strips cloud bytes and removes a stale renderer', async () => {
  const run = ref('first')
  const view = {
    node: { node_id: 'crop' }, definition: { input_ports: [{ name: 'cloud', payload_type_id: 'point-cloud-ref.v1' }] },
  } as WorkflowNodeParameterView
  const payload = { spatial: { frame_id: 'test' }, content: 'private', asset_details: { source: 'private' } }
  const display = { projectId: 'one', id: 'first', label: 'sample', sourceNodeId: 'reader', sourcePort: 'out', payload }
  let cloud!: ReturnType<typeof useCloudExtension>
  const wrapper = mount(defineComponent({
    setup() {
      provide(parameterPreviewStateKey, () => ({ runId: run.value, succeeded: !!run.value }))
      provide(parameterEditorSourcesKey, () => ({ cloud: [
        { nodeId: 'reader', outputPort: 'out', parameters: {}, nodeTypeId: 'read' },
      ] }))
      provide(parameterCloudPreviewsKey, () => [
        display, { ...display, sourcePort:'other' }, { ...display, projectId:'two' }, { ...display, sourceNodeId:'unconnected' },
      ])
      return () => h(defineComponent({ setup() {
        cloud = useCloudExtension(() => view, () => 'one')
        return () => h('main')
      } }))
    },
  }), { attachTo: document.body })
  const root = wrapper.get('main').element
  const slot = document.createElement('div')
  root.attachShadow({mode:'open'}).append(slot)
  const summary = cloud.summary.value
  expect(summary.cloudDisplays).toHaveLength(1)
  expect(JSON.stringify(summary)).not.toContain('private')
  const id = summary.cloudDisplays![0]!.id
  const event = vi.fn()
  const panel = cloud.mount(slot, id, event)
  panel.update({ allowPick:true })
  await vi.waitFor(() => expect(root.querySelector('button')).not.toBeNull())
  root.querySelector('button')!.click()
  expect(event).toHaveBeenCalledWith('candidate', { xyz:[1,2,3] })
  run.value = ''
  expect(root.querySelector('button')).toBeNull()
  expect(cloud.summary.value.cloudDisplays).toEqual([])
  run.value = 'second'
  expect(() => cloud.mount(slot, id, event)).toThrow()
  panel.dispose()
  wrapper.unmount()
})
