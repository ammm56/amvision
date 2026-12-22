import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { i18n } from '@/platform/i18n'
import { ApiError } from '@/shared/api/error'
import FilePicker from '@/shared/ui/components/FilePicker.vue'
import { inspectArchive, type Distribution } from '../services/node-pack-change'
import { commitNodePackChange, getNodePackOperation, previewNodePackChange, type ChangeIntent } from '../services/node-pack-status.service'
import { preview, receipt, status } from '../services/node-pack-fixtures.spec-helper'
import NodePackChangeDrawer from './NodePackChangeDrawer.vue'

vi.mock('../services/node-pack-status.service')
vi.mock('../services/node-pack-change', async importOriginal => ({
  ...await importOriginal<typeof import('../services/node-pack-change')>(),
  inspectArchive: vi.fn(async () => ({ id: 'fixture.nodes', publisherId: 'publisher', releaseId: '3', backend: { version: '3' }, ui: { version: '3' } })),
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
  it('allows staging with a missing pack and blocks activation with actionable version details', async () => {
    const wrapper = await setup({ action: 'install' })
    wrapper.getComponent(FilePicker).vm.$emit('update:modelValue', new File(['a'], 'pack.zip'))
    await flushPromises()
    const issue = { node_pack_id: 'fixture.nodes', version: '3.0', dependency: 'opencv.nodes',
      code: 'pack_missing', required: '>=0.1.10 <0.2', blocking: false }
    vi.mocked(previewNodePackChange).mockResolvedValueOnce({ ...preview(), dependency_issues: [issue] })
    await wrapper.get('[data-testid="pack-preview"]').trigger('click')
    await flushPromises()
    const panel = wrapper.get('.pack-causes')
    expect(panel.text()).toContain(i18n.global.t('customNodes.dependencies.beforeEnable'))
    expect(panel.text()).toContain(i18n.global.t('customNodes.dependencies.install'))
    expect(panel.text()).toContain('opencv.nodes')
    expect(panel.text()).toContain('>=0.1.10 <0.2')
    expect(wrapper.get('[data-testid="pack-confirm"]').attributes('disabled')).toBeUndefined()
    await wrapper.get('[data-testid="pack-enable-after"]').setValue(true)
    vi.mocked(previewNodePackChange).mockResolvedValueOnce({
      ...preview(), blockers: [{ reason: 'backend_unavailable', node_pack_id: 'fixture.nodes' }, 'runtime_in_use'],
      dependency_issues: [{ ...issue, code: 'pack_version', actual: '0.1.8', blocking: true }],
    })
    await wrapper.get('[data-testid="pack-preview"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('.pack-causes [role="alert"]').text()).toContain('0.1.8')
    expect(wrapper.text()).toContain(i18n.global.t('customNodes.dependencies.switchVersion'))
    expect(wrapper.text()).not.toContain(i18n.global.t('customNodes.managed.backend_unavailable'))
    expect(wrapper.text()).toContain(i18n.global.t('customNodes.managed.runtime_in_use'))
    expect(wrapper.get('[data-testid="pack-confirm"]').attributes('disabled')).toBeDefined()
    expect(commitNodePackChange).not.toHaveBeenCalled()
    wrapper.unmount()
  })
  it('groups blocked dependencies by package and keeps each requirement with a shared remedy', async () => {
    const wrapper = await setup({ action: 'rollback', node_pack_id: 'fixture.nodes' })
    const owner = { node_pack_id: 'fixture.nodes', version: '1.0', blocking: true }
    vi.mocked(previewNodePackChange).mockResolvedValueOnce({
      ...preview(), blockers: [{ reason: 'backend_unavailable', node_pack_id: 'fixture.nodes' }],
      dependency_issues: [
        { ...owner, dependency: 'amvar-offline-missing', code: 'python_missing', required: '>=1' },
        { ...owner, dependency: 'packaging', code: 'python_version', required: '>=999', actual: '26.4' },
      ],
    })
    await wrapper.get('[data-testid="pack-preview"]').trigger('click')
    await flushPromises()
    const panel = wrapper.get('.pack-causes')
    expect(panel.findAll('.status-badge--danger')).toHaveLength(1)
    expect(panel.findAll('.pack-causes__row')).toHaveLength(2)
    expect(panel.findAll('p').map(item => item.text())).toEqual([i18n.global.t('customNodes.dependencies.repairPython')])
    expect(panel.text()).toContain('26.4')
    expect(wrapper.find('.pack-impact__summary').exists()).toBe(false)
    expect(wrapper.get('.technical').attributes('open')).toBeUndefined()
    expect(wrapper.get('.technical').text()).toContain(i18n.global.t('customNodes.managed.expires'))
    expect(wrapper.find('.check-heading .status-badge--success').exists()).toBe(false)
    wrapper.unmount()
  })
  it('keeps the selected installed parts when a previous ZIP finishes reading', async () => {
    const wrapper = await setup({ action: 'upgrade', node_pack_id: 'fixture.nodes' })
    const library = status()
    for (const part of ['backend', 'ui'] as const) {
      const side = library.packages['fixture.nodes'][part]
      side.versions = { ...side.versions, '3.0': side.versions['2.0'] }
      side.upgrade_versions = ['3.0']
    }
    await wrapper.setProps({ status: { ...library, generation: 8 } })
    let finish!: (value: Distribution) => void
    vi.mocked(inspectArchive).mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    wrapper.getComponent(FilePicker).vm.$emit('update:modelValue', new File(['a'], 'slow.zip'))
    await wrapper.findAll('input[type=radio]')[1].setValue()
    await wrapper.get('[data-testid="pack-ui"]').setValue(false)
    finish({ id: 'fixture.nodes', publisherId: 'publisher', releaseId: '4', ui: { version: '4' } })
    await flushPromises()
    await wrapper.get('[data-testid="pack-preview"]').trigger('click')
    expect(previewNodePackChange).toHaveBeenCalledWith({
      action: 'upgrade', node_pack_id: 'fixture.nodes', parts: ['backend'], versions: { backend: '3.0' },
    }, undefined, expect.any(AbortSignal))
    wrapper.unmount()
  })
  it('only offers installed upgrade versions selected by the host for each part', async () => {
    const wrapper = await setup({ action: 'upgrade', node_pack_id: 'fixture.nodes' })
    expect(wrapper.find('input[type=radio]').exists()).toBe(false)
    const library = status()
    const backend = library.packages['fixture.nodes'].backend
    backend.versions = { ...backend.versions, '2.10': backend.versions['2.0'] }
    backend.upgrade_versions = ['2.10']
    await wrapper.setProps({ status: { ...library, generation: 8 } })
    await wrapper.findAll('input[type=radio]')[1].setValue()
    await wrapper.get('[data-testid="pack-preview"]').trigger('click')
    expect(previewNodePackChange).toHaveBeenCalledWith({
      action: 'upgrade', node_pack_id: 'fixture.nodes', parts: ['backend'], versions: { backend: '2.10' },
    }, undefined, expect.any(AbortSignal))
    wrapper.unmount()
  })
  it('identifies the malformed declaration without showing raw error details', async () => {
    const wrapper = await setup({ action: 'install' })
    wrapper.getComponent(FilePicker).vm.$emit('update:modelValue', new File(['a'], 'pack.zip'))
    await flushPromises()
    vi.mocked(previewNodePackChange).mockRejectedValueOnce(new ApiError(400, {
      message: 'Invalid', details: { reason: 'incomplete_dependency', provider: 'opencv.nodes', debug: 'private-path' },
    }))
    await wrapper.get('[data-testid="pack-preview"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('opencv.nodes')
    expect(wrapper.text()).toContain('versionRange')
    expect(wrapper.text()).not.toContain('private-path')
    expect(wrapper.find('[data-testid="pack-confirm"]').exists()).toBe(false)
    wrapper.unmount()
  })
  it('prevents an uninstall with a runtime blocker and shows affected projects', async () => {
    const wrapper = await setup({ action: 'uninstall', node_pack_id: 'fixture.nodes' })
    vi.mocked(previewNodePackChange).mockResolvedValue({
      ...preview(), blockers: ['runtime_busy_or_unconfirmed'], warnings: [{ reason: 'runtime_in_use' }],
      impact: { runtimes: [{ project_id: 'line-a', application_id: 'app', runtime_id: 'id', name: 'listener', state: 'running', release: 'busy_or_unconfirmed' }] },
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
