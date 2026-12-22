import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useSessionStore } from '@/app/stores/session.store'
import { usePreferencesStore } from '@/app/stores/preferences.store'
import { useProjectStore } from '@/app/stores/project.store'
import { apiRequest } from '@/shared/api/http-client'
import { getRuntimeConfig } from '@/platform/runtime/runtime-config'

vi.mock('@/shared/api/http-client', () => ({ apiRequest: vi.fn() }))
const admin = { principal_id: 'admin', scopes: ['*'], project_ids: [], allowed_pages: null }
describe('默认登录与权限刷新', () => {
  beforeEach(() => {
    localStorage.clear(); sessionStorage.clear(); vi.resetAllMocks(); setActivePinia(createPinia())
  })
  it('本机默认管理员自动登录，显式退出后刷新仍需手动登录', async () => {
    vi.mocked(apiRequest).mockResolvedValue({ default_auto_login_allowed: true })
      .mockResolvedValueOnce({ default_auto_login_allowed: true })
      .mockResolvedValueOnce({ default_auto_login_allowed: true, current_user: admin })
    const session = useSessionStore()
    await session.initializeSession()
    expect(session.loginState).toBe('auto-authenticated')
    expect(session.credentialKind).toBe('user-token')
    expect(session.isAuthenticated).toBe(true)
    await session.logout()
    await session.initializeSession()
    expect(session.loginState).toBe('manual-login-required')
    expect(session.isAuthenticated).toBe(false)
    expect(session.defaultAutoLoginAvailable).toBe(false)
  })
  it.each([
    [false, 'http://127.0.0.1:5600/api/v1'],
    [true, 'https://remote.example/api/v1'],
  ] as const)('显式关闭或远程 API 不使用默认凭据 %s %s', async (enabled, api) => {
    const config = getRuntimeConfig()
    const previous = { enabled: config.auth.autoLoginEnabled, api: config.apiBaseUrl }
    try {
      config.auth.autoLoginEnabled = enabled
      config.apiBaseUrl = api
      vi.mocked(apiRequest).mockResolvedValue({ default_auto_login_allowed: true })
      const session = useSessionStore()
      await session.initializeSession()
      expect(session.loginState).toBe('manual-login-required')
      expect(apiRequest).toHaveBeenCalledTimes(1)
    } finally {
      config.auth.autoLoginEnabled = previous.enabled
      config.apiBaseUrl = previous.api
    }
  })
  it.each([false, undefined])('许可为 %s 时不能自动使用缓存的默认 Token', async (allowed) => {
    localStorage.setItem('amvision.web-ui.user-token', 'amvision-default-user-token')
    vi.mocked(apiRequest).mockResolvedValue({ default_auto_login_allowed: allowed })
    const session = useSessionStore()
    await session.initializeSession()
    expect(session.isAuthenticated).toBe(false)
    expect(session.defaultAutoLoginAvailable).toBe(false)
    expect(apiRequest).toHaveBeenCalledTimes(1)
  })
  it('其他用户存在时仍恢复合法手动 Session', async () => {
    sessionStorage.setItem('amvision.web-ui.session-token', 'manual-session')
    vi.mocked(apiRequest).mockImplementation(async (path) => path === '/system/me' ? admin : { default_auto_login_allowed: false })
    const session = useSessionStore()
    await session.initializeSession()
    expect(session.isAuthenticated).toBe(true)
    expect(session.accessToken).toBe('manual-session')
  })
  it('从一次已认证的 bootstrap 恢复身份和项目目录', async () => {
    sessionStorage.setItem('amvision.web-ui.session-token', 'manual-session')
    vi.mocked(apiRequest).mockResolvedValueOnce({
      auth_mode: 'local',
      current_user: { ...admin, auth_credential_kind: 'session' },
      visible_projects: [{ project_id: 'project-2', display_name: 'Project 2' }],
    })

    const session = useSessionStore()
    await session.initializeSession()

    expect(session.currentUser).toMatchObject({ principal_id: 'admin', auth_mode: 'local' })
    expect(session.loginState).toBe('authenticated')
    const project = useProjectStore()
    expect(project.initializeFromBootstrap()).toBe(true)
    expect(project.selectedProjectId).toBe('project-2')
    expect(vi.mocked(apiRequest).mock.calls.map(([path]) => path)).toEqual(['/system/bootstrap'])
  })
  it('权限刷新断网不清除已有身份，恢复后更新当前权限', async () => {
    const session = useSessionStore()
    session.$patch({ currentUser: admin as never, accessToken: 'session' })
    vi.mocked(apiRequest).mockRejectedValueOnce(new Error('offline'))
    await session.refreshPermissions()
    expect(session.isAuthenticated).toBe(true)
    vi.mocked(apiRequest).mockResolvedValueOnce({ ...admin, allowed_pages: [], scopes: ['workflows:read'] })
    await session.refreshPermissions()
    expect(session.currentUser?.allowed_pages).toEqual([])
  })
  it('两个账号的启动选择隔离，恢复默认不会重新迁移全局旧值', () => {
    const preferences = usePreferencesStore()
    preferences.setStartupPrincipal(admin as never)
    preferences.setStartupPage({ mode: 'projects' })
    preferences.setStartupPrincipal({ ...admin, principal_id: 'reader' } as never)
    expect(preferences.startupPage.mode).toBe('default')
    preferences.setStartupPrincipal(admin as never)
    expect(preferences.startupPage.mode).toBe('projects')
    preferences.resetStartupPage()
    preferences.setStartupPrincipal(null)
    preferences.setStartupPrincipal(admin as never)
    expect(preferences.startupPage.mode).toBe('default')
  })
  it('合并同时刷新，账号切换后忽略旧身份响应', async () => {
    const session = useSessionStore()
    session.$patch({ currentUser: admin as never, accessToken: 'old-session' })
    let resolveRequest!: (value: unknown) => void
    vi.mocked(apiRequest).mockReturnValue(new Promise(resolve => { resolveRequest = resolve }))
    const first = session.refreshPermissions()
    const second = session.refreshPermissions()
    expect(apiRequest).toHaveBeenCalledTimes(1)
    session.$patch({ currentUser: { ...admin, principal_id: 'reader', scopes: [] } as never, accessToken: 'reader-session' })
    resolveRequest(admin)
    await Promise.all([first, second])
    expect(session.currentUser?.principal_id).toBe('reader')
    expect(session.currentUser?.scopes).toEqual([])
  })

  it('同一账号仅收回操作权限时也清理项目摘要并重读可见项目', async () => {
    const session = useSessionStore()
    session.$patch({ currentUser: admin as never, accessToken: 'session' })
    const projects = useProjectStore()
    projects.selectedSummary = { project_id: 'project-1' } as never
    projects.projects = [{ project_id: 'project-1' }] as never
    const bootstrap = vi.spyOn(session, 'loadBootstrap').mockResolvedValue({} as never)
    vi.mocked(apiRequest).mockResolvedValueOnce({ ...admin, scopes: ['workflows:read'] })
    await session.refreshPermissions()
    expect(projects.selectedSummary).toBeNull()
    expect(projects.projects).toEqual([])
    expect(bootstrap).toHaveBeenCalledWith({ includeDevices: false })
  })
})
