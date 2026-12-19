import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import SelectField from './Select.vue'
import StartupPolicyField from './StartupPolicyField.vue'

const mocks = vi.hoisted(() => ({ request: vi.fn(), write: vi.fn() }))
vi.mock('@/shared/api/http-client', () => ({ apiRequest: mocks.request }))
vi.mock('@/platform/auth/permissions', () => ({ hasScope: mocks.write }))
vi.mock('@/app/stores/session.store', () => ({ useSessionStore: () => ({ currentUser: {} }) }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))

function render(kind: 'deployments' | 'runtimes' | 'triggers') {
  return mount(StartupPolicyField, {
    props: { projectId: 'project', kind, resourceId: 'item' },
    global: { stubs: { SelectField: true } },
  })
}

describe('资源启动方式', () => {
  beforeEach(() => {
    mocks.request.mockReset()
    mocks.write.mockReset().mockReturnValue(true)
  })

  it.each(['deployments', 'runtimes', 'triggers'] as const)('%s 只更新启动策略', async kind => {
    mocks.request.mockResolvedValueOnce({ policy: 'required' }).mockResolvedValueOnce({ policy: 'background' })
    const wrapper = render(kind)
    await flushPromises()
    const select = wrapper.getComponent(SelectField)
    expect(select.props('modelValue')).toBe('required')
    select.vm.$emit('update:modelValue', 'background')
    await flushPromises()
    expect(mocks.request).toHaveBeenLastCalledWith('/system/projects/project/startup-policy/' + kind + '/item', {
      method: 'PUT', body: { policy: 'background' },
    })
    expect(select.props('modelValue')).toBe('background')
    wrapper.unmount()
  })

  it('无写权限时只读，切换资源后忽略旧响应', async () => {
    mocks.write.mockReturnValue(false)
    let done!: (value: { policy: string }) => void
    mocks.request.mockReturnValueOnce(new Promise(resolve => { done = resolve }))
      .mockResolvedValueOnce({ policy: 'background' })
    const wrapper = render('runtimes')
    await wrapper.setProps({ resourceId: 'next' })
    await flushPromises()
    done({ policy: 'required' })
    await flushPromises()
    const select = wrapper.getComponent(SelectField)
    expect(select.props('disabled')).toBe(true)
    expect(select.props('modelValue')).toBe('background')
    select.vm.$emit('update:modelValue', 'required')
    expect(mocks.request).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('保存失败时保留原值并提示', async () => {
    mocks.request.mockResolvedValueOnce({ policy: 'required' }).mockRejectedValueOnce(new Error('failed'))
    const wrapper = render('triggers')
    await flushPromises()
    const select = wrapper.getComponent(SelectField)
    select.vm.$emit('update:modelValue', 'background')
    await flushPromises()
    expect(wrapper.get('[role=alert]').text()).toBe('startup.saveError')
    expect(select.props('modelValue')).toBe('required')
    wrapper.unmount()
  })
})
