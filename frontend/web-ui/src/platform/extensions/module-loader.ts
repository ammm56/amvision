/** 只执行从本机受权 API 取得并校验过的同一份字节。 */
import { apiV2Response } from '@/shared/api/http-client'
import type { ExtensionAsset, ExtensionModule, InstalledExtension } from './types'

export interface LoadedModule {
  module: ExtensionModule
  style?: string
}

const MAX_ASSET_BYTES = 8 * 1024 * 1024
const DECODER = new TextDecoder('utf-8', { fatal: true })

export function unsupportedReason(): string {
  if (!globalThis.crypto?.subtle || window.isSecureContext === false) {
    return '运行扩展脚本需要本机回环地址或受信 HTTPS。仍可使用通用控件和声明式页面。'
  }
  if (!URL.createObjectURL || !HTMLElement.prototype.attachShadow) return '浏览器不支持当前工作台扩展接口。'
  return ''
}

/** 限制宿主等待时间。迟到的视图由调用者清理，不能重新接入已撤销的授权。 */
export function within<T>(pending: Promise<T>, signal: AbortSignal, timeout: number, label: string): Promise<T> {
  return new Promise((resolve, reject) => {
    const finish = () => {
      clearTimeout(timer)
      signal.removeEventListener('abort', cancelled)
    }
    const cancelled = () => {
      finish()
      reject(new DOMException('界面已撤销', 'AbortError'))
    }
    const timer = setTimeout(() => {
      finish()
      reject(new Error(label + '超时'))
    }, timeout)
    signal.addEventListener('abort', cancelled, { once: true })
    if (signal.aborted) cancelled()
    pending.then(value => { finish(); resolve(value) }, error => { finish(); reject(error) })
  })
}

async function verifiedBytes(
  path: string, asset: ExtensionAsset, signal: AbortSignal,
): Promise<Uint8Array<ArrayBuffer>> {
  const mime = asset.key === 'entry' ? 'text/javascript' : 'text/css'
  if (asset.mediaType !== mime || !Number.isSafeInteger(asset.size) || asset.size < 1 || asset.size > MAX_ASSET_BYTES) {
    throw new Error('扩展资源声明不正确')
  }
  const response = await apiV2Response(path, { signal, cache: 'no-store', retryTransientRead: false })
  if (signal.aborted) {
    await response.body?.cancel().catch(() => undefined)
    signal.throwIfAborted()
  }
  const type = response.headers.get('content-type')?.split(';', 1)[0]?.trim().toLowerCase()
  const declared = response.headers.get('content-length')
  if (response.status !== 200 || response.redirected || type !== mime || !response.body
    || (declared && !response.headers.get('content-encoding') && Number(declared) !== asset.size)) {
    await response.body?.cancel().catch(() => undefined)
    throw new Error('扩展资源类型或长度不符')
  }
  const bytes = new Uint8Array(asset.size)
  const reader = response.body.getReader()
  let offset = 0
  try {
    for (;;) {
      const { done, value } = await reader.read()
      signal.throwIfAborted()
      if (done) break
      if (offset + value.byteLength > asset.size) throw new Error('扩展资源超出声明长度')
      bytes.set(value, offset)
      offset += value.byteLength
    }
  } finally {
    await reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
  signal.throwIfAborted()
  if (offset !== asset.size) throw new Error('扩展资源不完整')
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))
  if (Array.from(hash, byte => byte.toString(16).padStart(2, '0')).join('') !== asset.sha256) {
    throw new Error('扩展资源 SHA-256 校验失败')
  }
  return bytes
}

/** 入口只使用短期 Blob URL。浏览器的模块记录可能持久保留，工作台只持有当前版本。 */
export const moduleImporter = {
  async evaluate(bytes: Uint8Array<ArrayBuffer>, signal: AbortSignal): Promise<unknown> {
    signal.throwIfAborted()
    const url = URL.createObjectURL(new Blob([bytes], { type: 'text/javascript' }))
    try {
      return await within(import(/* @vite-ignore */ url), signal, 8_000, '扩展模块载入')
    } finally {
      URL.revokeObjectURL(url)
    }
  },
}

export async function loadModule(
  installed: InstalledExtension, signal: AbortSignal, verify: () => Promise<boolean>,
  timed: (stage: 'verify' | 'load', elapsedMs: number) => void,
): Promise<LoadedModule> {
  const reason = unsupportedReason()
  if (reason) throw new Error(reason)
  const { extension, ui_digest } = installed
  const started = performance.now()
  const controller = new AbortController()
  const cancel = () => controller.abort()
  signal.addEventListener('abort', cancel, { once: true })
  try {
    signal.throwIfAborted()
    const prefix = '/workflows/extension-assets/' + encodeURIComponent(extension.id) + '/' + ui_digest + '/'
    const resources = await within(Promise.all(extension.assets.map(async asset =>
      [asset.key, await verifiedBytes(prefix + asset.key, asset, controller.signal)] as const,
    )), signal, 15_000, '扩展资源读取')
    signal.throwIfAborted()
    const entries = new Map(resources)
    const entry = entries.get('entry')
    if (!entry || entries.size !== extension.assets.length) throw new Error('缺少唯一的扩展入口')
    const css = entries.get('style')
    const style = css ? DECODER.decode(css) : undefined
    if (!await verify()) throw new Error('界面授权已变化')
    signal.throwIfAborted()
    const verified = performance.now()
    timed('verify', verified - started)
    const mod = await moduleImporter.evaluate(entry, signal) as ExtensionModule
    signal.throwIfAborted()
    if (mod?.apiMajor !== 1 || !mod.views || typeof mod.views !== 'object') throw new Error('扩展接口版本或导出格式不符')
    const ids = [...extension.contributions, ...extension.pages].map(item => item.exportId)
    for (const id of ids) {
      if (id && (!Object.hasOwn(mod.views, id) || typeof mod.views[id] !== 'function')) {
        throw new Error('扩展缺少视图 ' + id)
      }
    }
    timed('load', performance.now() - verified)
    return { module: mod, style }
  } finally {
    cancel()
    signal.removeEventListener('abort', cancel)
  }
}
