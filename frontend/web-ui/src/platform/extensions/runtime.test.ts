import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiV2Request, apiV2Response } from '@/shared/api/http-client'
import { getActivation } from './registry'
import {
  connectExtensions, extensionCatalog, extensionError, extensionPages, extensionRevision, extensionStatus,
  refreshExtensions, resolveContribution, resolvePage, retryExtension, verifyBinding,
} from './runtime'
import type { ExtensionCatalog, InstalledExtension } from './types'

vi.mock('@/shared/api/http-client', () => ({ apiV2Request: vi.fn(), apiV2Response: vi.fn() }))
const first = 'a.measure'
const second = 'b.measure'
function installed(pack: string, activation = 1): InstalledExtension {
  return {
    activation, backend_digest: 'a'.repeat(64), ui_digest: '1'.repeat(64),
    extension: {
      id: pack, format_id: 'amvision.node-pack-ui.v1', workbenchApi: '>=1 <2', version: '1.0.0',
      hostCapabilities: ['deployments.select'], assets: [],
      pages: [{ id: 'pick', title: '选择', panel: 'deployments.select', options: { taskType: 'detection' }, scopes: [] }],
      contributions: [{ kind: 'inspector', nodeType: 'custom.' + pack, exportId: 'render' }],
    },
  }
}
function data(generation = 1, activation = 1, grant = 'c'): ExtensionCatalog {
  return {
    revision: generation.toString(16).padStart(64, '0'), authorization: grant.repeat(64), generation,
    nodes: [first, second].map(node_pack_id => ({ node_pack_id, node_type_id: 'custom.' + node_pack_id })) as ExtensionCatalog['nodes'],
    extensions: { [first]: installed(first, activation), [second]: installed(second) },
  }
}
function response(catalog = data()) {
  return Response.json(catalog, { headers: { ETag: '"' + catalog.revision + '"' } })
}

const read = vi.mocked(apiV2Response)
const check = vi.mocked(apiV2Request)
const broadcast = vi.fn()
let close: (() => void) | undefined
class Channel {
  onmessage?: () => void
  postMessage = broadcast
  close = vi.fn()
  constructor() { channel = this }
}
let channel: Channel

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('BroadcastChannel', Channel)
  read.mockImplementation(async () => response())
  check.mockResolvedValue({ revision: data().revision })
  close = connectExtensions()
})
afterEach(() => {
  close?.()
  vi.useRealTimers()
  vi.resetAllMocks()
  vi.unstubAllGlobals()
})

