import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import { i18n } from '@/platform/i18n'
import UiSelect from '@/shared/ui/components/Select.vue'
import type { NodeDefinition } from '../types'
import WorkflowNodePicker from './WorkflowNodePicker.vue'

function item(id: string, category: string, metadata = {}): NodeDefinition {
  return {
    node_type_id: 'custom.' + id, node_pack_id: 'line.nodes', category, display_name: id,
    format_id: 'amvision.node-definition.v1', implementation_kind: 'custom-node', runtime_kind: 'python-callable',
    input_ports: [], output_ports: [], description: '', parameter_schema: {}, parameter_ui_schema: null,
    capability_tags: [], runtime_requirements: {}, metadata,
  }
}

function open(definitions: NodeDefinition[]) {
  return mount(WorkflowNodePicker, {
    props: { open: true, x: 0, y: 0, definitions },
    global: { plugins: [i18n] },
  })
}

describe('按节点包声明显示节点选择器', () => {
  it('未切换来源也能查找第三方控件，切换包后保留关键词并按匹配数显示', async () => {
    const core = { ...item('Original', 'a'), implementation_kind: 'core-node' as const, node_pack_id: undefined }
    const first = item('Vue meter', 'a')
    const second = { ...item('Vue chart', 'b'), node_pack_id: 'other.nodes' }
    const wrapper = open([core, first, item('Basic', 'a'), second])
    const search = wrapper.get('.workflow-node-picker__search input')
    await search.setValue(' Vue ')
    const sources = wrapper.findAll('.workflow-node-picker__sources button')
    expect(sources).toHaveLength(2)
    expect(sources.map(row => row.get('em').text())).toEqual(['1', '1'])
    expect(wrapper.get('.workflow-node-picker__node').text()).toContain('Vue meter')
    await sources[1].trigger('click')
    await search.trigger('keydown.enter')
    expect(wrapper.emitted('select')![0]).toEqual([second])
    await search.setValue('missing-id')
    expect(wrapper.find('.workflow-node-picker__node').exists()).toBe(false)
    await search.setValue(' ')
    expect(wrapper.findAll('.workflow-node-picker__sources button')).toHaveLength(3)
    wrapper.unmount()
  })

  it('按连线类型搜索，不显示端口不符和已隐藏的控件', async () => {
    const reading = item('Vue reading', 'example')
    reading.input_ports = [{ name: 'reading', display_name: '读数', payload_type_id: 'value.v1',
      description: '', required: true, multiple: false, metadata: {} }]
    const hidden = { ...reading, node_type_id: 'custom.hidden', metadata: { catalogHidden: true } }
    const wrapper = open([reading, hidden, item('Vue other', 'example')])
    await wrapper.setProps({ mode: 'link-drop', requiredPortDirection: 'input', requiredPayloadTypeId: 'value.v1' })
    await wrapper.get('.workflow-node-picker__search input').setValue('Vue')
    expect(wrapper.findAll('.workflow-node-picker__node')).toHaveLength(1)
    await wrapper.setProps({ requiredPayloadTypeId: 'response-body.v1' })
    expect(wrapper.find('.workflow-node-picker__node').exists()).toBe(false)
    wrapper.unmount()
  })

  it('同名分类不会启用其他节点包的预设控件', () => {
    const wrapper = open([item('Standard', 'barcode.decode')])
    expect(wrapper.find('.workflow-node-picker__preset').exists()).toBe(false)
    expect(wrapper.get('.workflow-node-picker__node').text()).toContain('Standard')
    wrapper.unmount()
  })

  it('按声明顺序显示预设，下拉和搜索均返回实际节点定义', async () => {
    const preset = { catalogPreset: '零件规格', catalogOrder: 2 }
    const first = item('Large', 'line.workpiece.size', preset)
    const second = item('Small', 'line.workpiece.size', preset)
    const wrapper = open([item('Other', 'line.acceptance.input'), first, second])
    expect(wrapper.get('.workflow-node-picker__preset').text()).toContain('零件规格')
    const select = wrapper.getComponent(UiSelect)
    expect(select.props('options').map(option => option.value)).toEqual([first.node_type_id, second.node_type_id])
    select.vm.$emit('update:modelValue', second.node_type_id)
    await wrapper.get('.workflow-node-picker__preset > button').trigger('click')
    expect(wrapper.emitted('select')![0]).toEqual([second])
    const search = wrapper.get('.workflow-node-picker__search input')
    await search.setValue('large')
    expect(wrapper.find('.workflow-node-picker__preset').exists()).toBe(false)
    await search.trigger('keydown.enter')
    expect(wrapper.emitted('select')![1]).toEqual([first])
    await search.setValue('')
    await wrapper.setProps({ definitions: [first, item('Third', first.category)] })
    expect(wrapper.find('.workflow-node-picker__preset').exists()).toBe(false)
    expect(wrapper.findAll('.workflow-node-picker__node')).toHaveLength(2)
    wrapper.unmount()
  })
})
