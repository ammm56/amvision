import { defineComponent, h, reactive } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { i18n } from '@/platform/i18n'
import { apiRequest } from '@/shared/api/http-client'
import { provideDeviceEditor, bindingUpdate, deviceDraft, eligibleChannels, type Binding, type DeviceList } from './devices'
import DeviceNodeEditor from './DeviceNodeEditor.vue'

vi.mock('@/shared/api/http-client', () => ({ apiRequest:vi.fn() }))
const list: DeviceList = {
  drivers:[{ driver:'bus', pack_id:'sensor', version:'1', schema:{ title:'Bus', connection:{properties:{}}, channel:{properties:{}} },
    operations:{read:'some-reader',write:'some-writer'} }],
  devices:[{ device_id:'sensor01',area:'station',name:'Station A',revision:2,runtime_ids:['app-one'],
    status:{available:true,connection_id:'original'},driver:'bus',connection:{host:'test'},
    channels:[
      {key:'ch1', name:'温度',unit:'℃',actions:['read'],applications:[],freshness_ms:500,parameters:{}},
      {key:'ch2', name:'速度',unit:'',actions:['read','write'],applications:['second'],freshness_ms:100,parameters:{}},
    ],
  }],
}
const apply = vi.fn()
function deviceNode(parameters: Binding['node']['parameters']): Binding['node'] {
  return { node_id: 'point', node_type_id: 'some-reader', enabled: true, ui_state: {}, metadata: {}, parameters }
}

function open(initial?: Binding) {
  const binding = reactive<Binding>(initial ?? {
    node: deviceNode({driver:'bus', device_id:'sensor01'}), driver:'bus',
  })
  return mount(defineComponent({setup(){
    provideDeviceEditor({project:()=> 'project-1',application:()=> 'first',writable:()=>true,binding:()=>binding,
      apply: (_key,values) => { apply(values); binding.node.parameters = {...binding.node.parameters, ...values} }})
    return () => h(DeviceNodeEditor,{nodeId:'point',disabled:false})
  }}), {global:{plugins:[i18n],stubs:{teleport:true,transition:true}}})
}
beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(apiRequest).mockResolvedValue(list)
})
afterEach(() => { document.body.innerHTML = '' })

it('设备登记不回填连接状态，切到共用设备时删除独立配置参数', () => {
  const draft = deviceDraft(list.devices[0])
  expect(draft).not.toHaveProperty('runtime_ids')
  expect(draft).not.toHaveProperty('status')
  expect(bindingUpdate(draft,true)).toEqual({driver:'bus',device_id:'sensor01',
    connection:undefined,channels:undefined,owner_group:undefined})
  expect(bindingUpdate(draft,false).device_id).toBeUndefined()
})
it('选择读取节点只显示已授权的通道，复用时限受测点有效期限制', async () => {
  const binding: Binding = { node:deviceNode({channel:'ch1'}), driver:'bus',resource:{device_id:'sensor01'}, action:{driver:'bus',action:'read'} }
  expect(eligibleChannels(list.devices[0],binding,'first').map(c => c.key)).toEqual(['ch1'])
  const wrapper = open(binding)
  await flushPromises()
  const inputs = wrapper.findAll('input[type="number"]')
  await inputs[1].setValue(501)
  expect(wrapper.text()).toContain('复用时长不能超过')
  expect(apply).not.toHaveBeenCalled()
  await inputs[1].setValue(300)
  expect(apply).toHaveBeenCalledWith({ sample_ms:300 })
  wrapper.unmount()
})
it('在用设备显示使用实例，禁止修改与删除，但允许仅解除当前节点引用', async () => {
  const wrapper = open()
  await flushPromises()
  expect(wrapper.text()).toContain('app-one')
  expect(wrapper.text()).toContain('original')
  expect(wrapper.findAll('button').some(b => ['删除共享连接','修改共享连接'].includes(b.text()))).toBe(false)
  const unbindBtn = wrapper.findAll('button').find(b => b.text() === '解除节点引用')
  expect(unbindBtn).toBeTruthy()
  await unbindBtn!.trigger('click')
  await flushPromises()
  expect(apply).toHaveBeenCalledWith({ device_id: undefined })
  // 解除节点引用绝不向后端发送 DELETE 删除共享连接
  expect(vi.mocked(apiRequest).mock.calls.some(([, opts]) => (opts as { method?: string } | undefined)?.method === 'DELETE')).toBe(false)
  wrapper.unmount()
})

it('独立设备在节点应用参数时只校验，不写项目共享配置', async () => {
  const wrapper = open({node:deviceNode({driver:'bus'}), driver:'bus'})
  await flushPromises()
  await wrapper.findAll('button').find(b => b.text() === '配置连接')!.trigger('click')
  await wrapper.get('.expanded input').setValue('温度')
  await wrapper.findAll('button').find(b => b.text() === '应用到节点')!.trigger('click')
  await flushPromises()
  expect(vi.mocked(apiRequest).mock.calls[1][0]).toMatch(/devices\/validate$/)
  expect(apply).toHaveBeenCalledWith(expect.objectContaining({driver:'bus',connection:{},device_id:undefined}))
  wrapper.unmount()
})
