import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { useProjectStore } from '@/app/stores/project.store'
import { i18n } from '@/platform/i18n'
import { ApiError } from '@/shared/api/error'
import { listInstances, submitServiceCommand, type Instance } from '../services/node-pack-status.service'
import NodePackServices from './NodePackServices.vue'

vi.mock('@/app/stores/project.store', async () => {
  const { reactive } = await import('vue')
  const project = reactive({ selectedProjectId: 'project-1' })
  return { useProjectStore: () => project }
})
vi.mock('../services/node-pack-status.service')

const instance: Instance = {
  instance_id: 'one', project_id: 'project-1', name: 'Example', pack_id: 'listener', service_id: 'udp',
  state: 'stopped', version: 3, config_revision: 2, generation: 5, desired: false, failures: 0, retry_at: 0,
  last_ready_at: null, released_at: null, reason: null,
}
async function setup(canManage = true) {
  vi.mocked(listInstances).mockResolvedValue([instance])
  const wrapper = mount(NodePackServices, {
    props: { canManage, stale: false, packages: { listener: { activation: 1 } }, declarations: { listener: [
      { serviceId: 'udp', resources: ['udp:1234'], timeoutSeconds: 10, schemaVersion: 1, configSchema: {}, capabilities: ['training.anomaly.get'] },
    ] } },
    global: { plugins: [i18n], stubs: { Teleport: true } },
  })
  await flushPromises()
  return wrapper
}
describe('NodePackServices', () => {
  afterEach(() => {
    vi.resetAllMocks()
    vi.useRealTimers()
    useProjectStore().selectedProjectId = 'project-1'
  })
  it('shows status without starting jobs and hides mutations for readers', async () => {
    const wrapper = await setup(false)
    expect(listInstances).toHaveBeenCalledWith('project-1', expect.any(AbortSignal))
    expect(wrapper.text()).toContain('Example')
    expect(wrapper.find('[data-testid="service-create"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="service-start"]').exists()).toBe(false)
    expect(submitServiceCommand).not.toHaveBeenCalled()
    wrapper.unmount()
  })
  it('requires an explicit capability selection and includes both revisions', async () => {
    const wrapper = await setup()
    await wrapper.get('[data-testid="service-start"]').trigger('click')
    const capability = wrapper.get<HTMLInputElement>('input[type="checkbox"]')
    expect(capability.element.checked).toBe(false)
    await capability.setValue(true)
    vi.mocked(submitServiceCommand).mockResolvedValue({ ...instance, state: 'starting' })
    vi.mocked(listInstances).mockResolvedValue([{ ...instance, state: 'unconfirmed' }])
    await wrapper.get('[data-testid="service-confirm"]').trigger('click')
    await flushPromises()
    expect(submitServiceCommand).toHaveBeenCalledWith({
      action: 'start', operation_id: expect.any(String), project_id: 'project-1', expected_version: 3,
      config_revision: 2, capabilities: ['training.anomaly.get'], expected_generation: 1,
    }, 'one')
    expect(wrapper.find('[data-testid="service-stop"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="service-start"]').exists()).toBe(false)
    wrapper.unmount()
  })
  it('rejects invalid configs and retries only by explicit action using the identical command', async () => {
    const wrapper = await setup()
    await wrapper.get('[data-testid="service-create"]').trigger('click')
    await wrapper.get('[data-testid="service-name"]').setValue('line')
    await wrapper.get('[data-testid="service-config"]').setValue('[]')
    await wrapper.get('[data-testid="service-confirm"]').trigger('click')
    expect(submitServiceCommand).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="service-config"]').setValue('{"port":1234}')
    vi.mocked(submitServiceCommand).mockRejectedValueOnce(new ApiError(0, { message: 'offline' })).mockResolvedValue(instance)
    await wrapper.get('[data-testid="service-confirm"]').trigger('click')
    await flushPromises()
    expect(submitServiceCommand).toHaveBeenCalledTimes(1)
    await wrapper.setProps({ packages: { listener: { activation: 7 } } })
    await wrapper.get('[data-testid="service-confirm"]').trigger('click')
    await flushPromises()
    const calls = vi.mocked(submitServiceCommand).mock.calls
    expect(calls[0]).toEqual(calls[1])
    expect(calls[0][0]).toEqual({
      operation_id: expect.any(String), project_id: 'project-1', name: 'line', pack_id: 'listener', service_id: 'udp',
      config: { port: 1234 }, expected_generation: 1,
    })
    wrapper.unmount()
  })
  it('rejects a stale approval even if the selected service still has the same schema', async () => {
    const wrapper = await setup()
    await wrapper.get('[data-testid="service-start"]').trigger('click')
    await wrapper.setProps({ packages: { listener: { activation: 8 } } })
    const submit = wrapper.get<HTMLButtonElement>('[data-testid="service-confirm"]')
    expect(submit.element.disabled).toBe(true)
    await submit.trigger('click')
    expect(submitServiceCommand).not.toHaveBeenCalled()
    wrapper.unmount()
  })
  it('allows unrelated changes and requires fresh confirmation after a service conflict', async () => {
    const wrapper = await setup()
    await wrapper.get('[data-testid="service-configure"]').trigger('click')
    await wrapper.get('[data-testid="service-config"]').setValue('{"port":1234}')
    await wrapper.setProps({ packages: { listener: { activation: 1 }, other: { activation: 12 } } })
    vi.mocked(submitServiceCommand).mockRejectedValueOnce(new ApiError(409, { message: 'conflict' }))
    const submit = wrapper.get<HTMLButtonElement>('[data-testid="service-confirm"]')
    await submit.trigger('click')
    await flushPromises()
    expect(submitServiceCommand).toHaveBeenCalledWith({
      action: 'configure', operation_id: expect.any(String), project_id: 'project-1', expected_version: 3,
      config_revision: 2, expected_generation: 1, config: { port: 1234 },
    }, 'one')
    expect(wrapper.emitted('refresh')).toHaveLength(1)
    expect(wrapper.get<HTMLButtonElement>('[data-testid="service-confirm"]').element.disabled).toBe(true)
    wrapper.unmount()
  })
  it('allows stop when the package becomes unavailable', async () => {
    const wrapper = await setup()
    vi.mocked(listInstances).mockResolvedValueOnce([{ ...instance, desired: true, state: 'running' }])
    await wrapper.vm.reload()
    await wrapper.get('[data-testid="service-stop"]').trigger('click')
    await wrapper.setProps({ packages: {}, declarations: {}, stale: true })
    vi.mocked(submitServiceCommand).mockResolvedValueOnce(instance)
    await wrapper.get('[data-testid="service-confirm"]').trigger('click')
    await flushPromises()
    expect(submitServiceCommand).toHaveBeenCalledWith({
      action: 'stop', operation_id: expect.any(String), project_id: 'project-1', expected_version: 3, config_revision: 2,
    }, 'one')
    wrapper.unmount()
  })
  it('keeps the accepted service visible and recovers a failed refresh without replaying start', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const wrapper = await setup()
    await wrapper.get('[data-testid="service-start"]').trigger('click')
    const started = { ...instance, state: 'starting' as const, desired: true, version: 4 }
    vi.mocked(submitServiceCommand).mockResolvedValueOnce(started)
    vi.mocked(listInstances).mockRejectedValueOnce(new ApiError(0, { message: 'offline' }))
      .mockResolvedValueOnce([{ ...started, state: 'running' }])
    await wrapper.get('[data-testid="service-confirm"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('offline')
    expect(wrapper.find('[data-testid="service-start"]').exists()).toBe(false)
    expect(wrapper.get<HTMLButtonElement>('[data-testid="service-stop"]').element.disabled).toBe(false)
    await wrapper.get('[data-testid="service-stop"]').trigger('click')
    expect(wrapper.get<HTMLButtonElement>('[data-testid="service-confirm"]').element.disabled).toBe(false)
    await vi.advanceTimersByTimeAsync(2000)
    expect(wrapper.text()).not.toContain('offline')
    expect(submitServiceCommand).toHaveBeenCalledTimes(1)
    expect(listInstances).toHaveBeenCalledTimes(3)
    wrapper.unmount()
    await vi.advanceTimersByTimeAsync(90_000)
    expect(listInstances).toHaveBeenCalledTimes(3)
  })
  it('backs off when initial reads fail but stops querying after permission loss', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    vi.mocked(listInstances).mockRejectedValueOnce(new Error('offline'))
      .mockRejectedValueOnce(new Error('offline'))
      .mockRejectedValueOnce(new ApiError(403, { message: 'revoked' }))
    const wrapper = await setup()
    await vi.advanceTimersByTimeAsync(5999)
    expect(listInstances).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(90_000)
    expect(listInstances).toHaveBeenCalledTimes(3)
    expect(wrapper.text()).toContain('revoked')
    expect(wrapper.text()).not.toContain('Example')
    wrapper.unmount()
  })
  it('closes a stale edit and drops responses belonging to the previous project', async () => {
    const wrapper = await setup()
    await wrapper.get('[data-testid="service-configure"]').trigger('click')
    let resolve!: (rows: Instance[]) => void
    vi.mocked(listInstances).mockReturnValueOnce(new Promise(done => { resolve = done })).mockResolvedValue([])
    const old = wrapper.vm.reload()
    const signal = vi.mocked(listInstances).mock.calls.at(-1)![1]!
    useProjectStore().selectedProjectId = 'project-2'
    expect(signal.aborted).toBe(true)
    await flushPromises()
    resolve([instance])
    await old
    expect(wrapper.find('[data-testid="service-confirm"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('Example')
    expect(listInstances).toHaveBeenLastCalledWith('project-2', expect.any(AbortSignal))
    wrapper.unmount()
  })
})
