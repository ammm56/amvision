import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createHash, webcrypto } from './test-crypto'
import { apiV2Response } from '@/shared/api/http-client'
import { loadModule, moduleImporter, within } from './module-loader'
import { applyCatalog, ensureModule, extensionStatus, getActivation, resolvePage } from './registry'
import type { ExtensionAsset, ExtensionCatalog, InstalledExtension } from './types'

vi.mock('@/shared/api/http-client', () => ({ apiV2Response: vi.fn() }))

const code = 'export const apiMajor = 1'
const css = '.readout { color: teal }'
const packId = 'offline.measure'
const view = { apiMajor: 1, views: { render: () => ({ update() {}, dispose() {} }) } }
const response = (content = code, mime = 'text/javascript', length?: number) =>
  new Response(content, { headers: { 'Content-Type': mime, ...(length == null ? {} : { 'Content-Length': String(length) }) } })

function asset(key: 'entry' | 'style', text: string): ExtensionAsset {
  return {
    key, file: key === 'entry' ? 'index.mjs' : 'style.css',
    size: new TextEncoder().encode(text).byteLength,
    mediaType: key === 'entry' ? 'text/javascript' : 'text/css',
    sha256: createHash('sha256').update(text).digest('hex'),
  }
}
function installed(assets = [asset('entry', code)]): InstalledExtension {
  return {
    ui_digest: 'b'.repeat(64), backend_digest: 'a'.repeat(64), activation: 1,
    extension: {
      format_id: 'amvision.node-pack-ui.v1', id: packId, version: '1', workbenchApi: '>=1,<2',
      hostCapabilities: [], assets, contributions: [],
      pages: [{ id: 'meter', title: '量规', exportId: 'render', scopes: [], options: {} }],
    },
  }
}
function publish(pack: InstalledExtension) {
  const data: ExtensionCatalog = {
    revision: 'a'.repeat(64), generation: 1, authorization: '1'.repeat(64), nodes: [], extensions: { [packId]: pack },
  }
  applyCatalog(data)
  return resolvePage(packId, 'meter')!
}
const verify = vi.fn(async () => true)
const read = vi.mocked(apiV2Response)
const load = (pack = installed()) => loadModule(pack, new AbortController().signal, verify, vi.fn())

