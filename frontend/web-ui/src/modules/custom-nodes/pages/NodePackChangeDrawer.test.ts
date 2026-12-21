import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { i18n } from '@/platform/i18n'
import { ApiError } from '@/shared/api/error'
import FilePicker from '@/shared/ui/components/FilePicker.vue'
import { commitNodePackChange, getNodePackOperation, previewNodePackChange, type ChangeIntent } from '../services/node-pack-status.service'
import { preview, receipt, status } from '../services/node-pack-fixtures.spec-helper'
import NodePackChangeDrawer from './NodePackChangeDrawer.vue'

vi.mock('../services/node-pack-status.service')
vi.mock('../services/node-pack-change', async importOriginal => ({
  ...await importOriginal<typeof import('../services/node-pack-change')>(),
  inspectArchive: async () => ({ id: 'fixture.nodes', publisherId: 'publisher', releaseId: '3', backend: { version: '3' }, ui: { version: '3' } }),
}))
const key = 'drawer.test'
async function setup(intent?: ChangeIntent) {
  vi.mocked(previewNodePackChange).mockResolvedValue(preview())
  const wrapper = mount(NodePackChangeDrawer, {
    props: { intent: null, canWrite: true, storageKey: key, status: status() },
    global: { plugins: [i18n], stubs: { Teleport: true } },
  })
  if (intent) await wrapper.setProps({ intent })
  await flushPromises()
  return wrapper
}
describe('NodePackChangeDrawer', () => {
  afterEach(() => {
    localStorage.removeItem(key)
    vi.resetAllMocks()
  })
  it('stages selected parts and resets preview when the immediate enable choice changes', async () => {
    const wrapper = await setup({ action: 'install' })
    const zip = new File(['a'], 'test.zip')
    wrapper.getComponent(FilePicker).vm.$emit('update:modelValue', zip)
    await flushPromises()
    await wrapper.get('[data-testid="pack-backend"]').setValue(false)
    await wrapper.get('[data-testid="pack-preview"]').trigger('click')
    await flushPromises()
    expect(previewNodePackChange).toHaveBeenCalledWith({ action: 'install', node_pack_id: 'fixture.nodes', parts: ['ui'], enabled: false }, zip, expect.any(AbortSignal))
    expect(wrapper.get('[data-testid="pack-confirm"]').attributes('disabled')).toBeUndefined()
    await wrapper.get('[data-testid="pack-enable-after"]').setValue(true)
    expect(wrapper.find('[data-testid="pack-confirm"]').exists()).toBe(false)
    await wrapper.get('[data-testid="pack-preview"]').trigger('click')
    await flushPromises()
    vi.mocked(commitNodePackChange).mockImplementation(async (_, id) => receipt(id))
    await wrapper.get('[data-testid="pack-confirm"]').trigger('click')
    await flushPromises()
    expect(commitNodePackChange).toHaveBeenCalledWith(expect.objectContaining({ enabled: true, parts: ['ui'] }), expect.any(String), 'rev', zip)
    expect(wrapper.emitted('changed')).toHaveLength(1)
    wrapper.unmount()
  })
  it('prevents an uninstall with a runtime blocker and shows affected projects', async () => {
    const wrapper = await setup({ action: 'uninstall', node_pack_id: 'fixture.nodes' })
    vi.mocked(previewNodePackChange).mockResolvedValue({
      ...preview(), blockers: ['runtime_busy_or_unconfirmed'], warnings: [{ reason: 'runtime_in_use' }],
      impact: { services: [{ project_id: 'line-a', service_id: 'svc', instance_id: 'id', name: 'listener' }] },
    })
    await wrapper.get('[data-testid="pack-preview"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('line-a')
    expect(wrapper.get('[data-testid="pack-confirm"]').attributes('disabled')).toBeDefined()
    expect(commitNodePackChange).not.toHaveBeenCalled()
    wrapper.unmount()
  })
  it('revokes old previews on external changes without reselecting the backend or replacing the selected version', async () => {
    const wrapper = await setup({ action: 'rollback', node_pack_id: 'fixture.nodes' })
    await wrapper.get('[data-testid="pack-backend"]').setValue(false)
    let resolve!: (result: ReturnType<typeof preview>) => void
    vi.mocked(previewNodePackChange).mockReturnValueOnce(new Promise(done => { resolve = done }))
    await wrapper.get('[data-testid="pack-preview"]').trigger('click')
    const signal = vi.mocked(previewNodePackChange).mock.calls[0][2]!
    expect(signal.aborted).toBe(false)
    await wrapper.setProps({ status: { ...status(), generation: 8 } })
    expect(signal.aborted).toBe(true)
    resolve(preview())
    await flushPromises()
    expect(wrapper.find('[data-testid="pack-confirm"]').exists()).toBe(false)
    expect(wrapper.get<HTMLInputElement>('[data-testid="pack-backend"]').element.checked).toBe(false)
    expect(wrapper.get<HTMLInputElement>('[data-testid="pack-ui"]').element.checked).toBe(true)
    vi.mocked(previewNodePackChange).mockResolvedValue({ ...preview(), generation: 8 })
    await wrapper.get('[data-testid="pack-preview"]').trigger('click')
    await flushPromises()
    expect(previewNodePackChange).toHaveBeenLastCalledWith({
      node_pack_id: 'fixture.nodes', action: 'rollback', parts: ['ui'], versions: { ui: '1.0' },
    }, undefined, expect.any(AbortSignal))
    expect(wrapper.find('[data-testid="pack-confirm"]').exists()).toBe(true)
    wrapper.unmount()
  })
  it('cancels a preflight upload on unmount without submitting', async () => {
    const wrapper = await setup({ action: 'install' })
    wrapper.getComponent(FilePicker).vm.$emit('update:modelValue', new File(['a'], 'sample.zip'))
    await flushPromises()
    vi.mocked(previewNodePackChange).mockReturnValueOnce(new Promise(() => {}))
    await wrapper.get('[data-testid="pack-preview"]').trigger('click')
    const signal = vi.mocked(previewNodePackChange).mock.calls[0][2]!
    wrapper.unmount()
    expect(signal.aborted).toBe(true)
    expect(commitNodePackChange).not.toHaveBeenCalled()
  })
  it('preserves rollback target and looks up the same operation after a lost response, without replay', async () => {
    const wrapper = await setup({ action: 'rollback', node_pack_id: 'fixture.nodes' })
    await wrapper.get('[data-testid="pack-ui"]').setValue(false)
    await wrapper.get('[data-testid="pack-preview"]').trigger('click')
    await flushPromises()
    expect(previewNodePackChange).toHaveBeenCalledWith(preview().change, undefined, expect.any(AbortSignal))
    vi.mocked(commitNodePackChange).mockRejectedValue(new ApiError(0, { message: 'disconnect' }))
    vi.mocked(getNodePackOperation).mockRejectedValueOnce(new ApiError(404, { message: 'unknown' }))
    const submit = wrapper.get('[data-testid="pack-confirm"]')
    await Promise.all([submit.trigger('click'), submit.trigger('click')])
    await flushPromises()
    const id = localStorage.getItem(key)!
    expect(getNodePackOperation).toHaveBeenCalledWith(id)
    expect(wrapper.text()).toContain(id)
    wrapper.unmount()
    vi.mocked(getNodePackOperation).mockResolvedValue(receipt(id))
    const restored = await setup()
    restored.vm.reopen()
    await flushPromises()
    expect(restored.text()).toContain('1.0')
    expect(restored.emitted('changed')).toHaveLength(1)
    expect(commitNodePackChange).toHaveBeenCalledTimes(1)
    expect(localStorage.getItem(key)).toBeNull()
    restored.unmount()
  })
  it('invalidates an expired confirmation and a server-side conflict before accepting another submission', async () => {
    const wrapper = await setup({ action: 'disable', node_pack_id: 'fixture.nodes' })
    vi.mocked(previewNodePackChange).mockResolvedValueOnce({ ...preview(), expires_at: 1 })
    await wrapper.get('[data-testid="pack-preview"]').trigger('click')
    await flushPromises()
    await new Promise(resolve => setTimeout(resolve, 10))
    expect(wrapper.find('[data-testid="pack-confirm"]').exists()).toBe(false)
    expect(commitNodePackChange).not.toHaveBeenCalled()
    vi.mocked(commitNodePackChange).mockRejectedValue(new ApiError(409, { message: 'changed' }))
    vi.mocked(getNodePackOperation).mockRejectedValue(new ApiError(404, { message: 'unregistered' }))
    await wrapper.get('[data-testid="pack-preview"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="pack-confirm"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="pack-confirm"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('changed')
    expect(localStorage.getItem(key)).toBeNull()
    wrapper.unmount()
  })
})
