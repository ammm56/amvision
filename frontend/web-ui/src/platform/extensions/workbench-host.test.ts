import { flushPromises } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createApp } from 'vue'
import { createMemoryHistory, createRouter, type RouteComponent } from 'vue-router'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { listTaskDeployments } from '@/modules/deployments/services/deployment.service'
import { getTask } from '@/modules/tasks/services/task.service'
import { i18n } from '@/platform/i18n'
import { listMeasurementResources, readMeasurementResource, readMeasurementResourceImage } from '@/workflows/workflow-editor/services/measurement-resource.service'
import { getWorkflowApplication } from '@/workflows/workflow-editor/services/workflow-application.service'
import { confirmBusinessPage, navigateToObject } from './page-navigation'
import { createWorkbenchHost } from './workbench-host'
import { declaredPage } from './declared-page'
import type { Context, ExtensionBinding } from './types'

vi.mock('@/modules/tasks/services/task.service', () => ({ getTask: vi.fn() }))
vi.mock('@/modules/deployments/services/deployment.service', () => ({ listTaskDeployments: vi.fn() }))
vi.mock('@/workflows/workflow-editor/services/workflow-application.service', () => ({ getWorkflowApplication: vi.fn() }))
vi.mock('@/workflows/workflow-editor/services/measurement-resource.service', () => ({
  listMeasurementResources: vi.fn(), readMeasurementResource: vi.fn(), readMeasurementResourceImage: vi.fn(),
  isCurrentMeasurementResource: (item: { content: unknown }) => !!item.content,
}))

const controllers: AbortController[] = []
async function setup(extra: string[] = []) {
  const pinia = createPinia()
  const app = createApp({})
  app.use(pinia).use(i18n)
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/:pathMatch(.*)*', component: {} }],
  })
  await router.push('/source')
  const projects = useProjectStore(pinia)
  projects.$patch({ projects: [{ project_id: 'p' }], selectedProjectId: 'p' })
  const session = useSessionStore(pinia)
  session.$patch({
    accessToken: 'active',
    currentUser: { principal_id: 'operator', principal_type: 'user', scopes: ['*'], project_ids: ['p'] },
  })
  const controller = new AbortController()
  controllers.push(controller)
  const host = document.createElement('div')
  document.body.append(host)
  const root = document.createElement('div')
  host.attachShadow({ mode: 'open' }).append(root)
  const slot = document.createElement('div')
  root.append(slot)
  const guard = vi.fn().mockResolvedValue(true)
  const api = createWorkbenchHost({
    router, appContext: app._context, pinia, projectId: 'p', signal: controller.signal, root, guard,
    capabilities: ['models.deployments.open', 'tasks.detail.open', 'workflows.editor.open', 'tasks.progress',
      'resources.select', 'deployments.select', 'roi.edit', ...extra],
  })
  return { ...api, router, host, slot, root, controller, session, projects, guard }
}

beforeEach(() => {
  vi.mocked(getTask).mockImplementation(async task_id => ({ task_id, project_id: 'p', state: 'completed', progress_percent: 28 }) as never)
  vi.mocked(listTaskDeployments).mockResolvedValue([{ project_id: 'p', deployment_instance_id: 'd', status: 'ready' } as never])
})
afterEach(() => {
  controllers.splice(0).forEach(controller => controller.abort())
  document.body.replaceChildren()
  vi.restoreAllMocks()
  vi.clearAllMocks()
})

it('limits navigation to declared page targets, allowed identifiers and the selected project', async () => {
  const { openPage, router, session } = await setup()
  expect(await openPage('https://other/', {})).toEqual({ status: 'unsupported' })
  expect(await openPage('tasks.detail.open', { taskId: '../other' })).toEqual({ status: 'invalid' })
  expect(await openPage('tasks.detail.open', { taskId: 'a', redirect: '/settings' })).toEqual({ status: 'invalid' })
  expect(await openPage('tasks.detail.open', { projectId: 'other', taskId: 'a' })).toEqual({ status: 'forbidden' })
  session.currentUser!.allowed_pages = ['custom-nodes']
  expect(await openPage('tasks.detail.open', { taskId: 'a' })).toEqual({ status: 'forbidden' })
  expect(getTask).not.toHaveBeenCalled()
  expect(router.currentRoute.value.fullPath).toBe('/source')
})

