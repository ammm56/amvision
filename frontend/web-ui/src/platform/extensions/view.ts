/** 单个挂载点的生命周期。视图只能通过当前挂载生成的函数写回，不能取得 Vue 和 Pinia 实例。 */
import { toRaw, type AppContext } from 'vue'
import type { Router } from 'vue-router'
import type { Pinia } from 'pinia'
import { declaredPage } from './declared-page'
import { within } from './module-loader'
import { draftSlot } from './drafts'
import { ensureModule, extensionCatalog, getActivation, recordStage } from './registry'
import { verifyBinding } from './runtime'
import type { CommitResult, Context, PreviewResult, ExtensionBinding, Host, Snapshot, View, ViewPatch } from './types'

interface ViewOptions {
  container: HTMLElement
  binding: ExtensionBinding
  router: Router
  pinia: Pinia
  appContext: AppContext
  projectId: string
  cloudViewer?: Host['mountCloudPreview']
  commit?: (expected: string, patch: ViewPatch) => CommitResult | Promise<CommitResult>
  sendValue?: Host['sendValue']
  action?: (name: string, payload: unknown) => PreviewResult | Promise<PreviewResult>
  ready: () => void
  error: (message: string) => void
  dirty: (value: boolean) => void
}

/** 仅复制字段快照。拒绝代理以外的类实例、设备句柄、大图字节和循环引用。 */
export function copyData<T>(value: T): T {
  let keys = 0
  const visit = (input: unknown, depth: number): unknown => {
    if (depth > 48 || ++keys > 65_536) throw new Error('扩展快照超出允许范围')
    if (input == null || ['string', 'boolean'].includes(typeof input) || Number.isFinite(input)) return input
    const raw = toRaw(input)
    if (Array.isArray(raw)) return Object.freeze(raw.map(item => visit(item, depth + 1)))
    if (raw && typeof raw === 'object' && [Object.prototype, null].includes(Object.getPrototypeOf(raw))) {
      return Object.freeze(Object.fromEntries(Object.entries(raw).map(([k, v]) => [k, visit(v, depth + 1)])))
    }
    throw new Error('扩展只接受普通数据')
  }
  return visit(value, 0) as T
}

function snapshot(value: object): Snapshot {
  if (Array.isArray(value) || !value) throw new Error('缺少扩展视图快照')
  return copyData(value) as Snapshot
}

function message(error: unknown) {
  return (error instanceof Error ? error.message : '扩展界面异常').slice(0, 240)
}

function createStyle(shadow: ShadowRoot, text?: string) {
  if (!text) return
  const sheet = new CSSStyleSheet()
  sheet.replaceSync(text)
  shadow.adoptedStyleSheets = [sheet]
}

