import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useSessionStore } from './session.store'
import { apiRequest } from '@/shared/api/http-client'
import type { SystemBootstrapResponse } from '@/shared/contracts'

vi.mock('@/shared/api/http-client', () => ({ apiRequest: vi.fn() }))

function response(devices: Record<string, unknown> = {}): SystemBootstrapResponse {
  return {
    auth_mode: 'local', devices, visible_projects: [], current_user: null,
    bearer_auth_enabled: true, websocket_query_token_enabled: true, providers: [], capabilities: {},
  }
}

function deferred() {
  let resolve!: (value: SystemBootstrapResponse) => void
  let reject!: (reason: Error) => void
  const promise = new Promise<SystemBootstrapResponse>((finish, fail) => { resolve = finish; reject = fail })
  return { promise, resolve, reject }
}

beforeEach(() => {
  vi.resetAllMocks()
  localStorage.clear()
  sessionStorage.clear()
  setActivePinia(createPinia())
  useSessionStore().accessToken = 'test-session'
})

describe('设备摘要并发加载', () => {
  it('同一会话的二十个等待者只发一次探测，完成后复用设备缓存', async () => {
    const request = deferred()
    vi.mocked(apiRequest).mockReturnValue(request.promise)
    const session = useSessionStore()
    const waiting = Array.from({ length: 20 }, () => session.ensureDeviceBootstrap())
    expect(apiRequest).toHaveBeenCalledOnce()
    const result = response({ gpu: { available: true } })
    request.resolve(result)
    expect(await Promise.all(waiting)).toEqual(Array.from({ length: 20 }, () => result))
    expect(session.deviceBootstrapPromise).toBeNull()
    expect(await session.ensureDeviceBootstrap()).toEqual(result)
    expect(apiRequest).toHaveBeenCalledOnce()
  })

  it('失败时保留轻量摘要，所有等待者结束后允许再次探测', async () => {
    const request = deferred()
    vi.mocked(apiRequest).mockReturnValueOnce(request.promise)
    const session = useSessionStore()
    session.bootstrap = response()
    const first = session.ensureDeviceBootstrap()
    const second = session.ensureDeviceBootstrap()
    request.reject(new Error('offline'))
    expect(await first).toEqual(response())
    expect(await second).toEqual(response())
    const result = response({ gpu: { available: false } })
    vi.mocked(apiRequest).mockResolvedValueOnce(result)
    expect(await session.ensureDeviceBootstrap()).toEqual(result)
    expect(apiRequest).toHaveBeenCalledTimes(2)
  })

  it.each(['token', 'permissions'] as const)('%s 变化后发起新请求，旧请求不能回填或清除新请求', async change => {
    const oldRequest = deferred()
    const newRequest = deferred()
    vi.mocked(apiRequest).mockReturnValueOnce(oldRequest.promise).mockReturnValueOnce(newRequest.promise)
    const session = useSessionStore()
    const oldWaiting = session.ensureDeviceBootstrap()
    if (change === 'token') session.accessToken = 'new-session'
    else session.accessRevision++
    const newWaiting = session.ensureDeviceBootstrap()
    expect(apiRequest).toHaveBeenCalledTimes(2)
    oldRequest.resolve(response({ old: true }))
    expect(await oldWaiting).toBeNull()
    expect(session.bootstrap).toBeNull()
    const thirdWaiting = session.ensureDeviceBootstrap()
    expect(apiRequest).toHaveBeenCalledTimes(2)
    newRequest.resolve(response({ current: true }))
    expect(await newWaiting).toEqual(response({ current: true }))
    expect(await thirdWaiting).toEqual(response({ current: true }))
    expect(session.bootstrap?.devices).toEqual({ current: true })
    expect(session.deviceBootstrapPromise).toBeNull()
  })

  it('退出登录后迟到探测不返回旧主体数据，也不恢复已清理的摘要', async () => {
    const request = deferred()
    vi.mocked(apiRequest).mockReturnValueOnce(request.promise)
    const session = useSessionStore()
    const waiting = session.ensureDeviceBootstrap()
    session.clearCredentials()
    request.resolve(response({ gpu: { available: true } }))
    expect(await waiting).toBeNull()
    expect(session.bootstrap).toBeNull()
    expect(session.deviceBootstrapPromise).toBeNull()
  })

  it('权限变更后旧探测失败不返回新会话摘要', async () => {
    const request = deferred()
    vi.mocked(apiRequest).mockReturnValueOnce(request.promise)
    const session = useSessionStore()
    const waiting = session.ensureDeviceBootstrap()
    session.accessRevision++
    session.bootstrap = response({ current: true })
    request.reject(new Error('offline'))
    expect(await waiting).toBeNull()
    expect(session.bootstrap.devices).toEqual({ current: true })
  })

  it('显式刷新仍请求最新设备，迟到轻量摘要不丢失设备结果', async () => {
    const full = deferred()
    const light = deferred()
    vi.mocked(apiRequest).mockReturnValueOnce(full.promise).mockReturnValueOnce(light.promise)
    const session = useSessionStore()
    const waiting = session.ensureDeviceBootstrap()
    const lightweight = session.loadBootstrap({ includeDevices: false })
    full.resolve(response({ gpu: { available: true } }))
    await waiting
    light.resolve(response())
    await lightweight
    expect(session.bootstrap?.devices).toEqual({ gpu: { available: true } })
    vi.mocked(apiRequest).mockResolvedValueOnce(response({ gpu: { available: false } }))
    await session.loadBootstrap({ includeDevices: true })
    expect(session.bootstrap?.devices).toEqual({ gpu: { available: false } })
    expect(apiRequest).toHaveBeenCalledTimes(3)
  })

  it('不同 Pinia 实例不会共用请求', async () => {
    const first = deferred()
    const second = deferred()
    vi.mocked(apiRequest).mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise)
    const original = useSessionStore()
    const waiting = original.ensureDeviceBootstrap()
    const separate = useSessionStore(createPinia())
    separate.accessToken = original.accessToken
    const otherWaiting = separate.ensureDeviceBootstrap()
    expect(apiRequest).toHaveBeenCalledTimes(2)
    first.resolve(response({ first: true }))
    second.resolve(response({ second: true }))
    await Promise.all([waiting, otherWaiting])
    expect(original.bootstrap?.devices).toEqual({ first: true })
    expect(separate.bootstrap?.devices).toEqual({ second: true })
  })
})