it('requires actual target selection, respects a cancelled navigation and rejects stale lookups', async () => {
  const { openPage, router, guard } = await setup()
  expect(await openPage('models.deployments.open', { deploymentId: 'missing' })).toEqual({ status: 'missing' })
  const stop = router.beforeEach(() => false)
  expect(await openPage('tasks.detail.open', { taskId: 'a' })).toEqual({ status: 'cancelled' })
  stop()
  guard.mockResolvedValueOnce(false)
  expect(await openPage('tasks.detail.open', { taskId: 'a' })).toEqual({ status: 'forbidden' })
  router.afterEach(to => confirmBusinessPage(router, 'p', to.path === '/deployments' ? 'd' : 'wrong'))
  expect(await openPage('models.deployments.open', { deploymentId: 'd' })).toEqual({ status: 'opened' })
  expect(router.currentRoute.value.fullPath).toBe('/deployments?deployment=d')
  vi.mocked(getWorkflowApplication).mockResolvedValue({ application_id: 'a', project_id: 'p' } as never)
  expect(await openPage('workflows.editor.open', { applicationId: 'a' })).toEqual({ status: 'missing' })
  expect(router.currentRoute.value.fullPath).toBe('/workflows/graph/apps/a')
})

it('does not acknowledge an unconfirmed route and clears its pending request on timeout', async () => {
  const { router } = await setup()
  vi.useFakeTimers()
  try {
    const result = navigateToObject(router, '/tasks/missing', 'p', 'missing', () => true)
    expect(await navigateToObject(router, '/tasks/b', 'p', 'b', () => true)).toBe('conflict')
    await vi.advanceTimersByTimeAsync(16_000)
    expect(await result).toBe('conflict')
    router.afterEach(() => confirmBusinessPage(router, 'p', 'b'))
    expect(await navigateToObject(router, '/tasks/b', 'p', 'b', () => true)).toBe('opened')
  } finally {
    vi.useRealTimers()
  }
})

it('times out a stuck lazy route, discards late completion and removes guards before retry', async () => {
  const { router } = await setup()
  let finish!: (component: RouteComponent) => void
  const lazy = vi.fn(() => new Promise<RouteComponent>(resolve => { finish = resolve }))
  router.addRoute({ path: '/tasks/slow', component: lazy })
  const current = vi.fn(() => true)
  vi.useFakeTimers()
  try {
    const opening = navigateToObject(router, '/tasks/slow', 'p', 'slow', current)
    await vi.advanceTimersByTimeAsync(15_001)
    expect(lazy).toHaveBeenCalledOnce()
    expect(await opening).toBe('conflict')
    finish({})
    await flushPromises()
    expect(router.currentRoute.value.fullPath).toBe('/source')
    current.mockReturnValue(false)
    router.afterEach(() => confirmBusinessPage(router, 'p', 'slow'))
    expect(await navigateToObject(router, '/tasks/slow', 'p', 'slow', () => true)).toBe('opened')
    expect(current).not.toHaveBeenCalled()
    expect(vi.getTimerCount()).toBe(0)
  } finally {
    vi.useRealTimers()
  }
})

it('preserves a newer user navigation even if both lazy routes are delayed', async () => {
  const { router } = await setup()
  let old!: (component: RouteComponent) => void
  let user!: (component: RouteComponent) => void
  router.addRoute({ path: '/tasks/slow', component: () => new Promise<RouteComponent>(resolve => { old = resolve }) })
  router.addRoute({ path: '/other', component: () => new Promise<RouteComponent>(resolve => { user = resolve }) })
  vi.useFakeTimers()
  try {
    const opening = navigateToObject(router, '/tasks/slow', 'p', 'slow', () => true)
    await vi.advanceTimersByTimeAsync(100)
    const next = router.push('/other')
    await vi.advanceTimersByTimeAsync(15_001)
    expect(await opening).toBe('conflict')
    user({})
    await next
    old({})
    await flushPromises()
    expect(router.currentRoute.value.fullPath).toBe('/other')
    expect(vi.getTimerCount()).toBe(0)
  } finally {
    vi.useRealTimers()
  }
})

