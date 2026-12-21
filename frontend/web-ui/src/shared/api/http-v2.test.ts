import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiV2Request, apiV2Response, configureHttpClient } from './http-client'
import { getRuntimeConfig } from '@/platform/runtime/runtime-config'

const renew = vi.fn(async () => true)
const fetchMock = vi.fn<typeof fetch>()
const oldUrl = getRuntimeConfig().apiBaseUrl

beforeEach(() => {
  getRuntimeConfig().apiBaseUrl = 'https://gateway.test/amvar/api/v1/'
  configureHttpClient({
    getAccessToken: () => 'test', refreshAccessToken: renew, onUnauthorized: vi.fn(),
  })
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => {
  getRuntimeConfig().apiBaseUrl = oldUrl
  configureHttpClient({ getAccessToken: () => null, refreshAccessToken: async () => false, onUnauthorized: vi.fn() })
  vi.unstubAllGlobals()
  vi.clearAllMocks()
  vi.useRealTimers()
})

describe('工作台扩展请求', () => {
  it('沿用部署前缀、认证和 multipart，禁止跳转和身份续期重放写操作', async () => {
    const upload = new FormData()
    upload.set('operation_id', 'abc')
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 401 }))
    await expect(apiV2Request('/workflows/node-packs/changes', {
      method: 'POST', body: upload, redirect: 'follow', retryOnUnauthorized: true,
    })).rejects.toMatchObject({ status: 401 })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, request] = fetchMock.mock.calls[0]
    expect(url).toBe('https://gateway.test/amvar/api/v2/workflows/node-packs/changes')
    expect(request?.body).toBe(upload)
    expect(request?.redirect).toBe('error')
    expect(new Headers(request?.headers).get('authorization')).toBe('Bearer test')
    expect(renew).not.toHaveBeenCalled()
  })
  it('续期后继续按 v2 只读，304 不解析为 JSON 或模块字节', async () => {
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 401 }))
      .mockResolvedValueOnce(new Response(null, { status: 304, headers: { ETag: '"ok"' } }))
    const response = await apiV2Response('/workflows/extension-catalog', { acceptStatus: [304] })
    expect(renew).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[1][0]).toContain('/api/v2/workflows/')
    expect(response.status).toBe(304)
    expect(response.bodyUsed).toBe(false)
  })
  it('状态查询与已提交的变更即使遇到无响应的传输也会停止等待且不重发', async () => {
    vi.useFakeTimers()
    for (const [path, method, body, duration] of [
      ['/workflows/node-packs/status', 'GET', undefined, 20_000],
      ['/workflows/node-pack-services', 'POST', { operation_id: 'a' }, 120_000],
      ['/workflows/node-packs/changes', 'POST', new FormData(), 300_000],
    ] as const) {
      fetchMock.mockClear().mockReturnValueOnce(new Promise(() => undefined))
      const waiting = expect(apiV2Request(path, { method, body })).rejects.toMatchObject({ name: 'TimeoutError' })
      await vi.advanceTimersByTimeAsync(duration + 1)
      await waiting
      expect(fetchMock).toHaveBeenCalledTimes(1)
      expect(fetchMock.mock.calls[0][1]?.signal?.aborted).toBe(true)
      expect(vi.getTimerCount()).toBe(0)
    }
  })

  it('主动撤销后不等待迟到的登录续期，不再发出第二次请求', async () => {
    let finish!: (ok: boolean) => void
    renew.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 401 }))
    const owner = new AbortController()
    const waiting = apiV2Request('/workflows/extension-revision', { signal: owner.signal })
    await vi.waitFor(() => expect(renew).toHaveBeenCalledTimes(1))
    owner.abort()
    await expect(waiting).rejects.toMatchObject({ name: 'AbortError' })
    finish(true)
    await Promise.resolve()
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('不向外部地址和无法识别版本的基址发送凭证', async () => {
    await expect(apiV2Request('//untrusted.test')).rejects.toThrow('地址')
    getRuntimeConfig().apiBaseUrl = 'https://gateway.test/api'
    await expect(apiV2Request('/workflows/example')).rejects.toThrow('地址')
    expect(fetchMock).not.toHaveBeenCalled()
  })
})
