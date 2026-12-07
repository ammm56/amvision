import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { usePreferencesStore } from '@/app/stores/preferences.store'
import { useSessionStore } from '@/app/stores/session.store'
import { useProjectStore } from '@/app/stores/project.store'
import { i18n } from '@/platform/i18n'
import SelectField from '@/shared/ui/components/Select.vue'
import { getWorkflowRuntimePreviewSnapshot } from '@/workflows/workflow-editor/services/workflow-runtime-preview.service'
import { listWorkflowAppRuntimes } from '@/workflows/workflow-editor/services/workflow-runtime.service'
import SettingsStartupPagePanel from './SettingsStartupPagePanel.vue'

vi.mock('@/workflows/workflow-editor/services/workflow-runtime-preview.service', () => ({
  getWorkflowRuntimePreviewSnapshot: vi.fn(),
}))
vi.mock('@/workflows/workflow-editor/services/workflow-runtime.service', () => ({
  listWorkflowAppRuntimes: vi.fn(),
}))

const pagination = { offset: 0, limit: 100, totalCount: 1, hasMore: false, nextOffset: null }
const runtime = {
  workflow_runtime_id: 'workflow-runtime-1',
  project_id: 'project-1',
  application_id: 'workflow-app-1',
  display_name: '生产 Runtime',
  observed_state: 'running',
  application_summary: { display_name: '空盘检测' },
}
const snapshot = {
  workflow_runtime_id: 'workflow-runtime-1',
  project_id: 'project-1',
  application_id: 'workflow-app-1',
  app_mode: { format_id: 'amvision.workflow-app-mode.v1', displays: [] },
}

enableAutoUnmount(afterEach)

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

function saveAppTarget() {
  usePreferencesStore().setStartupPage({
    mode: 'workflow-runtime-app-mode', projectId: 'project-1',
    applicationId: 'workflow-app-1', workflowRuntimeId: 'workflow-runtime-1',
  })
}