it('reports a rejected leave prompt as cancelled and shares one deadline between loading and confirmation', async () => {
  const { router } = await setup()
  let respond!: (answer: boolean) => void
  router.beforeEach(() => new Promise<boolean>(resolve => { respond = resolve }))
  vi.useFakeTimers()
  try {
    const cancelled = navigateToObject(router, '/tasks/a', 'p', 'a', () => true)
    await vi.advanceTimersByTimeAsync(12_000)
    respond(false)
    expect(await cancelled).toBe('cancelled')
    expect(router.currentRoute.value.fullPath).toBe('/source')
    expect(vi.getTimerCount()).toBe(0)
    const opening = navigateToObject(router, '/tasks/b', 'p', 'b', () => true)
    await vi.advanceTimersByTimeAsync(12_000)
    respond(true)
    await vi.advanceTimersByTimeAsync(3001)
    expect(await opening).toBe('conflict')
    expect(router.currentRoute.value.fullPath).toBe('/tasks/b')
    expect(vi.getTimerCount()).toBe(0)
  } finally {
    vi.useRealTimers()
  }
})

it('mounts real task progress, replaces stale results and disposes the slot immediately on revocation', async () => {
  const { host, slot, root, mountPanel, controller } = await setup()
  await expect(mountPanel('images.view', slot, {})).rejects.toThrow()
  await expect(mountPanel('tasks.progress', root, { taskId: 'a' })).rejects.toThrow()
  await expect(mountPanel('tasks.progress', document.body, { taskId: 'a' })).rejects.toThrow()
  let respond!: (value: never) => void
  vi.mocked(getTask).mockImplementationOnce(() => new Promise(resolve => { respond = resolve }))
  const handle = await mountPanel('tasks.progress', slot, { taskId: 'old' })
  const originalSignal = vi.mocked(getTask).mock.calls[0][1]
  expect(slot.querySelector('slot')?.assignedElements()).toHaveLength(1)
  await handle.update({ taskId: 'actual' })
  expect(originalSignal?.aborted).toBe(true)
  respond({ task_id: 'old', project_id: 'p', progress_percent: 88 } as never)
  await flushPromises()
  expect(host.querySelector('[role="progressbar"]')?.getAttribute('aria-valuenow')).toBe('28')
  expect(host.textContent).toContain('actual')
  controller.abort()
  expect(host.childElementCount).toBe(0)
  expect(slot.childElementCount).toBe(0)
  expect(await handle.result).toEqual({ status: 'cancelled' })
  await expect(handle.update({ taskId: 'a' })).rejects.toThrow()
  handle.dispose()
})

const templateRef = { project_id: 'p', resource_id: 'tpl:example', version: 1, kind: 'localization-template' as const, sha256: 'a'.repeat(64) }
const template = { name: 'sample', created_at: '', reference: templateRef,
  content: { kind: templateRef.kind, template: null, calibration: null } }

it('binds resource reads to declared access, project and immutable version', async () => {
  await expect((await setup()).listMeasurementResources()).rejects.toThrow()
  expect(listMeasurementResources).not.toHaveBeenCalled()
  const api = await setup(['resources.read'])
  const other = { ...templateRef, project_id: 'other' }
  vi.mocked(listMeasurementResources).mockResolvedValue([template, { ...template, reference: other }, { content: null } as never])
  expect(await api.listMeasurementResources()).toEqual([template])
  await expect(api.readMeasurementResource(other)).rejects.toThrow()
  await expect(api.readMeasurementResource({ ...templateRef, resource_id: '..' })).rejects.toThrow()
  await expect(api.readMeasurementResource({ ...templateRef, version: 2147483648 })).rejects.toThrow()
  await expect(api.readMeasurementResourceImage({ ...templateRef, kind: 'point-cloud' })).rejects.toThrow()
  expect(readMeasurementResource).not.toHaveBeenCalled()
  vi.mocked(readMeasurementResource).mockResolvedValue(template)
  await expect(api.readMeasurementResourceImage({ ...templateRef, sha256: 'b'.repeat(64) })).rejects.toThrow()
  expect(readMeasurementResourceImage).not.toHaveBeenCalled()
  const image = new Blob(['image'])
  vi.mocked(readMeasurementResourceImage).mockResolvedValue(image)
  expect(await api.readMeasurementResourceImage(templateRef)).toBe(image)
  api.guard.mockResolvedValue(false)
  await expect(api.readMeasurementResource(templateRef)).rejects.toThrow()
})

