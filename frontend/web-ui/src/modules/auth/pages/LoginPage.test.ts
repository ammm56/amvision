import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import LoginPage from './LoginPage.vue'
import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { listProjects } from '@/modules/projects/services/project.service'
import { i18n } from '@/platform/i18n'
import { apiRequest } from '@/shared/api/http-client'

vi.mock('@/shared/api/http-client', () => ({ apiRequest: vi.fn() }))
vi.mock('@/modules/projects/services/project.service', () => ({ listProjects: vi.fn() }))

const user = { user_id: 'test-user', username: 'tester', scopes: ['*'], project_ids: [], allowed_pages: null }
const currentUser = { principal_id: user.user_id, scopes: user.scopes, project_ids: user.project_ids, allowed_pages: null }
const projects = [{ project_id: 'project-2', display_name: 'Project 2' }]
let wrapper: ReturnType<typeof mount> | undefined

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  vi.resetAllMocks()
  setActivePinia(createPinia())
})
afterEach(() => wrapper?.unmount())

async function submit() {
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/login', component: LoginPage },
    { path: '/models', component: { template: '<div />' } },
  ] })
  await router.push('/login?redirect=/models')
  await router.isReady()
  wrapper = mount(LoginPage, { global: { plugins: [router, i18n] } })
  await wrapper.get('input[autocomplete="username"]').setValue('tester')
  await wrapper.get('input[type="password"]').setValue('test-password')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  return router
}

describe('登录后的轻量项目初始化', () => {
  it.each([{ visibleProjects: projects }, { visibleProjects: [] }])('复用已认证目录并保留目标跳转，不请求设备或重复目录：%j', async ({ visibleProjects }) => {
    vi.mocked(apiRequest)
      .mockResolvedValueOnce({ access_token: 'test-session', refresh_token: 'test-refresh', user })
      .mockResolvedValueOnce({ current_user: currentUser, visible_projects: visibleProjects, devices: {} })
    const router = await submit()
    expect(router.currentRoute.value.path).toBe('/models')
    expect(useProjectStore().directoryLoaded).toBe(true)
    expect(useProjectStore().selectedProjectId).toBe(visibleProjects.length ? 'project-2' : '')
    expect(listProjects).not.toHaveBeenCalled()
    expect(vi.mocked(apiRequest).mock.calls.map(([path]) => path)).toEqual(['/auth/login', '/system/bootstrap'])
    expect(apiRequest).toHaveBeenLastCalledWith('/system/bootstrap', expect.objectContaining({ query: { include_devices: false } }))

    // 需要设备的界面仍能获取完整摘要；登录阶段只推迟这次工作。
    vi.mocked(apiRequest).mockResolvedValueOnce({ current_user: currentUser, visible_projects: visibleProjects, devices: { cuda: true } })
    await useSessionStore().ensureDeviceBootstrap()
    expect(apiRequest).toHaveBeenLastCalledWith('/system/bootstrap', expect.objectContaining({ query: { include_devices: true } }))
  })

  it('bootstrap 主体不匹配时等待重新读取目录，不复用其他账号的项目', async () => {
    vi.mocked(apiRequest)
      .mockResolvedValueOnce({ access_token: 'test-session', refresh_token: 'test-refresh', user })
      .mockResolvedValueOnce({ current_user: { ...currentUser, principal_id: 'other-user' }, visible_projects: [{ project_id: 'private-project' }] })
    let finish!: (value: Awaited<ReturnType<typeof listProjects>>) => void
    vi.mocked(listProjects).mockReturnValue(new Promise(resolve => { finish = resolve }))
    const router = await submit()
    expect(router.currentRoute.value.path).toBe('/login')
    expect(useProjectStore().projects).toEqual([])
    expect(listProjects).toHaveBeenCalledOnce()
    finish({ items: projects, pagination: { offset: 0, limit: 100, totalCount: 1, hasMore: false, nextOffset: null } })
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/models')
    expect(useProjectStore().selectedProjectId).toBe('project-2')
  })

  it('登录失败时留在登录页，不初始化项目目录', async () => {
    vi.mocked(apiRequest).mockRejectedValueOnce(new Error('登录失败'))
    const router = await submit()
    expect(router.currentRoute.value.path).toBe('/login')
    expect(listProjects).not.toHaveBeenCalled()
    expect(wrapper!.text()).toContain('登录失败')
  })
})