export function mountExtension(options: ViewOptions, initial: object) {
  const { binding, container, projectId } = options
  const activation = getActivation(binding)
  const draft = draftSlot(binding, projectId, initial, extensionCatalog.value?.authorization)
  const lifetime = new AbortController()
  const { signal } = lifetime
  const shell = document.createElement('div')
  const shadow = shell.attachShadow({ mode: 'open' })
  const root = document.createElement('div')
  shadow.append(root)
  container.replaceChildren(shell)
  let view: View | undefined
  let updating = false
  let ready = false
  let queued: object | undefined = initial
  const active = () => !signal.aborted && Boolean(getActivation(binding))
  const guard = async () => active() && await verifyBinding(binding) && active()

  function release(handle: View) {
    const start = performance.now()
    // 先切断写回再清理。即便包的清理函数超时或抛错，宿主也已回收 DOM 和业务面板。
    const done = Promise.resolve().then(() => handle.dispose())
    void within(done, new AbortController().signal, 2500, '扩展清理')
      .then(() => recordStage(binding, 'dispose', performance.now() - start))
      .catch(() => recordStage(binding, 'dispose', performance.now() - start, '扩展清理失败，请保存草稿后刷新受影响的页面'))
  }
  function dispose(preserve = false) {
    if (signal.aborted) return
    lifetime.abort()
    if (!preserve) draft.drop()
    activation?.controller.signal.removeEventListener('abort', revoked)
    queued = undefined
    shell.remove()
    if (view) release(view)
    view = undefined
  }
  const revoked = () => dispose(true)
  activation?.controller.signal.addEventListener('abort', revoked, { once: true })
  function fail(error: unknown, stage: 'mount' | 'update', elapsed: number) {
    if (signal.aborted) return
    const detail = message(error)
    recordStage(binding, stage, elapsed, detail)
    dispose(true)
    options.error(detail)
  }

  async function update() {
    if (!view || updating || signal.aborted) return
    updating = true
    let start = performance.now()
    try {
      while (queued && active()) {
        start = performance.now()
        const next = snapshot(queued)
        queued = undefined
        await within(Promise.resolve(view.update(next)), signal, 6000, '扩展更新')
        if (!active()) return
        recordStage(binding, 'update', performance.now() - start)
        if (!ready) {
          ready = true
          options.ready()
        }
      }
    } catch (error) {
      fail(error, 'update', performance.now() - start)
    } finally {
      updating = false
    }
  }

  async function mount() {
    let start = performance.now()
    try {
      if (!activation || !projectId) throw new Error('请选择可访问的项目后再使用扩展')
      const [loaded, { createWorkbenchHost }] = await Promise.all([
        binding.exportId ? ensureModule(binding, () => verifyBinding(binding), signal) : undefined,
        within(import('./workbench-host'), signal, 10_000, '工作台能力载入'),
      ])
      if (!await guard()) throw new Error('界面授权已变化，请重新打开')
      start = performance.now()
      const manifest = activation.pack.extension
      const preview = (binding.kind === 'parameterEditor' || binding.kind === 'inspector')
        && manifest.contributions.some(c => c.kind === 'previewReview' && c.nodeType === binding.nodeType)
      const send = binding.kind === 'appWidget' ? options.sendValue : undefined
      const capabilities = Object.freeze(manifest.hostCapabilities.filter(name =>
        name === 'widget.send' ? Boolean(send) : !name.startsWith('preview.') || preview))
      createStyle(shadow, loaded?.style)
      const workbench = createWorkbenchHost({
        root, signal, projectId, appContext: options.appContext, pinia: options.pinia, router: options.router,
        capabilities, guard,
      })
      const host: Host = {
        ...workbench,
        readDraft: schema => active() ? copyData(draft.read(schema)) : null,
        writeDraft: (schema, value) => active() && draft.write(schema, copyData(value)),
        async commit(expected, patch) {
          if (!ready || !options.commit || !active()) return { status: 'readonly' }
          const changes = copyData(patch)
          if (!await guard()) return { status: 'conflict' }
          const result = await options.commit(expected, changes)
          return active() ? copyData(result) : { status: 'conflict' }
        },
        async action(name, payload) {
          if (!ready || !options.action || !active() || !capabilities.includes(name)) {
            throw new Error('当前界面未声明此操作')
          }
          const data = copyData(payload)
          if (!await guard()) throw new Error('界面已撤销')
          const result = await options.action(name, data)
          if (!active()) throw new Error('界面已撤销')
          return copyData(result)
        },
        setDirty(value) {
          if (binding.kind === 'page' && active()) options.dirty(value === true)
        },
      }
      if (send && capabilities.includes('widget.send')) {
        let sending = false
        host.sendValue = async value => {
          if (!ready || !active() || sending) throw new Error('现场控件未就绪或正在执行')
          sending = true
          try {
            if (!await guard()) throw new Error('界面已撤销')
            await send(value)
            if (!active()) throw new Error('界面已撤销')
          } finally {
            sending = false
          }
        }
      }
      if (options.cloudViewer && (binding.kind === 'parameterEditor' || binding.kind === 'inspector')) {
        const mount = options.cloudViewer
        host.mountCloudPreview = (slot, id, event) => {
          if (!active() || !root.contains(slot) || !(slot instanceof HTMLElement)) throw Error('无效的三维视图位置')
          const panel = mount(slot, id, (name, data) => { if (active()) event(name, copyData(data)) })
          let disposed = false
          function dispose() {
            if (disposed) return
            disposed = true
            signal.removeEventListener('abort', dispose)
            panel.dispose()
          }
          signal.addEventListener('abort', dispose, { once: true })
          return { dispose, update(data) {
            if (!active() || !root.contains(slot)) dispose()
            if (!disposed) panel.update(copyData(data))
          } }
        }
      }
      const ctx: Context = Object.freeze({
        packId: binding.packId, exportId: binding.exportId, projectId, kind: binding.kind, signal,
        capabilities, snapshot: snapshot(queued!), host: Object.freeze(host),
      })
      const pending = Promise.resolve(loaded
        ? loaded.module.views[binding.exportId](root, ctx)
        : declaredPage(root, ctx, binding))
      // 已超时的异步工厂仍可能返回带计时器或订阅的句柄。
      await within(pending.then(mounted => {
        if (typeof mounted?.dispose !== 'function') throw new Error('扩展缺少清理函数')
        if (!active()) release(mounted)
        else view = mounted
      }), signal, 10_000, '扩展挂载')
      if (!active()) return
      if (!view || typeof view.update !== 'function') throw new Error('扩展缺少更新函数')
      recordStage(binding, 'mount', performance.now() - start)
      await update()
    } catch (error) {
      fail(error, 'mount', performance.now() - start)
    }
  }

  void mount()
  return {
    dispose,
    update(input: object) {
      if (signal.aborted) return
      // 长时间预览只保留最新待绘制帧，用户提交与复核走独立调用。
      queued = input
      void update()
    },
  }
}