beforeEach(() => {
  vi.stubGlobal('crypto', webcrypto)
  vi.stubGlobal('isSecureContext', true)
  vi.stubGlobal('URL', class extends URL { static createObjectURL() { return 'blob:test' } })
  vi.spyOn(moduleImporter, 'evaluate').mockResolvedValue(view)
  read.mockImplementation(async () => response())
})
afterEach(() => {
  applyCatalog(null)
  vi.clearAllMocks()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('独立模块装载', () => {
  it('两个挂载点复用同一对校验后的字节，读菜单和注册不求值脚本', async () => {
    const binding = publish(installed([asset('entry', code), asset('style', css)]))
    expect(read).not.toHaveBeenCalled()
    read.mockResolvedValueOnce(response(code, 'text/javascript; charset=UTF-8'))
      .mockResolvedValueOnce(response(css, 'text/css'))
    const [one, two] = await Promise.all([ensureModule(binding, verify), ensureModule(binding, verify)])
    expect(one).toBe(two)
    expect(one.style).toBe(css)
    expect(read).toHaveBeenCalledTimes(2)
    expect(read.mock.calls[0][0]).toBe('/workflows/extension-assets/offline.measure/' + 'b'.repeat(64) + '/entry')
    expect(moduleImporter.evaluate).toHaveBeenCalledTimes(1)
    expect(new TextDecoder().decode(vi.mocked(moduleImporter.evaluate).mock.calls[0][0])).toBe(code)
    expect(extensionStatus.value[packId].state).toBe('ready')
  })
  it('频繁断网后只复用同一授权和生效代次的模块，每次都重新创建视图身份', async () => {
    let current = publish(installed())
    await ensureModule(current, verify)
    for (let cycle = 0; cycle < 100; cycle++) {
      const old = current
      applyCatalog(null, undefined, true)
      expect(getActivation(old)).toBeNull()
      current = publish(installed())
      expect(current).not.toBe(old)
      // 部分重连期间用户只浏览菜单，还没打开扩展就再次断开。
      if (cycle % 2 === 1) await ensureModule(current, verify)
    }
    expect(moduleImporter.evaluate).toHaveBeenCalledTimes(1)
    applyCatalog(null, undefined, true)
    await ensureModule(publish({ ...installed(), activation: 2 }), verify)
    expect(moduleImporter.evaluate).toHaveBeenCalledTimes(2)
    applyCatalog(null, undefined, true)
    applyCatalog(null)
    await ensureModule(publish({ ...installed(), activation: 2 }), verify)
    expect(moduleImporter.evaluate).toHaveBeenCalledTimes(3)
  })

  it.each([
    ['错误 MIME', () => response(code, 'text/html')],
    ['长度不符', () => response(code, 'text/javascript', 100)],
    ['截断', () => response(code.slice(0, -1))],
    ['超长', () => response(code + '!')],
    ['摘要失配', () => response(code.replace('1', '2'))],
    ['无正文', () => new Response(null, { status: 304 })],
  ] as const)('%s 时不允许求值', async (_, make) => {
    read.mockResolvedValueOnce(make())
    await expect(load()).rejects.toThrow()
    expect(moduleImporter.evaluate).not.toHaveBeenCalled()
  })
  it('审批失效或样式损坏也禁止入口求值', async () => {
    verify.mockResolvedValueOnce(false)
    await expect(load()).rejects.toThrow('授权')
    read.mockResolvedValueOnce(response()).mockResolvedValueOnce(response('a'.repeat(css.length), 'text/css'))
    await expect(load(installed([asset('entry', code), asset('style', css)]))).rejects.toThrow('SHA-256')
    expect(moduleImporter.evaluate).not.toHaveBeenCalled()
  })
  it('非安全上下文不获取代码，声明面板仍可解析', async () => {
    vi.stubGlobal('isSecureContext', false)
    const pack = installed()
    pack.extension.hostCapabilities.push('deployments.select')
    pack.extension.pages.push({ id: 'host', title: '面板', scopes: [], panel: 'deployments.select', options: {} })
    const binding = publish(pack)
    expect(resolvePage(packId, 'host')?.page?.panel).toBe('deployments.select')
    await expect(ensureModule(binding, verify)).rejects.toThrow('HTTPS')
    expect(read).not.toHaveBeenCalled()
  })
  it('主版本或声明导出不符时失败，未声明的多余导出不会注册', async () => {
    vi.mocked(moduleImporter.evaluate).mockResolvedValueOnce({ ...view, apiMajor: 2 })
      .mockResolvedValueOnce({ ...view, views: { other: () => null } })
    await expect(load()).rejects.toThrow('版本')
    await expect(load()).rejects.toThrow('render')
  })
  it('同一授权中记住求值失败，避免画布重绘时重复执行错误模块', async () => {
    const binding = publish(installed())
    vi.mocked(moduleImporter.evaluate).mockRejectedValueOnce(new Error('脚本异常'))
    await expect(ensureModule(binding, verify)).rejects.toThrow('脚本异常')
    await expect(ensureModule(binding, verify)).rejects.toThrow('脚本异常')
    expect(moduleImporter.evaluate).toHaveBeenCalledTimes(1)
    expect(extensionStatus.value[packId].state).toBe('error')
  })
  it('撤销时中断进行中的读操作，迟到的响应不会进入新注册表', async () => {
    const binding = publish(installed())
    let finish!: (r: Response) => void
    read.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    const task = ensureModule(binding, verify)
    applyCatalog(null)
    expect(getActivation(binding)).toBeNull()
    finish(response())
    await expect(task).rejects.toMatchObject({ name: 'AbortError' })
    expect(moduleImporter.evaluate).not.toHaveBeenCalled()
    expect(extensionStatus.value).toEqual({})
  })
  it('最后一个挂载点离开才取消读取，立即重开时旧请求不影响新请求', async () => {
    const binding = publish(installed())
    const first = new AbortController()
    const second = new AbortController()
    let finish!: (r: Response) => void
    read.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    const a = ensureModule(binding, verify, first.signal)
    const b = ensureModule(binding, verify, second.signal)
    expect(read).toHaveBeenCalledTimes(1)
    const signal = read.mock.calls[0][1]!.signal!
    first.abort()
    await expect(a).rejects.toMatchObject({ name: 'AbortError' })
    expect(signal.aborted).toBe(false)
    second.abort()
    expect(signal.aborted).toBe(true)
    expect(extensionStatus.value[packId].state).toBe('idle')
    const fresh = ensureModule(binding, verify, new AbortController().signal)
    await expect(b).rejects.toMatchObject({ name: 'AbortError' })
    finish(response())
    expect((await fresh).module).toBe(view)
    expect(read).toHaveBeenCalledTimes(2)
    expect(verify).toHaveBeenCalledOnce()
    expect(moduleImporter.evaluate).toHaveBeenCalledOnce()
    expect(extensionStatus.value[packId].state).toBe('ready')
  })
  it('管理页显式重试期间关闭视图不取消装载', async () => {
    const binding = publish(installed())
    const owner = new AbortController()
    const waiting = ensureModule(binding, verify, owner.signal)
    const retry = ensureModule(binding, verify)
    owner.abort()
    await expect(waiting).rejects.toMatchObject({ name: 'AbortError' })
    expect((await retry).module).toBe(view)
    expect(read).toHaveBeenCalledOnce()
    expect(moduleImporter.evaluate).toHaveBeenCalledOnce()
  })
  it('授权复核期间取消后，迟到的复核结果不能触发入口求值', async () => {
    const binding = publish(installed())
    const owner = new AbortController()
    let finish!: (r: boolean) => void
    verify.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    const waiting = ensureModule(binding, verify, owner.signal)
    await vi.waitFor(() => expect(verify).toHaveBeenCalledOnce())
    owner.abort()
    finish(true)
    await expect(waiting).rejects.toMatchObject({ name: 'AbortError' })
    expect(moduleImporter.evaluate).not.toHaveBeenCalled()
    expect(extensionStatus.value[packId].state).toBe('idle')
  })
  it('求值期间关闭并重开后，迟到模块不得替换新缓存', async () => {
    const binding = publish(installed())
    const owner = new AbortController()
    let finish!: (mod: typeof view) => void
    const late = new Promise<typeof view>(resolve => { finish = resolve })
    const evaluate = vi.mocked(moduleImporter.evaluate).mockReturnValueOnce(late)
    const waiting = ensureModule(binding, verify, owner.signal)
    await vi.waitFor(() => expect(evaluate).toHaveBeenCalledOnce())
    owner.abort()
    await expect(waiting).rejects.toMatchObject({ name: 'AbortError' })
    expect(evaluate.mock.calls[0][1].aborted).toBe(true)
    const replacement = await ensureModule(binding, verify)
    finish({ ...view })
    await late
    await Promise.resolve()
    expect(getActivation(binding)?.loaded).toBe(replacement)
    expect(extensionStatus.value[packId].state).toBe('ready')
    expect(evaluate).toHaveBeenCalledTimes(2)
  })
  it('超时和主动中止都清理定时器', async () => {
    vi.useFakeTimers()
    const owner = new AbortController()
    const never = new Promise<void>(() => undefined)
    const stalled = expect(within(never, owner.signal, 250, '测试')).rejects.toThrow('超时')
    await vi.advanceTimersByTimeAsync(250)
    await stalled
    const cancelled = within(never, owner.signal, 1000, '测试')
    owner.abort()
    await expect(cancelled).rejects.toMatchObject({ name: 'AbortError' })
    expect(vi.getTimerCount()).toBe(0)
  })
})
