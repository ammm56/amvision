import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import { ApiError } from '@/shared/api/error'
import ImportDrawer from '@/workflows/workflow-editor/components/WorkflowPackageImport.vue'

const api = vi.hoisted(() => ({ transferPackage: vi.fn(), getReceipt: vi.fn() }))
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
