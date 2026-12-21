import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { apiV2Request as apiRequest } from '@/shared/api/http-client'
import type { WorkflowAppRuntime } from '@/workflows/workflow-editor/types'
import WorkflowRuntimeDeviceHealth from '@/workflows/workflow-editor/components/WorkflowRuntimeDeviceHealth.vue'
import { extensionCatalog } from '@/platform/extensions/runtime'
import type { ExtensionCatalog } from '@/platform/extensions/types'
import mvsMaintenance from '../maintenance.json'
import manifest from '../../manifest.json'

vi.mock('@/shared/api/http-client', () => ({ apiV2Request: vi.fn() }))
beforeEach(() => {
  extensionCatalog.value = {
    extensions: { [manifest.id]: { ui_digest: 'b'.repeat(64), activation: 7, extension: { maintenance: mvsMaintenance } } },
  } as unknown as ExtensionCatalog
})

const idle = {
  format_id: 'amvar.runtime-device-status.v1',
  provider: 'Hikrobot MVS',
  serial_number: 'SN1',
  state: 'idle',
  state_token: 'token-1',
  actions: ['reconnect', 'release'],
  available: true,
}
const blocked = {
  ...idle, serial_number: 'SN2', state: 'blocked', state_token: 'token-2', actions: ['reset'], available: false,
}
const released = { ...idle, state: 'released', state_token: 'released', actions: ['reconnect'], available: false }

function snapshot(devices = [idle, blocked], overrides: Partial<WorkflowAppRuntime> = {}) {
  return {
    workflow_runtime_id: 'runtime/1',
    active_revision_id: 'revision-3',
    revision_generation: 3,
    worker_instance_id: 'worker-1',
    observed_state: 'running',
    desired_state: 'running',
    heartbeat_at: new Date().toISOString(),
    heartbeat_timeout_seconds: 10,
    health_summary: { worker_resources: { devices } },
    ...overrides,
  } as WorkflowAppRuntime
}

async function panel(runtime = snapshot(), canWrite = true) {
  const wrapper = mount(WorkflowRuntimeDeviceHealth, { props: { runtime, canWrite } })
  await flushPromises()
  return wrapper
}

enableAutoUnmount(afterEach)
afterEach(() => {
  vi.useRealTimers()
  vi.resetAllMocks()
  extensionCatalog.value = null
})

