import { computed, ref, shallowRef } from 'vue'
import { loadModule, unsupportedReason, type LoadedModule } from './module-loader'
import type {
  ContributionKind, ExtensionBinding, ExtensionCatalog, ExtensionPageView, ExtensionStatus, InstalledExtension,
} from './types'

/** 目录元数据和装载状态分离，读菜单不会下载或执行包代码。 */
export const extensionCatalog = shallowRef<ExtensionCatalog | null>(null)
export const extensionStatus = shallowRef<Record<string, ExtensionStatus>>({})
export const extensionRevision = ref(0)
export const extensionError = ref('')

const ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/
const SHA = /^[0-9a-f]{64}$/
const KINDS = new Set(['parameterEditor', 'inspector', 'previewReview', 'previewDisplay', 'resultView', 'appWidget'])
const entries = new Map<string, Activation>()
let serial = 0

// 短时断网时只保留已通过校验的模块工厂，绝不保留挂载、DOM、操作上下文或使用许可。
// 避免频繁掉线为同一脚本反复生成 Blob URL 而积累浏览器的 ESM 记录。
const suspended = new Map<string, {
  authorization: string
  pack: InstalledExtension
  module: LoadedModule
}>()

interface ModuleRequest {
  controller: AbortController
  task: Promise<LoadedModule>
  waiters: number
  settled: boolean
}

interface Activation {
  pack: InstalledExtension
  bindings: Map<string, ExtensionBinding>
  controller: AbortController
  pending?: ModuleRequest
  loaded?: LoadedModule
}

function slot(...names: (string | undefined)[]) {
  return JSON.stringify(names)
}

function activate(packId: string, pack: InstalledExtension, owners: Map<string, string | null>): Activation {
  const { extension, backend_digest, ui_digest, activation } = pack
  if (!ID.test(packId) || packId !== extension.id || extension.format_id !== 'amvision.node-pack-ui.v1'
    || !SHA.test(ui_digest) || !SHA.test(backend_digest) || !Number.isSafeInteger(activation) || activation < 0
    || !Array.isArray(extension.assets) || !Array.isArray(extension.hostCapabilities)
    || !Array.isArray(extension.contributions) || !Array.isArray(extension.pages)
    || extension.assets.some(asset => asset.key !== 'entry' && asset.key !== 'style')) {
    throw new Error('无效的工作台扩展声明')
  }
  const bindings = new Map<string, ExtensionBinding>()
  const identity = { packId, uiDigest: ui_digest, backendDigest: backend_digest }
  const instance = ++serial
  const register = (name: string, binding: Omit<ExtensionBinding, 'key'>) => {
    if (bindings.has(name)) throw new Error('界面挂载点重复')
    bindings.set(name, Object.freeze({ ...binding, key: instance + ':' + name }))
  }
  for (const item of extension.contributions) {
    const { kind, nodeType, parameter, exportId } = item
    if (owners.get(nodeType) !== packId || !KINDS.has(kind) || !ID.test(exportId)
      || (kind === 'parameterEditor' ? !parameter || !ID.test(parameter) : parameter !== undefined)) {
      throw new Error('节点或参数归属与扩展目录不一致')
    }
    register(slot(kind, nodeType, parameter), { ...identity, kind, nodeType, parameter, exportId })
  }
  for (const page of extension.pages) {
    if (!ID.test(page.id) || !page.title || !Array.isArray(page.scopes)
      || [page.exportId, page.open, page.panel].filter(Boolean).length !== 1
      || (page.exportId && !ID.test(page.exportId))
      || (page.open && !extension.hostCapabilities.includes(page.open))
      || (page.panel && !extension.hostCapabilities.includes(page.panel))) {
      throw new Error('扩展页面声明无效')
    }
    register(slot('page', packId, page.id), {
      ...identity, kind: 'page', pageId: page.id, page, exportId: page.exportId ?? '',
    })
  }
  if (extension.maintenance && owners.get(extension.maintenance.nodeType) !== packId) {
    throw new Error('设备维护入口与节点归属不匹配')
  }
  return { pack, controller: new AbortController(), bindings }
}

