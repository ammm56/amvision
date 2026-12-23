import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import { i18n } from '@/platform/i18n'
import type { NodeDefinition } from '@/workflows/workflow-editor/types'
import NodeCatalogDetail from './NodeCatalogDetail.vue'

describe('NodeCatalogDetail', () => {
  it('shows actual child rules even when the editor field only declares a widget', async () => {
    const node: NodeDefinition = {
      format_id: 'amvision.node-definition.v1',
      node_type_id: 'custom.amvar.ui.value-display',
      display_name: 'Value Display',
      category: 'core.ui.preview',
      description: '显示字段',
      implementation_kind: 'core-node',
      runtime_kind: 'python-callable',
      input_ports: [],
      output_ports: [],
      parameter_schema: {
        properties: {
          fields: {
            type: 'array',
            minItems: 1,
            maxItems: 32,
            items: { $ref: '#/$defs/displayField' },
          },
        },
        required: ['fields'],
        $defs: {
          displayField: {
            type: 'object',
            properties: { precision: { type: 'integer', minimum: 0, maximum: 6, default: 2 } },
          },
        },
      },
      parameter_ui_schema: {
        groups: [],
        fields: [{
          parameter_name: 'fields', display_name: 'Fields', description: '', group_id: '', order: 0,
          required: true, hidden: false, readonly: false, default_value: undefined, enum_options: [],
          json_schema: { type: 'array', 'x-ui-widget': 'object-rows' },
        }],
      },
      capability_tags: [],
      runtime_requirements: {},
      metadata: {},
    }
    const wrapper = mount(NodeCatalogDetail, {
      props: { node, source: 'Core', canOpenEditor: false },
      global: { plugins: [i18n] },
    })
    await wrapper.findAll('[role="tab"]')[1].trigger('click')
    const precision = wrapper.findAll('tbody tr').find((row) => row.text().includes('fields[].precision'))
    expect(precision?.get('code').text()).toBe('fields[].precision')
    expect(precision?.find('code > wbr').exists()).toBe(true)
    expect(precision?.text()).toContain('≥ 0 · ≤ 6')
    expect(precision?.findAll('td')[1].text()).toBe('2')
    const fieldsGroup = wrapper.get('button.node-parameter-group')
    expect(fieldsGroup.attributes('aria-expanded')).toBe('true')
    await fieldsGroup.trigger('click')
    expect(fieldsGroup.attributes('aria-expanded')).toBe('false')
    expect(wrapper.text()).not.toContain('fields[].precision')
    await wrapper.get('input[type="search"]').setValue('precision')
    expect(wrapper.findAll('tbody tr')).toHaveLength(1)
    expect(wrapper.text()).toContain('fields[].precision')
    await wrapper.get('input[type="search"]').setValue('')
    expect(wrapper.get('button.node-parameter-group').attributes('aria-expanded')).toBe('false')
    wrapper.unmount()
  })
})
