import { mount } from '@vue/test-utils'
import { expect, it } from 'vitest'
import { i18n } from '@/platform/i18n'
import type { WorkflowGraphNode, WorkflowGraphEdge } from '../types'
import { entryBranch, executionGroups, usingGroups } from './entries'
import ExecutionGroupDrawer from './ExecutionGroupDrawer.vue'

function node(id: string, type: string, parameters = {}) {
  return { node_id: id, node_type_id: type, parameters, enabled: true, metadata: {}, ui_state: {} } as WorkflowGraphNode
}

it('共享上游不激活相邻分支，设备持有组只选引用方', () => {
  const nodes = [
    node('a', 'core.event.trigger', { target_node_id: 'read' }),
    node('b', 'core.event.invoke', { group_id: 'second' }), node('read', 'read'), node('other', 'write'),
    node('device', 'custom.device.modbus-tcp'),
  ]
  const edges = [['device','read'],['device','other'],['b','other']].map(([source_node_id, target_node_id]) =>
    ({source_node_id, target_node_id}) as WorkflowGraphEdge)
  expect([...entryBranch('a', nodes, edges)]).toEqual(['a', 'read', 'device'])
  expect([...usingGroups('device', nodes, edges)]).toEqual(['default', 'second'])
  nodes[1].enabled = false
  expect([...usingGroups('device', nodes, edges)]).toEqual(['default'])
})

it('组有稳定标识，必需性和入口例外独立保存', async () => {
  const active = node('a', 'core.event.trigger')
  const groups = executionGroups(undefined)
  const wrapper = mount(ExecutionGroupDrawer, { props: {node:active, nodes:[active,node('b','core.event.invoke')], groups, scope:1},
    global:{plugins:[i18n], stubs:{teleport:true,transition:true}} })
  expect(wrapper.text()).toContain('同组入口 · 2')
  await wrapper.findAll('button').find(b => b.text().includes('新建组'))!.trigger('click')
  expect(wrapper.text()).toContain('同组入口 · 1')
  await wrapper.get('[aria-label="组名称"]').setValue('报表')
  const flags = wrapper.findAll<HTMLInputElement>('input[type=checkbox]')
  expect(flags.map(f => f.element.checked)).toEqual([true, false])
  await flags[0].setValue(false)
  await flags[1].setValue(true)
  await wrapper.findAll('button').find(b => b.text().includes('应用设置'))!.trigger('click')
  const [rows, id, exception] = wrapper.emitted('apply')![0]
  expect(rows).toEqual([{ group_id:'default', name:'默认组', required:true }, { group_id:id, name:'报表', required:false }])
  expect(id).toMatch(/^group-/)
  expect(exception).toBe(true)
  expect(groups).toHaveLength(1)
  wrapper.unmount()
})
