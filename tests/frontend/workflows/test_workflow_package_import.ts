import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import { ApiError } from '@/shared/api/error'
import ImportDrawer from '@/workflows/workflow-editor/components/WorkflowPackageImport.vue'

const api = vi.hoisted(() => ({ transferPackage: vi.fn(), getReceipt: vi.fn() }))
const devices = vi.hoisted(() => ({ listDevices: vi.fn(), saveDevice: vi.fn() }))
vi.mock('@/workflows/workflow-editor/project/devices', async importOriginal => ({
  ...await importOriginal<typeof import('@/workflows/workflow-editor/project/devices')>(), ...devices,
}))
vi.mock('@/workflows/workflow-editor/services/app-package.service', () => api)
vi.mock('vue-router', () => ({ useRouter: () => ({}), RouterLink: {} }))

it('提交时资源变更后保留映射，显示草稿及发布版各自的重绑问题', async () => {
  const valid = {
    display_name: '测试', versions: [{ key: 'version-1', display_version: 'v3' }],
    resources: [{ key: 'version', kind: 'dataset_version_id', name: '来源', selected: 'target', options: [] }],
    issues: [], dependencies: {}, triggers: [], runtimes: [],
  }
  api.transferPackage.mockResolvedValueOnce(valid).mockResolvedValueOnce(valid)
    .mockRejectedValueOnce(new ApiError(409, { message: '导入配置已变化' }))
    .mockResolvedValueOnce({ ...valid, issues: [
      { key: 'version', message: 'draft / crop · selection.sample_ids 失效' },
      { key: 'version', message: 'version-1 / export · source_category_ids 不匹配' },
    ] })
  api.getReceipt.mockResolvedValueOnce({ state: 'failed' })
  const wrapper = mount(ImportDrawer, {
    props: { projectId: 'project', file: new File([], 'app.zip') },
    global: { stubs: {
      SideDrawer: { template: '<div><slot /><slot name="footer" /></div>' },
      Button: { template: '<button><slot /></button>' }, SelectField: true,
    } },
  })
  await flushPromises()
  for (const action of ['下一步', '下一步', '确认导入']) {
    await wrapper.findAll('button').find(b => b.text() === action)!.trigger('click')
    await flushPromises()
  }
  expect(api.transferPackage.mock.calls[3][3].mappings).toEqual({ version: 'target' })
  expect(wrapper.text()).toContain('应用草稿 / crop · selection.sample_ids 失效')
  expect(wrapper.text()).toContain('v3 / export · source_category_ids 不匹配')
  wrapper.unmount()
})

it('独立设备编辑后需重新确认，受限点位只在明确授权时追加当前应用', async () => {
  api.transferPackage.mockClear()
  const connection = { host: '127.0.0.1' }
  const point = { key: 'ch', applications: ['original'], actions: ['read'] }
  const device = {driver: 'modbus-tcp', device_id:'plc', name:'PLC', revision:1, runtime_ids:[],
    connection, channels:[point,{ ...point, key:'other' }]}
  const report = {
    display_name: '副本', versions: [], resources: [], issues: [{key:'devices',message:'未授权'}],
    dependencies:{}, triggers:[], runtimes:[], target_application_id:'target',
    private_devices:[{key:'device',locations:['draft / plc'],settings:device}],
    required_grants:[{device_id:'plc',revision:1,channel:'ch',actions:['read']}],
  }
  devices.listDevices.mockResolvedValue({drivers:[{driver:'modbus-tcp'}],devices:[device]})
  api.transferPackage.mockResolvedValue(report)
  const wrapper = mount(ImportDrawer, {
    props: { projectId: 'project', file: new File([], 'app.zip') },
    global: { stubs: {
      SideDrawer: { template:'<div><slot/><slot name="footer"/></div>' },
      DeviceForm: { props:['draft'],template:'<input class="host" v-model="draft.connection.host" />' },
      Button: {template:'<button><slot /></button>'}, SelectField:true,
    }},
  })
  async function click(text: string) {
    await wrapper.findAll('button').find(b => b.text() === text)!.trigger('click')
    await flushPromises()
  }
  await flushPromises()
  await click('下一步')
  expect(devices.saveDevice).not.toHaveBeenCalled()
  const checkbox = wrapper.get('details input[type=checkbox]')
  await checkbox.setValue(true)
  await wrapper.get('.host').setValue('127.0.0.2')
  expect((checkbox.element as HTMLInputElement).checked).toBe(false)
  await checkbox.setValue(true)
  await click('授权所列点位')
  expect(devices.saveDevice.mock.calls[0][1].channels.map((p: typeof point) => p.applications))
    .toEqual([['original','target'],['original']])
  const [preview,validate] = api.transferPackage.mock.calls
  expect(validate[4]).toBeTruthy()
  expect(validate[4]).toBe(preview[4])
  expect(validate[3].confirmed_devices.device.connection.host).toBe('127.0.0.2')
  wrapper.unmount()
})
