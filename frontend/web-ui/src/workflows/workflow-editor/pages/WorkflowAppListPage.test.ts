import { DOMWrapper, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { invalidateWorkbenchSnapshots } from '@/shared/api/workbench-snapshot'
import { i18n } from '@/platform/i18n'
import WorkflowAppListPage from './WorkflowAppListPage.vue'
import { listWorkflowApps, type WorkflowAppListResult } from '../services/workflow-app.service'

vi.mock('../services/workflow-app.service', () => ({ listWorkflowApps: vi.fn() }))
let wrapper: ReturnType<typeof mount>
function page(name: string, total = 123, offset = 0): WorkflowAppListResult {
  return { items: [{ application: { application_id: name, display_name: name },
    runtimes: [], primaryRuntime: null, latestVersion: null, triggerCount: 0 }],
  runtimes: [], pagination: { offset, limit: 20, totalCount: total, hasMore: offset + 20 < total, nextOffset: offset + 20 } } as unknown as WorkflowAppListResult
}
async function open(realDrawers = false) {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: WorkflowAppListPage }] })
  await router.push('/')
  await router.isReady()
  wrapper = mount(WorkflowAppListPage, { global: { plugins: [router, i18n], stubs: realDrawers ? {} : {
    WorkflowAppCopyDialog: true, WorkflowAppImportDialog: true, WorkflowAppInfoDrawer: true,
  } } })
  await flushPromises()
}
beforeEach(() => {
  vi.useFakeTimers()
  vi.resetAllMocks()
  invalidateWorkbenchSnapshots()
  setActivePinia(createPinia())
  useProjectStore().selectedProjectId = 'project-1'
  useSessionStore().currentUser = { principal_id: 'reader', scopes: ['workflows:read'], project_ids: [] } as never
  vi.mocked(listWorkflowApps).mockResolvedValue(page('首屏'))
})

it('loads drawers on first use and initializes their fields before reopening', async () => {
  vi.useRealTimers()
  useSessionStore().currentUser = { principal_id: 'writer', scopes: ['workflows:read', 'workflows:write'], project_ids: [] } as never
  await open(true)
  const body = new DOMWrapper(document.body)
  for (const name of ['WorkflowAppInfoDrawer', 'WorkflowAppCopyDialog', 'WorkflowAppImportDialog']) {
    expect(wrapper.findComponent({ name }).exists()).toBe(false)
  }
  async function menu(label: string) {
    await wrapper.get('button[aria-label="更多操作"]').trigger('click')
    await body.findAll('[role="menuitem"]').find(item => item.text() === label)!.trigger('click')
    await vi.waitFor(() => expect(body.find('[role="dialog"]').exists()).toBe(true))
  }
  async function closeDrawer() {
    await body.get('button[aria-label="关闭"]').trigger('click')
    await flushPromises()
    expect(body.find('[role="dialog"]').exists()).toBe(false)
  }

  await menu('编辑信息')
  expect((body.get('input[placeholder="请输入应用名称"]').element as HTMLInputElement).value).toBe('首屏')
  await closeDrawer()
  expect(wrapper.findComponent({ name: 'WorkflowAppInfoDrawer' }).exists()).toBe(true)
  await menu('应用信息')
  expect(body.find('input[placeholder="请输入应用名称"]').exists()).toBe(false)
  expect(body.get('[role="dialog"]').text()).toContain('首屏')
  await closeDrawer()

  await menu('复制应用')
  expect((body.get('input[placeholder="请输入新应用名称"]').element as HTMLInputElement).value).toBe('首屏 · 副本')
  await body.get('input[placeholder="请输入新应用名称"]').setValue('未提交草稿')
  await closeDrawer()
  await menu('复制应用')
  expect((body.get('input[placeholder="请输入新应用名称"]').element as HTMLInputElement).value).toBe('首屏 · 副本')
  await closeDrawer()

  await wrapper.get('[data-app-import-btn]').trigger('click')
  await vi.dynamicImportSettled()
  await flushPromises()
  expect(body.find('input[type="file"]').exists()).toBe(true)
  expect(body.get('[role="dialog"]').text()).toContain('点击或拖入应用文件')
  expect(body.get('input[type="file"]').attributes('accept')).toContain('.zip')
  await closeDrawer()
  expect(listWorkflowApps).toHaveBeenCalledTimes(1)
})
afterEach(() => { wrapper?.unmount(); vi.useRealTimers() })

