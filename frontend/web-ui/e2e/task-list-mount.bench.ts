/** 隔离 jsdom 挂载剖析；用于定位组件开销，不能代替真实浏览器导航计时。 */
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { bench, beforeAll, afterAll, describe, vi } from 'vitest'
import { Session } from 'node:inspector/promises'
import { writeFile } from 'node:fs/promises'
import { resolve, relative, isAbsolute } from 'node:path'
import { createMemoryHistory, createRouter } from 'vue-router'
import { i18n } from '@/platform/i18n'
import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { useTaskStore } from '@/modules/tasks/stores/task.store'
import type { TaskRecord } from '@/shared/contracts'
import TaskListPage from '@/modules/tasks/pages/TaskListPage.vue'

const pinia = createPinia()
const router = createRouter({ history: createMemoryHistory(), routes: [
  { path: '/tasks', component: TaskListPage },
  { path: '/tasks/:id', component: { template: '<div />' } },
] })
let profiler: Session | undefined
let profilePath: string | undefined
beforeAll(async () => {
  setActivePinia(pinia)
  useProjectStore().selectedProjectId = 'project-1'
  useSessionStore().currentUser = { principal_id: 'benchmark', scopes: ['*'], project_ids: ['*'] } as never
  const tasks = useTaskStore()
  tasks.$patch({ tasks: Array.from({ length: 50 }, (_, index) => ({
    task_id: `benchmark-task-${index}`, project_id: 'project-1', task_kind: 'dataset-workspace',
    state: 'succeeded', created_at: '2026-12-01T00:00:00Z', progress: { percent: 100 },
  } as TaskRecord)), listLoaded: true, listProjectId: 'project-1' })
  vi.spyOn(tasks, 'loadTasks').mockResolvedValue(undefined)
  await router.push('/tasks')
  await router.isReady()
  if (process.env.AMVISION_MOUNT_CPU_PROFILE) {
    profilePath = resolve(process.env.AMVISION_MOUNT_CPU_PROFILE)
    const relativePath = relative(resolve('.tmp/performance'), profilePath)
    if (!relativePath || relativePath.startsWith('..') || isAbsolute(relativePath)) throw new Error('Profile must be under .tmp/performance')
    profiler = new Session()
    profiler.connect()
    await profiler.post('Profiler.enable')
    await profiler.post('Profiler.start')
  }
})
afterAll(async () => {
  if (!profiler || !profilePath) return
  const { profile } = await profiler.post('Profiler.stop')
  profiler.disconnect()
  await writeFile(profilePath, JSON.stringify(profile))
})

describe('50 cached task rows: mount and unmount, no API or layout', () => {
  for (const [label, stubs] of [
    ['all row components', {}],
    ['without deletion buttons', { ResourceDeleteButton: true }],
    ['without status and progress', { TaskStatusBadge: true, TaskProgress: true }],
    ['without all three', { ResourceDeleteButton: true, TaskStatusBadge: true, TaskProgress: true }],
  ] as const) {
    bench(label, () => {
      const wrapper = mount(TaskListPage, { global: {
        plugins: [pinia, router, i18n], stubs: { ResourceCleanupPanel: true, ...stubs },
      } })
      wrapper.unmount()
    }, { time: 500, iterations: 10, warmupIterations: 3, warmupTime: 100 })
  }
})