it('rejects late project responses and stops requests when the view or caller cancels', async () => {
  const api = await setup(['resources.read'])
  const abort = new AbortController()
  abort.abort()
  await expect(api.readMeasurementResource(templateRef, abort.signal)).rejects.toThrow()
  expect(readMeasurementResource).not.toHaveBeenCalled()
  vi.mocked(readMeasurementResource).mockImplementationOnce(async () => {
    api.projects.$patch({ selectedProjectId: 'other' })
    return template
  })
  await expect(api.readMeasurementResource(templateRef)).rejects.toThrow()
  const next = await setup(['resources.read'])
  vi.mocked(readMeasurementResource).mockImplementationOnce(async (_, signal) => {
    next.controller.abort()
    expect(signal?.aborted).toBe(true)
    return template
  })
  await expect(next.readMeasurementResource(templateRef)).rejects.toThrow()
})

it('returns only a selected project resource reference and rejects unrelated records', async () => {
  const { host, slot, mountPanel } = await setup()
  const reference = { project_id: 'p', version: 2, kind: 'point-cloud', resource_id: 'cloud', sha256: 'abc' }
  vi.mocked(listMeasurementResources).mockResolvedValue([
    { name: 'private', reference: { ...reference, project_id: 'other' }, content: {} },
    { name: 'old', reference: { ...reference, version: 1 }, content: {} },
    { name: 'sample', reference, content: {} },
  ] as never)
  const handle = await mountPanel('resources.select', slot, { kind: 'point-cloud', version: 2 })
  await flushPromises()
  const select = host.querySelector('select')!
  expect(select.options).toHaveLength(2)
  select.value = '0'
  select.dispatchEvent(new Event('change'))
  await flushPromises()
  host.querySelector('button')!.click()
  expect(await handle.result).toEqual({ status: 'selected', projectId: 'p', reference })
  expect(slot.childElementCount).toBe(0)
})

it('embeds the existing picker without activating a modal and returns only a selected reference', async () => {
  const { host, slot, mountPanel } = await setup()
  vi.mocked(listTaskDeployments).mockResolvedValue([{
    project_id: 'p', task_type: 'detection', deployment_instance_id: 'd', status: 'ready',
    runtime_configuration: { execution: { instance_count: 1 } },
  } as never])
  const handle = await mountPanel('deployments.select', slot, { taskType: 'detection' })
  await vi.dynamicImportSettled()
  await flushPromises()
  expect(host.querySelector('.workflow-deployment-picker__card')).toBeTruthy()
  expect(host.querySelector('h2')?.textContent).toBe('选择部署实例')
  expect(host.textContent).toContain('确认后将实例 ID 返回给扩展')
  expect(host.textContent).not.toContain('自动填写')
  expect(host.querySelector('[role="dialog"]')).toBeNull()
  expect(document.body.style.overflow).not.toBe('hidden')
  host.querySelector<HTMLButtonElement>('.workflow-deployment-picker__card')!.click()
  await flushPromises()
  expect(host.textContent).toContain('选择器不会修改工作流参数')
  host.querySelector<HTMLButtonElement>('.workflow-deployment-picker__apply button')!.click()
  expect(await handle.result).toEqual({ status: 'selected', projectId: 'p', deploymentId: 'd', taskType: 'detection' })
})

it('cancels a removed panel slot and rejects an authorization change while a guard is pending', async () => {
  const { host, slot, mountPanel, guard, session } = await setup()
  const handle = await mountPanel('tasks.progress', slot, { taskId: 'a' })
  slot.replaceChildren()
  await flushPromises()
  expect(await handle.result).toEqual({ status: 'cancelled' })
  expect(host.childElementCount).toBe(0)
  guard.mockImplementationOnce(async () => {
    session.currentUser!.allowed_pages = ['custom-nodes']
    return true
  })
  await expect(mountPanel('tasks.progress', slot, { taskId: 'a' })).rejects.toThrow()
  expect(getTask).toHaveBeenCalledOnce()
})

