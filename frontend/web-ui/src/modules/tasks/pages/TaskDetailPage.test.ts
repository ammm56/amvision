import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { defineComponent, h } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { i18n } from '@/platform/i18n'
import { useSessionStore } from '@/app/stores/session.store'
import type { TaskEvent, TaskRecord } from '@/shared/contracts'
import { cancelTask, getTask, getAllTaskEvents } from '../services/task.service'
import { useTaskStore } from '../stores/task.store'
import TaskDetailPage from './TaskDetailPage.vue'

const stream = vi.hoisted(() => ({ start: vi.fn(), stop: vi.fn() }))
vi.mock('../composables/useTaskEvents', () => ({
  useTaskEvents: () => ({ ...stream, streamState: { value: null } }),
}))
vi.mock('../services/task.service', () => ({
  getTask: vi.fn(), getAllTaskEvents: vi.fn(), listTasks: vi.fn(), cancelTask: vi.fn(),
}))

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (error: Error) => void
  const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail })
  return { promise, resolve, reject }
}

enableAutoUnmount(afterEach)
afterEach(() => vi.useRealTimers())
beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(getTask).mockImplementation(async id => ({ task_id: id, state: 'running' }))
  vi.mocked(getAllTaskEvents).mockImplementation(async id => [{ task_id: id, event_id: id, message: `event ${id}` }])
})

async function openPage() {
  const pinia = createPinia()
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/tasks/:taskId', component: TaskDetailPage },
    { path: '/tasks', component: { template: '<p>task list</p>' } },
  ] })
  await router.push('/tasks/a')
  await router.isReady()
  const wrapper = mount(defineComponent({ render: () => h(RouterView) }), {
    global: { plugins: [pinia, i18n, router] },
  })
  return { wrapper, router, store: useTaskStore(pinia), session: useSessionStore(pinia) }
}

it('shows resolved events without advancing the clock or holding a loading animation', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
  const { wrapper } = await openPage()
  await flushPromises()
  expect(wrapper.get('.task-event-timeline').text()).toContain('event a')
  expect(wrapper.find('.task-detail-loading').exists()).toBe(false)
  expect(wrapper.find('.page-loading').exists()).toBe(false)
  expect(stream.start).toHaveBeenCalledTimes(1)
})

it('requests task and history concurrently and shows the task while history is pending', async () => {
  const task = deferred<TaskRecord>()
  const events = deferred<TaskEvent[]>()
  vi.mocked(getTask).mockReturnValueOnce(task.promise)
  vi.mocked(getAllTaskEvents).mockReturnValueOnce(events.promise)
  const { wrapper, store } = await openPage()
  expect(getTask).toHaveBeenCalledTimes(1)
  expect(getAllTaskEvents).toHaveBeenCalledTimes(1)
  task.resolve({ task_id: 'a', state: 'running', project_id: 'parallel-project' })
  await flushPromises()
  expect(wrapper.text()).toContain('parallel-project')
  expect(store.detailLoading).toBe(true)
  expect(stream.start).not.toHaveBeenCalled()
  events.resolve([{ message: 'parallel history', sequence: 1 }])
  await flushPromises()
  expect(store.detailLoading).toBe(false)
  expect(wrapper.get('.task-event-timeline').text()).toContain('parallel history')
})

it.each(['resolve', 'reject'] as const)('ignores a late %s after switching A → B → A', async completion => {
  const old = deferred<TaskRecord>()
  vi.mocked(getTask).mockReturnValueOnce(old.promise)
  const { wrapper, router, store } = await openPage()
  const oldSignal = vi.mocked(getTask).mock.calls[0]![1]!
  await router.push('/tasks/b')
  await flushPromises()
  await router.push('/tasks/a')
  await flushPromises()
  expect(oldSignal.aborted).toBe(true)
  const starts = stream.start.mock.calls.length
  if (completion === 'resolve') old.resolve({ task_id: 'a', error_message: 'stale response' })
  else old.reject(new Error('stale response'))
  await flushPromises()
  expect(wrapper.text()).not.toContain('stale response')
  expect(store.selectedTask?.state).toBe('running')
  expect(store.selectedTaskEvents[0]?.message).toBe('event a')
  expect(stream.start).toHaveBeenCalledTimes(starts)
})

it('aborts pending history on leave and does not restart its stream or restore store state', async () => {
  const events = deferred<TaskEvent[]>()
  vi.mocked(getAllTaskEvents).mockReturnValueOnce(events.promise)
  const { router, store } = await openPage()
  await flushPromises()
  const signal = vi.mocked(getAllTaskEvents).mock.calls[0]![1]!
  await router.push('/tasks')
  await flushPromises()
  expect(signal.aborted).toBe(true)
  events.resolve([{ message: 'late event' }])
  await flushPromises()
  expect(store.selectedTask).toBeNull()
  expect(store.selectedTaskEvents).toEqual([])
  expect(store.detailLoading).toBe(false)
  expect(stream.start).not.toHaveBeenCalled()
})

it('aborts sibling reads on failure and permits an immediate retry', async () => {
  const task = deferred<TaskRecord>()
  vi.mocked(getTask).mockReturnValueOnce(task.promise)
  vi.mocked(getAllTaskEvents).mockRejectedValueOnce(new Error('history failed'))
  const { wrapper, store } = await openPage()
  await flushPromises()
  expect(wrapper.text()).toContain('history failed')
  expect(vi.mocked(getTask).mock.calls[0]![1]!.aborted).toBe(true)
  expect(store.detailLoading).toBe(false)
  await wrapper.get('.ui-button--secondary').trigger('click')
  await flushPromises()
  task.resolve({ task_id: 'a', error_message: 'late task' })
  await flushPromises()
  expect(wrapper.text()).not.toContain('history failed')
  expect(wrapper.text()).not.toContain('late task')
  expect(wrapper.get('.task-event-timeline').text()).toContain('event a')
})

it('does not apply responses from an earlier access revision', async () => {
  const task = deferred<TaskRecord>()
  const events = deferred<TaskEvent[]>()
  vi.mocked(getTask).mockReturnValueOnce(task.promise)
  vi.mocked(getAllTaskEvents).mockReturnValueOnce(events.promise)
  const { store, session } = await openPage()
  session.accessRevision++
  task.resolve({ task_id: 'a' })
  events.resolve([{ message: 'previous permissions' }])
  await flushPromises()
  expect(store.selectedTask).toBeNull()
  expect(store.selectedTaskEvents).toEqual([])
  expect(stream.start).not.toHaveBeenCalled()
})

it('does not replace a freshly loaded task with an older cancellation response', async () => {
  const pending = deferred<TaskRecord>()
  vi.mocked(cancelTask).mockReturnValueOnce(pending.promise)
  const { wrapper, router, store } = await openPage()
  await flushPromises()
  await wrapper.get('.ui-button--danger').trigger('click')
  expect(cancelTask).toHaveBeenCalledWith('a')
  await router.push('/tasks/b')
  await flushPromises()
  await router.push('/tasks/a')
  await flushPromises()
  pending.resolve({ task_id: 'a', state: 'cancelled' })
  await flushPromises()
  expect(store.selectedTask?.state).toBe('running')
})