describe('跨页目录与挂载身份', () => {
  it('并发启动只读一次，已授权的 304 原样复用，不触发编辑器重建', async () => {
    close?.()
    read.mockClear()
    close = connectExtensions()
    await Promise.all([refreshExtensions(), refreshExtensions()])
    expect(read).toHaveBeenCalledTimes(1)
    const view = resolvePage(first, 'pick')
    expect(view).not.toBeNull()
    expect(extensionPages.value).toHaveLength(2)
    const revision = extensionRevision.value
    read.mockResolvedValueOnce(new Response(null, { status: 304, headers: { ETag: '"' + data().revision + '"' } }))
    expect(await refreshExtensions()).toBe(true)
    expect(read.mock.calls[1][1]?.headers).toEqual({ 'If-None-Match': '"' + data().revision + '"' })
    expect(resolvePage(first, 'pick')).toBe(view)
    expect(extensionRevision.value).toBe(revision)
  })

  it('暂存不同版本不重挂，更换生效代次只撤销变动的包，授权变化撤销全部旧句柄', async () => {
    await refreshExtensions()
    const a = resolveContribution('inspector', 'custom.' + first)!
    const b = resolvePage(second, 'pick')!
    const signal = getActivation(a)!.controller.signal
    const revision = extensionRevision.value
    read.mockResolvedValueOnce(response(data(2)))
    await refreshExtensions({ broadcast: true })
    expect(broadcast).toHaveBeenCalledWith('changed')
    expect(signal.aborted).toBe(false)
    expect(extensionRevision.value).toBe(revision)
    read.mockResolvedValueOnce(response(data(4, 4)))
    await refreshExtensions()
    expect(signal.aborted).toBe(true)
    expect(getActivation(a)).toBeNull()
    expect(resolveContribution('inspector', 'custom.' + first)).not.toBe(a)
    expect(resolvePage(second, 'pick')).toBe(b)
    read.mockResolvedValueOnce(response(data(4, 4, 'd')))
    await refreshExtensions()
    expect(getActivation(b)).toBeNull()
  })

  it('写操作即使没收到通知也要核对授权，失去本机连接后暂停且可恢复', async () => {
    await refreshExtensions()
    const a = resolvePage(first, 'pick')!
    const next = data(2)
    delete next.extensions[first]
    read.mockResolvedValueOnce(response(next))
    check.mockResolvedValueOnce({ revision: next.revision })
    expect(await verifyBinding(a)).toBe(false)
    expect(resolvePage(first, 'pick')).toBeNull()
    const b = resolvePage(second, 'pick')!
    check.mockRejectedValueOnce(new TypeError('offline'))
    expect(await verifyBinding(b)).toBe(false)
    expect(extensionCatalog.value).toBeNull()
    expect(extensionError.value).toBeTruthy()
    window.dispatchEvent(new Event('online'))
    await refreshExtensions()
    expect(extensionError.value).toBe('')
    expect(resolvePage(first, 'pick')).not.toBeNull()
    expect(await verifyBinding(b)).toBe(false)
  })

  it('同批挂载共用一次复核，发出后到达的操作无法搭用旧回复', async () => {
    await refreshExtensions()
    const a = resolvePage(first, 'pick')!
    const b = resolvePage(second, 'pick')!
    let finish!: (reply: object) => void
    check.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    const pending = Promise.all([verifyBinding(a), verifyBinding(b), verifyBinding(a)])
    await Promise.resolve()
    expect(check).toHaveBeenCalledTimes(1)
    expect(await verifyBinding(a)).toBe(true)
    expect(check).toHaveBeenCalledTimes(2)
    finish({ revision: data().revision })
    expect(await pending).toEqual([true, true, true])
  })

  it('不可中断的目录请求也要超时撤权，恢复后忽略故障请求的迟到数据', async () => {
    await refreshExtensions()
    let finish!: (reply: Response) => void
    read.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    const slow = refreshExtensions()
    await vi.advanceTimersByTimeAsync(15_100)
    expect(await slow).toBe(false)
    expect(extensionCatalog.value).toBeNull()
    expect(extensionError.value).not.toBe('')
    read.mockResolvedValueOnce(response(data(7, 7)))
    expect(await refreshExtensions()).toBe(true)
    finish(response(data(3)))
    await Promise.resolve()
    expect(extensionCatalog.value?.generation).toBe(7)
  })

  it('即使指针没换也要验证本机节点的归属和完整性', async () => {
    await refreshExtensions()
    const old = resolvePage(first, 'pick')!
    const changed = data()
    changed.nodes = changed.nodes.slice(1)
    read.mockResolvedValueOnce(response(changed))
    await refreshExtensions()
    expect(getActivation(old)).toBeNull()
    expect(extensionStatus.value[first].state).toBe('blocked')
    expect(resolvePage(second, 'pick')).not.toBeNull()
  })

  it('卸载、重启、停用等通知只唤醒重读，迟到请求不会覆盖新数据', async () => {
    await refreshExtensions()
    let finish!: (value: Response) => void
    read.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    const slow = refreshExtensions()
    const old = read.mock.calls.at(-1)![1]!.signal!
    read.mockResolvedValueOnce(response(data(7, 7)))
    channel.onmessage?.()
    expect(old.aborted).toBe(true)
    await refreshExtensions()
    finish(response(data(2)))
    expect(await slow).toBe(false)
    expect(extensionCatalog.value?.generation).toBe(7)
    expect(broadcast).not.toHaveBeenCalled()
  })

  it('无关包保持可用，不能覆盖内建节点或窃取其他包的扩展点', async () => {
    await refreshExtensions()
    const b = resolvePage(second, 'pick')
    const next = data(2)
    next.extensions[first].extension.contributions[0].nodeType = 'custom.' + second
    read.mockResolvedValueOnce(response(next))
    await refreshExtensions()
    expect(extensionStatus.value[first].state).toBe('blocked')
    expect(resolvePage(first, 'pick')).toBeNull()
    expect(resolveContribution('inspector', 'custom.' + second)?.packId).toBe(second)
    expect(resolvePage(second, 'pick')).toBe(b)
    expect(await retryExtension('absent')).toBe(false)
  })

  it('断网、重新可见和退出登录时清除旧授权及定时器，防止重复订阅', async () => {
    await refreshExtensions()
    const old = resolvePage(first, 'pick')!
    window.dispatchEvent(new Event('offline'))
    expect(getActivation(old)).toBeNull()
    await refreshExtensions()
    await vi.advanceTimersByTimeAsync(31_000)
    expect(check).toHaveBeenCalled()
    const prior = channel
    close = connectExtensions()
    await refreshExtensions()
    expect(prior.close).toHaveBeenCalledTimes(1)
    close()
    expect(channel.close).toHaveBeenCalledTimes(1)
    expect(extensionCatalog.value).toBeNull()
    expect(extensionPages.value).toHaveLength(0)
    expect(vi.getTimerCount()).toBe(0)
    expect(await refreshExtensions()).toBe(false)
  })

  it('无效 304 不能复用缓存，重试必须执行完整读取', async () => {
    await refreshExtensions()
    read.mockResolvedValueOnce(new Response(null, { status: 304, headers: { ETag: '"other"' } }))
    expect(await refreshExtensions()).toBe(false)
    expect(extensionCatalog.value).toBeNull()
    expect(await refreshExtensions()).toBe(true)
    expect(read.mock.calls.at(-1)![1]?.headers).toEqual({})
  })
})
