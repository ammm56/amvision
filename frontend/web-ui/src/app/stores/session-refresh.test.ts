import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useSessionStore } from './session.store'
import { apiRequest, apiV2Request, configureHttpClient } from '@/shared/api/http-client'
import { getRuntimeConfig } from '@/platform/runtime/runtime-config'
import { getWorkflowNodeCatalog } from '@/workflows/workflow-editor/services/node-catalog.service'

const fetchMock = vi.fn<typeof fetch>()
const originalUrl = getRuntimeConfig().apiBaseUrl
const unauthorized = () => new Response(null, { status: 401 })
const renewed = () => Response.json({
  access_token: 'renewed', refresh_token: 'next', expires_at: null, refresh_expires_at: null,
  user: { user_id: 'operator', principal_type: 'user', scopes: ['*'], project_ids: [] },
})

beforeEach(() => {
  setActivePinia(createPinia())
  getRuntimeConfig().apiBaseUrl = 'https://gateway.test/api/v1'
  const session = useSessionStore()
  session.credentialKind = 'session'
  session.accessToken = 'original'
  session.refreshToken = 'refresh'
  session.currentUser = { principal_id: 'operator', principal_type: 'user', scopes: ['*'], project_ids: [] }
  configureHttpClient({
    getAccessToken: () => session.accessToken,
    refreshAccessToken: () => session.refreshAccessToken(),
    onUnauthorized: () => session.clearForAuthFailure(),
  })
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  configureHttpClient({ getAccessToken: () => null, refreshAccessToken: async () => false, onUnauthorized: vi.fn() })
  getRuntimeConfig().apiBaseUrl = originalUrl
  fetchMock.mockReset()
  vi.unstubAllGlobals()
  vi.useRealTimers()
  sessionStorage.clear()
  localStorage.clear()
})

describe('登录续期的取消和恢复', () => {
  it('目录请求取消后立即退出，另一项 v2 状态查询仍可复用续期结果', async () => {
    let complete!: (response: Response) => void
    fetchMock.mockResolvedValueOnce(unauthorized()).mockResolvedValueOnce(unauthorized())
      .mockReturnValueOnce(new Promise(resolve => { complete = resolve }))
      .mockResolvedValueOnce(Response.json({ generation: 2 }))
    const owner = new AbortController()
    const catalog = getWorkflowNodeCatalog({}, owner.signal)
    const status = apiV2Request('/workflows/node-packs/status')
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3))
    expect(fetchMock.mock.calls[2][0]).toContain('/auth/refresh')
    owner.abort()
    await expect(catalog).rejects.toMatchObject({ name: 'AbortError' })
    expect(fetchMock.mock.calls[2][1]?.signal?.aborted).toBe(false)
    complete(renewed())
    await expect(status).resolves.toEqual({ generation: 2 })
    expect(fetchMock).toHaveBeenCalledTimes(4)
    expect(fetchMock.mock.calls[3][0]).toContain('/api/v2/workflows/node-packs/status')
    expect(new Headers(fetchMock.mock.calls[3][1]?.headers).get('Authorization')).toBe('Bearer renewed')
  })

  it('共享续期超时释放等待者，保留凭据并允许下次请求恢复', async () => {
    vi.useFakeTimers()
    fetchMock.mockResolvedValueOnce(unauthorized()).mockReturnValueOnce(new Promise(() => undefined))
    const session = useSessionStore()
    const request = expect(apiRequest('/system/me')).rejects.toMatchObject({ name: 'TimeoutError' })
    await vi.advanceTimersByTimeAsync(30_001)
    await request
    expect(session.refreshPromise).toBeNull()
    expect(session.isAuthenticated).toBe(true)
    expect(session.refreshToken).toBe('refresh')
    expect(fetchMock.mock.calls[1][1]?.signal?.aborted).toBe(true)
    fetchMock.mockResolvedValueOnce(unauthorized()).mockResolvedValueOnce(renewed()).mockResolvedValueOnce(Response.json({}))
    await apiRequest('/system/me')
    expect(session.refreshToken).toBe('next')
    expect(vi.getTimerCount()).toBe(0)
  })

  it.each([0, 503])('续期发生临时错误 %i 时保留登录身份', async status => {
    fetchMock.mockResolvedValueOnce(unauthorized())
    if (status) fetchMock.mockResolvedValueOnce(new Response(null, { status }))
    else fetchMock.mockRejectedValueOnce(new TypeError('offline'))
    await expect(apiV2Request('/workflows/node-packs/status')).rejects.toMatchObject({ status })
    expect(useSessionStore().accessToken).toBe('original')
    expect(useSessionStore().currentUser?.principal_id).toBe('operator')
    expect(useSessionStore().refreshPromise).toBeNull()
  })

  it('续期凭据明确失效时清除原会话', async () => {
    fetchMock.mockResolvedValueOnce(unauthorized()).mockResolvedValueOnce(unauthorized())
    await expect(apiRequest('/system/me')).rejects.toMatchObject({ status: 401 })
    expect(useSessionStore().isAuthenticated).toBe(false)
    expect(useSessionStore().refreshToken).toBeNull()
  })
})