describe('运行实例设备维护', () => {
  it('禁用或移除包之后，旧快照中的维护操作不能激活', async () => {
    extensionCatalog.value = null
    const wrapper = await panel(snapshot([blocked, released]))
    expect(extensionCatalog.value).toBeNull()
    expect(wrapper.findAll('article')).toHaveLength(2)
    expect(wrapper.text()).toContain('已释放')
    expect(wrapper.text()).not.toContain('暂停使用')
    expect(wrapper.find('button').exists()).toBe(false)
    expect(apiRequest).not.toHaveBeenCalled()
  })
  it('按实例、修订、Worker 和设备发送已确认的操作，同设备在途时另一台仍可操作', async () => {
    let finish!: (result: typeof released) => void
    vi.mocked(apiRequest).mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    const wrapper = await panel()
    const [first, second] = wrapper.findAll('article')
    await first.findAll('button')[1].trigger('click')
    expect(first.text()).toContain('确认无其他程序占用')
    expect(first.text()).toContain('重启后仍保持暂停')
    const submit = first.get('button[type="submit"]')
    const input = first.get('input[maxlength="256"]')
    await input.setValue('  ')
    expect(submit.attributes('disabled')).toBeDefined()
    await input.setValue('  工位调试  ')
    await first.get('form').trigger('submit')
    expect(apiRequest).not.toHaveBeenCalled()
    await first.get('input[type="checkbox"]').setValue(true)
    await wrapper.setProps({ runtime: snapshot([{ ...idle, state: 'checking', actions: [], available: false }, blocked]) })
    expect(submit.attributes('disabled')).toBeDefined()
    await first.get('form').trigger('submit')
    expect(apiRequest).not.toHaveBeenCalled()
    await wrapper.setProps({ runtime: snapshot([blocked, { ...idle, actions: ['release', 'reconnect'] }]) })
    expect(submit.attributes('disabled')).toBeUndefined()
    expect((input.element as HTMLInputElement).value.trim()).toBe('工位调试')
    await wrapper.setProps({ runtime: snapshot() })
    const form = first.get('form')
    await Promise.all([form.trigger('submit'), form.trigger('submit')])
    expect(apiRequest).toHaveBeenCalledTimes(1)
    expect(apiRequest).toHaveBeenCalledWith('/workflows/app-runtimes/runtime%2F1/devices/actions', {
      method: 'POST',
      body: {
        node_pack_id: manifest.id, ui_digest: 'b'.repeat(64), activation: 7,
        action: {
          format_id: 'amvar.runtime-device-action.v1',
          provider: 'Hikrobot MVS', serial_number: 'SN1', action: 'release', state_token: 'token-1',
          workflow_runtime_revision_id: 'revision-3', runtime_generation: 3, worker_instance_id: 'worker-1',
          reason: '工位调试', confirmed: true,
        },
      },
    })
    expect(first.find('button').exists()).toBe(false)
    await second.get('button').trigger('click')
    expect(second.text()).toContain('不会清除未决文件或补拍')
    expect(second.text()).toContain('确认现场安全')
    finish(released)
    await flushPromises()
    expect(wrapper.emitted('refresh')).toHaveLength(1)
    expect(first.find('button').exists()).toBe(false)
    expect(first.text()).toContain('等待新心跳')
    expect(first.text()).not.toContain('空闲 · 可借用')
    await wrapper.setProps({ runtime: snapshot([released, blocked]) })
    expect(first.text()).toContain('已释放 · 暂停使用')
    expect(first.text()).toContain('确认无其他程序占用')
    expect(first.findAll('button')).toHaveLength(1)
    await first.get('button').trigger('click')
    expect(first.text()).toContain('不会触发拍摄或补拍')
    expect(second.find('form').exists()).toBe(true)
  })

  it('只读、缺失身份、占用、停止和历史快照均不能操作', async () => {
    const wrapper = await panel(snapshot(), false)
    expect(wrapper.find('button').exists()).toBe(false)
    for (const runtime of [
      snapshot([idle], { worker_instance_id: null }),
      snapshot([idle], { active_revision_id: null }),
      snapshot([idle], { revision_generation: 0 }),
      snapshot([idle], { desired_state: 'stopped' }),
      snapshot([idle], { observed_state: 'stopping' }),
      snapshot([idle], { heartbeat_at: '2000-01-01T00:00:00Z' }),
      snapshot([idle], { health_summary: { worker_resources: { expired_operation: true, devices: [idle] } } }),
      snapshot([{ ...idle, state: 'leased' }]),
      snapshot([{ ...idle, provider: 'other' }]),
      snapshot([{ ...idle, provider: 'constructor' }]),
      snapshot([{ ...idle, actions: ['reset'] }]),
      snapshot([{ ...idle, actions: ['unknown'] }]),
      snapshot([{ ...idle, state_token: '' }]),
    ]) {
      await wrapper.setProps({ runtime, canWrite: true })
      expect(wrapper.find('button').exists()).toBe(false)
    }
  })

  it('心跳超时、令牌变化和 Worker 切换撤销未提交的确认', async () => {
    vi.useFakeTimers()
    const wrapper = await panel(snapshot([idle]))
    await wrapper.get('button').trigger('click')
    await wrapper.get('input[type="checkbox"]').setValue(true)
    await wrapper.setProps({ runtime: snapshot([{ ...idle, state_token: 'next' }]) })
    expect(wrapper.find('form').exists()).toBe(false)
    await wrapper.get('button').trigger('click')
    expect((wrapper.get('input[type="checkbox"]').element as HTMLInputElement).checked).toBe(false)
    await wrapper.setProps({ runtime: snapshot([idle], { worker_instance_id: 'next' }) })
    expect(wrapper.find('form').exists()).toBe(false)
    await flushPromises()
    expect(wrapper.find('form').exists()).toBe(false)
    await wrapper.get('button').trigger('click')
    await vi.advanceTimersByTimeAsync(10001)
    expect(wrapper.text()).toContain('历史快照')
    expect(wrapper.find('button').exists()).toBe(false)
    expect(apiRequest).not.toHaveBeenCalled()
  })

  it('异常复位被拒绝后显示原因并刷新，切换同序列号实例不保留错误', async () => {
    vi.mocked(apiRequest).mockRejectedValueOnce(new Error('状态已改变'))
    const wrapper = await panel(snapshot([blocked]))
    await wrapper.get('button').trigger('click')
    await wrapper.get('input[maxlength]').setValue('复核完成')
    await wrapper.get('input[type="checkbox"]').setValue(true)
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('状态已改变')
    expect(wrapper.emitted('refresh')).toHaveLength(1)
    await wrapper.setProps({ runtime: snapshot([blocked], { workflow_runtime_id: 'runtime/2' }) })
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  })
})