function initial(pack: InstalledExtension): ExtensionStatus {
  const reason = pack.extension.assets.length ? unsupportedReason() : ''
  return { state: reason ? 'blocked' : 'idle', message: reason, elapsedMs: 0 }
}

/** 先撤销旧句柄再发布新目录，同一身份的无关视图始终保持原实例。 */
export function applyCatalog(next: ExtensionCatalog | null, retryId?: string, transient = false) {
  const previous = extensionCatalog.value
  if (next && (!Number.isSafeInteger(next.generation) || next.generation < 0 || !SHA.test(next.revision)
    || !SHA.test(next.authorization) || !Array.isArray(next.nodes) || !next.extensions || Array.isArray(next.extensions))) {
    throw new Error('扩展目录格式无效')
  }
  const owners = new Map<string, string | null>()
  for (const node of next?.nodes ?? []) {
    owners.set(node.node_type_id, owners.has(node.node_type_id) ? null : node.node_pack_id ?? null)
  }
  const updates: Record<string, ExtensionStatus> = Object.create(null)
  const accepted: Record<string, InstalledExtension> = Object.create(null)
  let changed = !next !== !previous || next?.authorization !== previous?.authorization
  for (const [id, active] of entries) {
    const replacement = next?.extensions[id]
    const old = active.pack
    if (old.extension.contributions.every(item => owners.get(item.nodeType) === id)
      && (!old.extension.maintenance || owners.get(old.extension.maintenance.nodeType) === id)
      && id !== retryId && next?.authorization === previous?.authorization
      && replacement?.activation === old.activation && replacement.ui_digest === old.ui_digest
      && replacement.backend_digest === old.backend_digest
      && JSON.stringify(replacement.extension) === JSON.stringify(old.extension)) {
      updates[id] = extensionStatus.value[id]
      accepted[id] = old
      continue
    }
    changed = true
    // 重连后尚未重新打开视图时状态仍是 idle，此时已验证的模块仍可暂存。
    const state = extensionStatus.value[id]?.state
    if (!next && transient && active.loaded && previous && (state === 'ready' || state === 'idle')) {
      suspended.set(id, { authorization: previous.authorization, pack: old, module: active.loaded })
    }
    entries.delete(id)
    active.controller.abort()
  }
  for (const [id, pack] of Object.entries(next?.extensions ?? {})) {
    if (entries.has(id)) continue
    try {
      const active = activate(id, pack, owners)
      updates[id] = initial(pack)
      const cached = suspended.get(id)
      if (cached && next?.authorization === cached.authorization && cached.pack.activation === pack.activation
        && cached.pack.backend_digest === pack.backend_digest && cached.pack.ui_digest === pack.ui_digest
        && JSON.stringify(cached.pack.extension) === JSON.stringify(pack.extension)) {
        active.loaded = cached.module
      }
      accepted[id] = pack
      entries.set(id, active)
      changed = true
    } catch {
      updates[id] = { state: 'blocked', message: '扩展声明或节点归属不匹配', elapsedMs: 0 }
    }
  }
  if (next || !transient) suspended.clear()
  if (!changed && next?.nodes !== previous?.nodes) {
    changed = JSON.stringify(next?.nodes) !== JSON.stringify(previous?.nodes)
  }
  extensionStatus.value = updates
  extensionCatalog.value = next ? { ...next, extensions: accepted } : null
  if (changed) extensionRevision.value++
}

const bindings = computed(() => {
  // 只在目录或授权变更时重建索引，画布逐节点查找为常数时间。
  void extensionRevision.value
  const index = new Map<string, ExtensionBinding>()
  for (const active of entries.values()) for (const [key, binding] of active.bindings) index.set(key, binding)
  return index
})
export const extensionPages = computed<ExtensionPageView[]>(() =>
  [...bindings.value.values()].flatMap(({ packId, page }) => page
    ? [{ packId, id: page.id, title: page.title, group: page.group, scopes: page.scopes }] : []))

export function resolvePage(packId: string, pageId: string) {
  return bindings.value.get(slot('page', packId, pageId)) ?? null
}

