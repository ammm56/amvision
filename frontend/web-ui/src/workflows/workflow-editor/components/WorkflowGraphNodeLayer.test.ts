import { mount } from '@vue/test-utils'
import { nextTick, reactive } from 'vue'
import { expect, it, vi } from 'vitest'
import WorkflowGraphNodeLayer from './WorkflowGraphNodeLayer.vue'
import WorkflowNodeParameterWidgets from './WorkflowNodeParameterWidgets.vue'

vi.mock('@/platform/i18n', () => ({ useTranslation: () => ({ t: (key: string) => key }) }))

it('updates only the changed node and preserves node and parameter events', async () => {
  const statuses = reactive(new Map<string, string>())
  const nodes = ['a', 'b', 'c'].map(node_id => ({
    node: { node_id, node_type_id: 'test', enabled: true, parameters: {}, ui_state: {}, metadata: {} },
    definition: null, title: node_id, inputs: [], outputs: [], x: 0, y: 0, width: 200,
  }))
  const readPortRows = vi.fn(() => [])
  const field = { name: 'text' }
  const props: any = {
    nodes, selectedNodeId: null, lastPreviewFailureNodeId: null,
    readNodeHeight: () => 200, readTitle: (node: any) => node.node.node_id, readPortRows,
    readPortLabel: () => '', isPortConnected: () => false, isSelectedEdgeEndpoint: () => false, isDraftAnchorPort: () => false,
    readParameterFields: () => [field], readParameterLabel: () => '', readParameterEnumIndex: () => '', readParameterEnumOptions: () => [],
    isBooleanParameter: () => false, readParameterBooleanValue: () => false, isNumberParameter: () => false,
    readParameterTextValue: () => '', isStringParameter: () => true, isColorMapParameter: () => false, readParameterValue: () => '',
    isJsonParameter: () => false, readParameterJsonTextValue: () => '', readParameterJsonPlaceholder: () => '', readInputSourceLabel: () => '',
    readPreviewDisplay: () => null, readPreviewDisplayTooltip: () => '', readPreviewDurationMs: () => null,
    readPreviewStatus: (id: string) => statuses.get(id) ?? '',
  }
  const wrapper = mount(WorkflowGraphNodeLayer, { props, global: { stubs: { WorkflowNodeParameterWidgets: true, WorkflowNodePreviewDisplay: true } } })
  readPortRows.mockClear()
  statuses.set('a', 'running')
  await nextTick()
  expect(readPortRows.mock.calls.map((call: any) => call[0].node.node_id)).toEqual(['a'])
  expect(wrapper.findAll('.workflow-graph-node')[0]!.text()).toContain('running')
  await wrapper.findAll('.workflow-graph-node')[1]!.trigger('click')
  expect(wrapper.emitted('nodeClick')?.[0]).toEqual(['b', expect.any(MouseEvent)])
  wrapper.findAllComponents(WorkflowNodeParameterWidgets)[1]!.vm.$emit('update-value', nodes[1], field, 'new')
  expect(wrapper.emitted('updateValueParameter')?.[0]).toEqual([nodes[1], field, 'new'])
  readPortRows.mockClear()
  await wrapper.setProps({ selectedNodeId: 'a' })
  expect(readPortRows.mock.calls.map((call: any) => call[0].node.node_id)).toEqual(['a'])
  expect(wrapper.findAll('.workflow-graph-node.is-selected')).toHaveLength(1)
  readPortRows.mockClear()
  await wrapper.setProps({ selectedNodeId: 'b', selectedNodeIds: new Set(['b', 'c']) })
  expect(readPortRows.mock.calls.map((call: any) => call[0].node.node_id)).toEqual(['a', 'b', 'c'])
  expect(wrapper.findAll('.workflow-graph-node.is-selected')).toHaveLength(2)
  readPortRows.mockClear()
  await wrapper.setProps({ selectedNodeIds: new Set(['b', 'c']) })
  expect(readPortRows).not.toHaveBeenCalled()
  await wrapper.setProps({ lastPreviewFailureNodeId: 'c' })
  expect(readPortRows.mock.calls.map((call: any) => call[0].node.node_id)).toEqual(['c'])
  expect(wrapper.find('.workflow-graph-node.is-runtime-failed').text()).toContain('c')
  await wrapper.setProps({
    nodes: nodes.map((node, index) => ({ ...node, x: index * 5000 })),
    selectedNodeId: null, selectedNodeIds: new Set(), lastPreviewFailureNodeId: null,
    viewport: { left: 0, top: 0, right: 1000, bottom: 1000 },
  })
  const mountedIds = () => wrapper.findAll('.workflow-graph-node').map(node => node.attributes('data-node-id'))
  expect(mountedIds()).toEqual(['a'])
  const editingElement = wrapper.find('.workflow-graph-node').element
  await wrapper.find('.workflow-graph-node').trigger('focusin')
  await wrapper.setProps({ viewport: { left: 4900, top: 0, right: 6000, bottom: 1000 } })
  expect(mountedIds()).toEqual(['a', 'b'])
  expect(wrapper.find('.workflow-graph-node').element).toBe(editingElement)
  await wrapper.findAll('.workflow-graph-node')[1]!.trigger('mousedown')
  expect(mountedIds()).toEqual(['b'])
  await wrapper.setProps({ selectedNodeIds: new Set(['c']), connectionNodeId: 'a' })
  expect(mountedIds()).toEqual(['a', 'b', 'c'])
  await wrapper.setProps({ selectedNodeIds: new Set(), connectionNodeId: null })
  expect(mountedIds()).toEqual(['b'])
  wrapper.unmount()
})
