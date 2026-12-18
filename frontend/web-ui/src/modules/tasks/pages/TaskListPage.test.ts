import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { apiRequest, apiRequestWithHeaders } from '@/shared/api/http-client'
import { invalidateWorkbenchSnapshots } from '@/shared/api/workbench-snapshot'
import { i18n } from '@/platform/i18n'
import { getTask, listTasks } from '../services/task.service'
import TaskListPage from './TaskListPage.vue'

vi.mock('@/shared/api/http-client', () => ({ apiRequest: vi.fn(), apiRequestWithHeaders: vi.fn() }))
let wrapper: ReturnType<typeof mount> | undefined

function page(offset = 0) {
  return {
    payload: [{ task_id: `task-${offset}`, task_kind: 'dataset-import', state: 'running',
      project_id: 'project-1', created_at: '2026-12-02T00:00:00Z', progress: { percent: 75 },
      metadata: {}, result: {}, detail_target: { path: '/datasets/imports/import-1' } }],
    headers: new Headers({ 'x-offset': String(offset), 'x-limit': '50', 'x-total-count': '51',
      'x-has-more': String(offset === 0), ...(offset === 0 ? { 'x-next-offset': '50' } : {}) }),
  }
}

beforeEach(() => {
  vi.resetAllMocks()
  invalidateWorkbenchSnapshots()
  setActivePinia(createPinia())
  useProjectStore().selectedProjectId = 'project-1'
  useSessionStore().currentUser = { principal_id: 'reader', scopes: ['tasks:read'], project_ids: [] } as never
  vi.mocked(apiRequestWithHeaders).mockResolvedValue(page())
})
afterEach(() => { wrapper?.unmount(); wrapper = undefined })

it('requests compact pages and renders progress, state and business links without detail payloads', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/tasks', component: TaskListPage }, { path: '/:pathMatch(.*)*', component: { template: '<div />' } },
  ] })
  await router.push('/tasks')
  await router.isReady()
  wrapper = mount(TaskListPage, { global: { plugins: [router, i18n], stubs: {
    ResourceCleanupPanel: true, ResourceDeleteButton: true,
  } } })
  await flushPromises()
  expect(apiRequestWithHeaders).toHaveBeenCalledWith('/tasks', { query: {
    project_id: 'project-1', offset: 0, limit: 50, compact: true,
  } })
  expect(wrapper.get('tbody a').attributes('href')).toBe('/datasets/imports/import-1')
  expect(wrapper.get('[role="progressbar"]').attributes('aria-valuenow')).toBe('75')
  expect(wrapper.text()).toContain('运行中')
  expect(apiRequest).not.toHaveBeenCalled()
  vi.mocked(apiRequestWithHeaders).mockResolvedValue(page(50))
  wrapper.findComponent({ name: 'PaginationControls' }).vm.$emit('next')
  await flushPromises()
  expect(apiRequestWithHeaders).toHaveBeenLastCalledWith('/tasks', { query: {
    project_id: 'project-1', offset: 50, limit: 50, compact: true,
  } })
  expect(wrapper.get('tbody a').text()).toBe('task-50')
  await wrapper.get('tbody a').trigger('click')
  await flushPromises()
  expect(router.currentRoute.value.path).toBe('/datasets/imports/import-1')
})

it('keeps full service requests and detail payloads available to other callers', async () => {
  await listTasks({ projectId: 'project-1' })
  expect(apiRequestWithHeaders).toHaveBeenCalledWith('/tasks', { query: {
    project_id: 'project-1', offset: 0, limit: 50, compact: false,
  } })
  const detail = { task_id: 'task-1', metadata: { configuration: { a: 1 } }, result: { samples: [1, 2] } }
  vi.mocked(apiRequest).mockResolvedValue(detail)
  expect(await getTask('task-1')).toEqual(detail)
  expect(apiRequest).toHaveBeenCalledWith('/tasks/task-1', { signal: undefined })
})

it('routes anomaly training and conversion tasks to /models/anomaly detail pages', async () => {
  vi.mocked(apiRequestWithHeaders).mockResolvedValue({
    payload: [
      {
        task_id: 'task-anom-train',
        task_kind: 'anomaly-training',
        state: 'succeeded',
        project_id: 'project-1',
        created_at: '2026-12-18T00:00:00Z',
        progress: { percent: 100 },
        metadata: {},
        result: {},
      },
      {
        task_id: 'task-anom-conv',
        task_kind: 'anomaly-conversion',
        state: 'succeeded',
        project_id: 'project-1',
        created_at: '2026-12-18T00:01:00Z',
        progress: { percent: 100 },
        metadata: {},
        result: {},
      },
    ],
    headers: new Headers({ 'x-offset': '0', 'x-limit': '50', 'x-total-count': '2', 'x-has-more': 'false' }),
  })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/tasks', component: TaskListPage },
      { path: '/:pathMatch(.*)*', component: { template: '<div />' } },
    ],
  })
  await router.push('/tasks')
  await router.isReady()
  wrapper = mount(TaskListPage, {
    global: {
      plugins: [router, i18n],
      stubs: { ResourceCleanupPanel: true, ResourceDeleteButton: true },
    },
  })
  await flushPromises()
  const links = wrapper.findAll('tbody a').map((link) => link.attributes('href'))
  expect(links).toEqual([
    '/models/anomaly/training-tasks/task-anom-train',
    '/models/anomaly/conversion-tasks/task-anom-conv',
  ])
})