it('offers retry, selection details and reopen after a declarative resource panel settles', async () => {
  const { host, slot: root, guard, controller, mountPanel, openPage } = await setup()
  const ctx: Context = {
    packId: 'example', projectId: 'p', kind: 'page', exportId: '', signal: controller.signal, snapshot: {}, capabilities: ['resources.select'],
    host: { listMeasurementResources: vi.fn(), readMeasurementResource: vi.fn(), readMeasurementResourceImage: vi.fn(), mountPanel, openPage, action: vi.fn(), commit: vi.fn(), setDirty: vi.fn(), readDraft: vi.fn(), writeDraft: vi.fn() },
  }
  const binding: ExtensionBinding = {
    key: 'example', packId: 'example', kind: 'page', exportId: '', uiDigest: '', backendDigest: '',
    page: { id: 'clouds', title: '点云', scopes: [], panel: 'resources.select', options: { kind: 'point-cloud' } },
  }
  vi.mocked(listMeasurementResources).mockResolvedValue([{
    name: 'sample', reference: { project_id: 'p', version: 3, kind: 'point-cloud', resource_id: 'cloud' }, content: {},
  } as never])
  guard.mockResolvedValueOnce(false)
  const view = await declaredPage(root, ctx, binding)
  const button = root.querySelector('button')!
  expect(button.textContent).toBe('重试')
  button.click()
  button.click()
  await vi.waitFor(() => expect(host.querySelector('select')).toBeTruthy())
  expect(listMeasurementResources).toHaveBeenCalledOnce()
  const select = host.querySelector('select')!
  select.value = '0'
  select.dispatchEvent(new Event('change'))
  await flushPromises()
  host.querySelector('button')!.click()
  await flushPromises()
  expect(root.textContent).toContain('cloud · v3')
  expect(button.hidden).toBe(false)
  button.click()
  await vi.waitFor(() => expect(host.querySelector('select')).toBeTruthy())
  host.querySelectorAll('button')[1].click()
  await flushPromises()
  expect(root.textContent).toContain('面板已关闭')
  expect(button.hidden).toBe(false)
  controller.abort()
  expect(root.childElementCount).toBe(0)
  await view.dispose()
})

it('only opens a declarative business target after a click and reports a missing object', async () => {
  const { slot: root, controller, mountPanel, openPage } = await setup()
  const ctx: Context = {
    packId: 'example', projectId: 'p', kind: 'page', exportId: '', signal: controller.signal, snapshot: {}, capabilities: ['models.deployments.open'],
    host: { listMeasurementResources: vi.fn(), readMeasurementResource: vi.fn(), readMeasurementResourceImage: vi.fn(), mountPanel, openPage, action: vi.fn(), commit: vi.fn(), setDirty: vi.fn(), readDraft: vi.fn(), writeDraft: vi.fn() },
  }
  const view = await declaredPage(root, ctx, {
    key: 'example', packId: 'example', kind: 'page', exportId: '', uiDigest: '', backendDigest: '',
    page: { id: 'target', title: '查看部署', scopes: [], open: 'models.deployments.open', options: { deploymentId: 'unknown' } },
  })
  expect(listTaskDeployments).not.toHaveBeenCalled()
  root.querySelector('button')!.click()
  await flushPromises()
  expect(root.textContent).toContain('未找到目标')
  await view.dispose()
  expect(root.childElementCount).toBe(0)
})

it('releases host-owned image handles on project change and never loads arbitrary URLs', async () => {
  const { host, projects, slot, mountPanel } = await setup()
  await expect(mountPanel('roi.edit', slot, { url: 'https://example.test/image' })).rejects.toThrow()
  const create = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:host')
  const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  vi.mocked(listMeasurementResources).mockResolvedValue([{
    name: 'source', reference: { project_id: 'p', version: 2, kind: 'localization-template', resource_id: 'sample' },
    content: { template: { image_width: 10, image_height: 10 } },
  } as never])
  vi.mocked(readMeasurementResourceImage).mockResolvedValue(new Blob())
  const handle = await mountPanel('roi.edit', slot, { resourceId: 'sample', version: 2 })
  await flushPromises()
  expect(create).toHaveBeenCalledOnce()
  host.querySelector('button')!.click()
  await vi.dynamicImportSettled()
  await flushPromises()
  expect(document.body.querySelector('.image-viewer[role="dialog"]')).toBeTruthy()
  expect(document.body.style.overflow).toBe('hidden')
  projects.selectProject('other')
  expect(await handle.result).toEqual({ status: 'cancelled' })
  expect(revoke).toHaveBeenCalledWith('blob:host')
  expect(document.body.querySelector('.image-viewer')).toBeNull()
  expect(document.body.style.overflow).not.toBe('hidden')
})