describe('SettingsStartupPagePanel', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    localStorage.clear()
    setActivePinia(createPinia())
    usePreferencesStore().initializePreferences()
    useProjectStore().$patch({
      selectedProjectId: 'project-1',
      projects: [{
        project_id: 'project-1',
        display_name: '默认项目',
        description: null,
        metadata: {},
        project_source: 'local_disk',
        storage_prefix: 'projects/project-1',
      }],
    })
    const session = useSessionStore()
    session.currentUser = { principal_id: 'admin', scopes: ['*'], project_ids: [], allowed_pages: null } as never
    session.bootstrap = { visible_projects: useProjectStore().projects } as never
    usePreferencesStore().setStartupPrincipal(session.currentUser)
    vi.mocked(listWorkflowAppRuntimes).mockResolvedValue({ items: [runtime], pagination } as never)
    vi.mocked(getWorkflowRuntimePreviewSnapshot).mockResolvedValue(snapshot as never)
  })

  it('validates and saves one Runtime App Mode target', async () => {
    const wrapper = mount(SettingsStartupPagePanel, { global: { plugins: [i18n] } })
    await flushPromises()

    await wrapper.findAll('.settings-segmented-control button')[1]!.trigger('click')
    await wrapper.get('.settings-startup-page-runtime-field .ui-select__button').trigger('click')
    await wrapper.get('.settings-startup-page-runtime-field .ui-select__option').trigger('click')
    await flushPromises()
    await wrapper.get('.ui-button--primary').trigger('click')
    await flushPromises()

    expect(usePreferencesStore().startupPage).toEqual({
      mode: 'workflow-runtime-app-mode',
      projectId: 'project-1',
      applicationId: 'workflow-app-1',
      workflowRuntimeId: 'workflow-runtime-1',
    })
    expect(getWorkflowRuntimePreviewSnapshot).toHaveBeenCalledWith('workflow-runtime-1', expect.any(AbortSignal))
    wrapper.unmount()
  })

  it('does not save a Runtime version without App Mode', async () => {
    vi.mocked(getWorkflowRuntimePreviewSnapshot).mockResolvedValue({ ...snapshot, app_mode: null } as never)
    const wrapper = mount(SettingsStartupPagePanel, { global: { plugins: [i18n] } })
    await flushPromises()

    await wrapper.findAll('.settings-segmented-control button')[1]!.trigger('click')
    await wrapper.get('.settings-startup-page-runtime-field .ui-select__button').trigger('click')
    await wrapper.get('.settings-startup-page-runtime-field .ui-select__option').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('未配置应用模式')
    expect(wrapper.get('.ui-button--primary').attributes('disabled')).toBeDefined()
    expect(usePreferencesStore().startupPage).toEqual({ mode: 'default' })
    wrapper.unmount()
  })

  it('keeps the unsaved selection when browser storage fails', async () => {
    const wrapper = mount(SettingsStartupPagePanel, { global: { plugins: [i18n] } })
    await flushPromises()
    await wrapper.findAll('.settings-segmented-control button')[0]!.trigger('click')
    const write = vi.spyOn(Storage.prototype, 'setItem').mockImplementationOnce(() => {
      throw new DOMException('Storage unavailable', 'QuotaExceededError')
    })
    try {
      await wrapper.get('.ui-button--primary').trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('无法保存到此浏览器')
      expect(usePreferencesStore().startupPage).toEqual({ mode: 'default' })
      expect(wrapper.get('.ui-button--primary').attributes('disabled')).toBeUndefined()
    } finally {
      write.mockRestore()
      wrapper.unmount()
    }
  })

  it('stops obsolete project pagination even when the transport returns after cancellation', async () => {
    const oldPage = deferred<Awaited<ReturnType<typeof listWorkflowAppRuntimes>>>()
    const newPage = deferred<Awaited<ReturnType<typeof listWorkflowAppRuntimes>>>()
    vi.mocked(listWorkflowAppRuntimes).mockReturnValueOnce(oldPage.promise).mockReturnValueOnce(newPage.promise)
    saveAppTarget()
    const wrapper = mount(SettingsStartupPagePanel, { global: { plugins: [i18n] } })
    await flushPromises()
    const signal = vi.mocked(listWorkflowAppRuntimes).mock.calls[0]![1]!
    wrapper.findAllComponents(SelectField)[0]!.vm.$emit('update:model-value', 'project-2')
    await flushPromises()
    expect(signal.aborted).toBe(true)
    oldPage.resolve({ items: [runtime], pagination: { ...pagination, hasMore: true, nextOffset: 100 } } as never)
    await flushPromises()
    expect(listWorkflowAppRuntimes).toHaveBeenCalledTimes(2)
    expect(getWorkflowRuntimePreviewSnapshot).not.toHaveBeenCalled()
    expect(wrapper.findAllComponents(SelectField)[1]!.props('disabled')).toBe(true)
    newPage.resolve({ items: [], pagination } as never)
    await flushPromises()
    expect(wrapper.findAllComponents(SelectField)[1]!.props('disabled')).toBe(false)
  })

  it('cancels initialization on unmount without requesting later pages or validating the saved target', async () => {
    const page = deferred<Awaited<ReturnType<typeof listWorkflowAppRuntimes>>>()
    vi.mocked(listWorkflowAppRuntimes).mockReturnValueOnce(page.promise)
    saveAppTarget()
    const wrapper = mount(SettingsStartupPagePanel, { global: { plugins: [i18n] } })
    await flushPromises()
    const signal = vi.mocked(listWorkflowAppRuntimes).mock.calls[0]![1]!
    wrapper.unmount()
    expect(signal.aborted).toBe(true)
    page.resolve({ items: [runtime], pagination: { ...pagination, hasMore: true, nextOffset: 100 } } as never)
    await flushPromises()
    expect(listWorkflowAppRuntimes).toHaveBeenCalledTimes(1)
    expect(getWorkflowRuntimePreviewSnapshot).not.toHaveBeenCalled()
  })

  it('cancels app-mode loading on mode change and reloads when returning', async () => {
    const page = deferred<Awaited<ReturnType<typeof listWorkflowAppRuntimes>>>()
    vi.mocked(listWorkflowAppRuntimes).mockReturnValueOnce(page.promise)
    saveAppTarget()
    const wrapper = mount(SettingsStartupPagePanel, { global: { plugins: [i18n] } })
    await flushPromises()
    const signal = vi.mocked(listWorkflowAppRuntimes).mock.calls[0]![1]!
    await wrapper.findAll('.settings-segmented-control button')[0]!.trigger('click')
    expect(signal.aborted).toBe(true)
    await wrapper.findAll('.settings-segmented-control button')[1]!.trigger('click')
    await flushPromises()
    page.reject(new Error('obsolete request'))
    await flushPromises()
    expect(wrapper.text()).not.toContain('obsolete request')
    expect(listWorkflowAppRuntimes).toHaveBeenCalledTimes(2)
    expect(getWorkflowRuntimePreviewSnapshot).toHaveBeenCalledTimes(1)
  })

  it('retains full pagination before validating a saved target on a later page', async () => {
    saveAppTarget()
    vi.mocked(listWorkflowAppRuntimes)
      .mockResolvedValueOnce({ items: [], pagination: { ...pagination, hasMore: true, nextOffset: 100 } } as never)
      .mockResolvedValueOnce({ items: [runtime], pagination: { ...pagination, offset: 100 } } as never)
    const wrapper = mount(SettingsStartupPagePanel, { global: { plugins: [i18n] } })
    await flushPromises()
    const calls = vi.mocked(listWorkflowAppRuntimes).mock.calls
    expect(calls.map(([query]) => query?.offset)).toEqual([0, 100])
    expect(calls[0]![1]).toBe(calls[1]![1])
    expect(getWorkflowRuntimePreviewSnapshot).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('生产 Runtime')
  })

  it('allows retrying a failed load without changing mode', async () => {
    saveAppTarget()
    vi.mocked(listWorkflowAppRuntimes).mockRejectedValueOnce(new Error('load failed'))
    const wrapper = mount(SettingsStartupPagePanel, { global: { plugins: [i18n] } })
    await flushPromises()
    expect(getWorkflowRuntimePreviewSnapshot).not.toHaveBeenCalled()
    await wrapper.findAll('.settings-segmented-control button')[1]!.trigger('click')
    await flushPromises()
    expect(listWorkflowAppRuntimes).toHaveBeenCalledTimes(2)
    expect(getWorkflowRuntimePreviewSnapshot).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).not.toContain('load failed')
  })

  it('aborts obsolete validation and keeps the newly selected runtime', async () => {
    const oldPreview = deferred<Awaited<ReturnType<typeof getWorkflowRuntimePreviewSnapshot>>>()
    vi.mocked(listWorkflowAppRuntimes).mockResolvedValue({ items: [runtime, { ...runtime, workflow_runtime_id: 'runtime-2' }], pagination } as never)
    vi.mocked(getWorkflowRuntimePreviewSnapshot).mockReturnValueOnce(oldPreview.promise)
      .mockResolvedValueOnce({ ...snapshot, workflow_runtime_id: 'runtime-2' } as never)
    saveAppTarget()
    const wrapper = mount(SettingsStartupPagePanel, { global: { plugins: [i18n] } })
    await flushPromises()
    const signal = vi.mocked(getWorkflowRuntimePreviewSnapshot).mock.calls[0]![1]!
    wrapper.findAllComponents(SelectField)[1]!.vm.$emit('update:model-value', 'runtime-2')
    await flushPromises()
    expect(signal.aborted).toBe(true)
    oldPreview.reject(new Error('obsolete validation'))
    await flushPromises()
    expect(wrapper.text()).not.toContain('obsolete validation')
    expect(wrapper.get('.ui-button--primary').attributes('disabled')).toBeUndefined()
  })

  it.each(['unmount', 'access revision'] as const)('does not save after %s cancels revalidation', async (change) => {
    const pending = deferred<Awaited<ReturnType<typeof getWorkflowRuntimePreviewSnapshot>>>()
    const wrapper = mount(SettingsStartupPagePanel, { global: { plugins: [i18n] } })
    await flushPromises()
    await wrapper.findAll('.settings-segmented-control button')[1]!.trigger('click')
    await flushPromises()
    wrapper.findAllComponents(SelectField)[1]!.vm.$emit('update:model-value', runtime.workflow_runtime_id)
    await flushPromises()
    vi.mocked(getWorkflowRuntimePreviewSnapshot).mockReturnValueOnce(pending.promise)
    await wrapper.get('.ui-button--primary').trigger('click')
    const signal = vi.mocked(getWorkflowRuntimePreviewSnapshot).mock.calls.at(-1)![1]!
    if (change === 'unmount') wrapper.unmount()
    else useSessionStore().accessRevision++
    expect(signal.aborted).toBe(true)
    pending.resolve(snapshot as never)
    await flushPromises()
    expect(usePreferencesStore().startupPage).toEqual({ mode: 'default' })
  })
})