export function resolveContribution(kind: ContributionKind, nodeType: string, parameter?: string) {
  return bindings.value.get(slot(kind, nodeType, parameter)) ?? null
}

export function getActivation(binding: ExtensionBinding) {
  const active = entries.get(binding.packId)
  const name = binding.kind === 'page'
    ? slot('page', binding.packId, binding.pageId)
    : slot(binding.kind, binding.nodeType, binding.parameter)
  if (!active || active.bindings.get(name) !== binding || active.controller.signal.aborted) return null
  return active
}

export function recordStage(
  binding: ExtensionBinding, stage: NonNullable<ExtensionStatus['stage']>, elapsedMs: number, message = '',
) {
  if (!getActivation(binding)) return
  const id = binding.packId
  const old = extensionStatus.value[id]
  if (!message && old.state === 'error') return
  // 实时显示不触发每帧 Pinia/Vue 状态写入。每次挂载只记录首次成功和后续异常。
  if (!message && stage === 'update' && old.timings?.update != null) return
  const timings = { ...old.timings, [stage]: Math.round(elapsedMs) }
  extensionStatus.value = {
    ...extensionStatus.value, [id]: {
      state: message ? 'error' : stage === 'verify' ? 'loading' : 'ready',
      message, stage, timings, elapsedMs: (timings.verify ?? 0) + (timings.load ?? 0) + (timings.mount ?? 0),
    },
  }
}

function requestModule(active: Activation, binding: ExtensionBinding, verify: () => Promise<boolean>): ModuleRequest {
  const { packId } = binding
  extensionStatus.value = {
    ...extensionStatus.value, [packId]: { state: 'loading', message: '', elapsedMs: 0 },
  }
  const start = performance.now()
  const controller = new AbortController()
  const signal = AbortSignal.any([active.controller.signal, controller.signal])
  const task = loadModule(active.pack, signal, verify, (stage, ms) => {
    if (!signal.aborted) recordStage(binding, stage, ms)
  })
    .then(result => {
      request.settled = true
      signal.throwIfAborted()
      if (getActivation(binding)) active.loaded = result
      return result
    }, error => {
      request.settled = true
      if (!signal.aborted) {
        recordStage(binding, 'load', performance.now() - start, error instanceof Error ? error.message : '扩展装载失败')
      }
      throw error
    })
  const request: ModuleRequest = { controller, task, waiters: 0, settled: false }
  return request
}

/** 同一生效组合只并发读取一次。失败保持到用户明确重试，避免异常时不停求值。 */
export function ensureModule(
  binding: ExtensionBinding, verify: () => Promise<boolean>, waiter?: AbortSignal,
): Promise<LoadedModule> {
  const active = getActivation(binding)
  if (!active) return Promise.reject(new Error('界面已撤销'))
  if (waiter?.aborted) return Promise.reject(waiter.reason)
  if (!active.pending && active.loaded) {
    recordStage(binding, 'load', 0)
    return Promise.resolve(active.loaded)
  }
  const request = active.pending ??= requestModule(active, binding, verify)
  if (request.settled) return request.task
  // 管理页的显式重试不属于某个视图，和同包的其他挂载点一样保留共享装载。
  request.waiters++
  if (!waiter) return request.task
  return new Promise((resolve, reject) => {
    const cancel = () => {
      if (--request.waiters === 0 && !request.settled && active.pending === request) {
        active.pending = undefined
        request.controller.abort()
        if (getActivation(binding)) {
          extensionStatus.value = { ...extensionStatus.value, [binding.packId]: initial(active.pack) }
        }
      }
      reject(waiter.reason)
    }
    waiter.addEventListener('abort', cancel, { once: true })
    request.task.then(
      value => { waiter.removeEventListener('abort', cancel); resolve(value) },
      error => { waiter.removeEventListener('abort', cancel); reject(error) },
    )
    if (waiter.aborted) cancel()
  })
}

export function firstScriptBinding(id: string) {
  return [...(entries.get(id)?.bindings.values() ?? [])].find(binding => binding.exportId)
}