it('requests only one page and fetches the next page immediately', async () => {
  await open()
  expect(listWorkflowApps).toHaveBeenCalledTimes(1)
  expect(vi.mocked(listWorkflowApps).mock.calls[0]?.[1]).toMatchObject({ offset: 0, limit: 20 })
  expect(wrapper.text()).toContain('首屏')
  vi.mocked(listWorkflowApps).mockResolvedValue(page('第二页', 123, 20))
  await wrapper.findComponent({ name: 'PaginationControls' }).vm.$emit('next')
  await flushPromises()
  expect(listWorkflowApps).toHaveBeenCalledTimes(2)
  expect(vi.mocked(listWorkflowApps).mock.calls[1]?.[1]?.offset).toBe(20)
  expect(wrapper.text()).toContain('第二页')
})

it('debounces search, forwards filters, and distinguishes no match from an empty catalog', async () => {
  await open()
  const search = wrapper.get('input[aria-label="搜索应用名称"]')
  await search.setValue('检测')
  await search.setValue('检测 122')
  expect(listWorkflowApps).toHaveBeenCalledTimes(1)
  vi.mocked(listWorkflowApps).mockResolvedValue({ ...page('', 0), items: [] })
  await vi.advanceTimersByTimeAsync(250)
  await flushPromises()
  expect(listWorkflowApps).toHaveBeenCalledTimes(2)
  expect(vi.mocked(listWorkflowApps).mock.calls[1]?.[1]).toMatchObject({ search: '检测 122', offset: 0 })
  expect(wrapper.text()).toContain('没有匹配的应用')
  expect(wrapper.text()).toContain('清除筛选')
  expect(wrapper.text()).not.toContain('暂无视觉应用')
  await wrapper.findAllComponents({ name: 'Select' })[0]!.vm.$emit('update:modelValue', 'published')
  await flushPromises()
  expect(vi.mocked(listWorkflowApps).mock.calls.at(-1)?.[1]?.publishState).toBe('published')
  const previousCount = vi.mocked(listWorkflowApps).mock.calls.length
  await wrapper.findAll('button').find(button => button.text() === '清除筛选')!.trigger('click')
  await flushPromises()
  expect(listWorkflowApps).toHaveBeenCalledTimes(previousCount + 1)
  expect(vi.mocked(listWorkflowApps).mock.calls.at(-1)?.[1]).toMatchObject({ search: '', publishState: 'all' })
  await vi.advanceTimersByTimeAsync(250)
  expect(listWorkflowApps).toHaveBeenCalledTimes(previousCount + 1)
})

it('cancels the old project request and ignores its late response', async () => {
  let resolveOld!: (result: WorkflowAppListResult) => void
  vi.mocked(listWorkflowApps).mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve }))
  await open()
  const oldSignal = vi.mocked(listWorkflowApps).mock.calls[0]?.[2]
  vi.mocked(listWorkflowApps).mockResolvedValue(page('新项目'))
  useProjectStore().selectedProjectId = 'project-2'
  await flushPromises()
  expect(oldSignal?.aborted).toBe(true)
  resolveOld(page('旧项目'))
  await flushPromises()
  expect(wrapper.text()).toContain('新项目')
  expect(wrapper.text()).not.toContain('旧项目')
})

it('moves to the last valid page after the last row is removed', async () => {
  await open()
  vi.mocked(listWorkflowApps)
    .mockResolvedValueOnce({ ...page('', 20, 20), items: [] })
    .mockResolvedValueOnce(page('最后一页', 20))
  await wrapper.findComponent({ name: 'PaginationControls' }).vm.$emit('next')
  await flushPromises()
  expect(vi.mocked(listWorkflowApps).mock.calls.map(call => call[1]?.offset)).toEqual([0, 20, 0])
  expect(wrapper.text()).toContain('最后一页')
})
