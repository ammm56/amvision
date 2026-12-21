/** 工作台唯一的授权目录。跨标签页通知只触发重读，不接受通知携带的模块或权限。 */
import { clearDrafts } from './drafts'
import { within } from './module-loader'
import { apiV2Request, apiV2Response } from '@/shared/api/http-client'
import {
  applyCatalog, ensureModule, extensionCatalog, extensionError, firstScriptBinding, getActivation,
} from './registry'
import type { ExtensionBinding, ExtensionCatalog } from './types'

export {
  extensionCatalog, extensionError, extensionPages, extensionRevision, extensionStatus, resolveContribution, resolvePage,
} from './registry'
export type { ExtensionBinding, ExtensionCatalog, ExtensionPageView, ExtensionStatus } from './types'

const NOTICE = 'amvar.extensions.changed.v1'
const SECONDS = 1000
let scope: AbortController | null = null
let channel: BroadcastChannel | undefined
let refreshing: { controller: AbortController; task: Promise<boolean> } | undefined
let tag = ''
let lastVerified = 0

function revoke(message = '') {
  const pending = refreshing
  refreshing = undefined
  pending?.controller.abort()
  tag = ''
  lastVerified = 0
  extensionError.value = message
  applyCatalog(null, undefined, message === OFFLINE)
}

const OFFLINE = '无法确认扩展的当前版本或授权，已暂停扩展。连接恢复后将重新检查。'

function notify() {
  try {
    if (channel) channel.postMessage('changed')
    else localStorage.setItem(NOTICE, String(Date.now()))
  } catch {
    // 浏览器禁止跨页通信时仍有轮询和每次操作前核对。
  }
}

async function readCatalog(signal: AbortSignal): Promise<boolean> {
  const response = await apiV2Response('/workflows/extension-catalog', {
    signal, cache: 'no-store', acceptStatus: [304], retryTransientRead: false,
    headers: tag && extensionCatalog.value ? { 'If-None-Match': tag } : {},
  })
  if (signal.aborted) return false
  const nextTag = response.headers.get('ETag') ?? ''
  if (response.status === 304) {
    if (!tag || tag !== nextTag || !extensionCatalog.value) throw new Error('无法复用未验证的扩展目录')
  } else {
    const payload = await response.json() as ExtensionCatalog
    if (signal.aborted) return false
    if (extensionCatalog.value && extensionCatalog.value.authorization !== payload.authorization) clearDrafts()
    applyCatalog(payload)
    tag = nextTag
  }
  extensionError.value = ''
  lastVerified = performance.now()
  return true
}

async function fetchCatalog(controller: AbortController): Promise<boolean> {
  const { signal } = controller
  try {
    // 某些响应读取或身份续期不响应 AbortSignal。独立限制等待，迟到结果由 signal 拒绝。
    return await within(readCatalog(signal), signal, 15 * SECONDS, '扩展目录读取')
  } catch {
    if (refreshing?.controller === controller) revoke(OFFLINE)
    return false
  } finally {
    if (refreshing?.controller === controller) refreshing = undefined
  }
}

function refresh(replace = false): Promise<boolean> {
  if (!scope || scope.signal.aborted) return Promise.resolve(false)
  if (refreshing && !replace) return refreshing.task
  refreshing?.controller.abort()
  const controller = new AbortController()
  const task = fetchCatalog(controller)
  refreshing = { controller, task }
  return task
}

export function refreshExtensions(options: { broadcast?: boolean } = {}) {
  if (options.broadcast) notify()
  return refresh(Boolean(options.broadcast))
}

/** 只读指针而不反复散列整个安装库，写操作始终使用本次调用之后取得的验证结果。 */
async function checkRevision(): Promise<boolean> {
  const current = scope
  if (!current || current.signal.aborted) return false
  const baseline = extensionCatalog.value
  if (!baseline) return refresh()
  try {
    const result = await apiV2Request<{ revision: string }>('/workflows/extension-revision', {
      cache: 'no-store', signal: AbortSignal.any([current.signal, AbortSignal.timeout(5000)]), retryTransientRead: false,
    })
    if (current !== scope) return false
    if (result.revision !== extensionCatalog.value?.revision) {
      if (!await refresh() || current !== scope) return false
      return result.revision === extensionCatalog.value?.revision
    }
    return true
  } catch {
    if (scope === current && baseline === extensionCatalog.value) revoke(OFFLINE)
    return false
  }
}

/** 合并同一轮尚未发出的复核。请求开始后的写操作必须再读，不能复用在途的旧结论。 */
let scheduled: { owner: AbortController; task: Promise<boolean> } | null = null

function verifyCurrent() {
  const owner = scope
  if (!owner || owner.signal.aborted) return Promise.resolve(false)
  if (scheduled?.owner === owner) return scheduled.task
  const task = Promise.resolve().then(() => {
    if (scheduled?.owner === owner) scheduled = null
    return scope === owner && checkRevision()
  })
  scheduled = { owner, task }
  return task
}

export async function verifyBinding(binding: ExtensionBinding) {
  return Boolean(getActivation(binding) && await verifyCurrent() && getActivation(binding))
}

export async function retryExtension(packId: string): Promise<boolean> {
  if (!await refresh(true)) return false
  const catalog = extensionCatalog.value
  if (!catalog?.extensions[packId]) return false
  applyCatalog(catalog, packId)
  const binding = firstScriptBinding(packId)
  if (!binding) return true
  try {
    await ensureModule(binding, () => verifyBinding(binding))
    return Boolean(getActivation(binding))
  } catch {
    return false
  }
}

/** 登录、项目和权限边界。停止时同步切断所有回调，页面重新可见或联网时核对服务端。 */
export function connectExtensions(): () => void {
  scope?.abort()
  revoke()
  const owner = new AbortController()
  scope = owner
  const { signal } = owner
  const synchronize = () => { void refresh(true) }
  function receive(event: StorageEvent) {
    if (event.key === NOTICE) synchronize()
  }
  const visibility = () => {
    if (document.visibilityState === 'visible') void checkRevision()
  }
  if (typeof BroadcastChannel !== 'undefined') {
    try {
      channel = new BroadcastChannel(NOTICE)
      channel.onmessage = synchronize
    } catch { /* 受限浏览器使用 storage 事件 */ }
  }
  window.addEventListener('storage', receive, { signal })
  document.addEventListener('visibilitychange', visibility, { signal })
  window.addEventListener('online', synchronize, { signal })
  window.addEventListener('offline', () => revoke(OFFLINE), { signal })
  window.addEventListener('pageshow', visibility, { signal })
  window.addEventListener('pagehide', () => revoke(), { signal })
  let timer: ReturnType<typeof setTimeout>
  let failures = 0
  const poll = async () => {
    const ok = performance.now() - lastVerified > 120 * SECONDS || !extensionCatalog.value
      ? await refresh() : await checkRevision()
    if (signal.aborted) return
    failures = ok ? 0 : Math.min(5, failures + 1)
    const wait = ok ? (document.hidden ? 30 : 10) : Math.min(30, 2 ** failures)
    timer = setTimeout(poll, wait * SECONDS)
  }
  signal.addEventListener('abort', () => {
    clearTimeout(timer)
    channel?.close()
    channel = undefined
    if (scope === owner) {
      scope = null
      clearDrafts()
      revoke()
    }
  }, { once: true })
  void poll()
  return () => owner.abort()
}
