import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createHash, webcrypto } from './test-crypto'
import { createMemoryHistory, createRouter } from 'vue-router'
import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { i18n } from '@/platform/i18n'
import * as http from '@/shared/api/http-client'
import ExtensionOutlet from './ExtensionOutlet.vue'
import { moduleImporter } from './module-loader'
import { applyCatalog, extensionStatus, resolveContribution, resolvePage } from './registry'
import { connectExtensions, extensionError, refreshExtensions } from './runtime'
import type { Context, ExtensionCatalog, Snapshot, View, ViewFactory } from './types'

enableAutoUnmount(afterEach)

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (error: Error) => void
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}

const pack = 'fixture.local'
const nodeType = 'fixture.threshold'
const source = 'local test module'
const sha256 = (value: string) => createHash('sha256').update(value).digest('hex')

function catalog(version: number): ExtensionCatalog {
  return {
    generation: version, revision: sha256('catalog-' + version), authorization: sha256('operator'),
    nodes: [{ node_type_id: nodeType, node_pack_id: pack } as ExtensionCatalog['nodes'][number]],
    extensions: {
      [pack]: {
        activation: version, backend_digest: sha256('backend'), ui_digest: sha256('ui-' + version),
        extension: {
          id: pack, format_id: 'amvision.node-pack-ui.v1', version: version + '.0.0', workbenchApi: '>=1.0 <2.0',
          hostCapabilities: ['preview.start', 'tasks.progress'],
          assets: [{ key: 'entry', file: 'index.mjs', mediaType: 'text/javascript', size: source.length, sha256: sha256(source) }],
          contributions: [
            { kind: 'parameterEditor', nodeType, parameter: 'limit', exportId: 'editor' },
            { kind: 'previewReview', nodeType, exportId: 'review' },
          ],
          pages: [{ id: 'diagnostics', title: 'Diagnostics', exportId: 'display', scopes: [], options: {} }],
        },
      },
    },
  }
}

let current: ExtensionCatalog
let disconnect: () => void
let factory: ViewFactory
const contexts: Context[] = []
const roots: HTMLElement[] = []
const binding = () => resolveContribution('parameterEditor', nodeType, 'limit')!

beforeEach(async () => {
  contexts.length = roots.length = 0
  current = catalog(1)
  vi.stubGlobal('crypto', webcrypto)
  vi.stubGlobal('isSecureContext', true)
  vi.spyOn(http, 'apiV2Response').mockImplementation(async path => {
    if (path === '/workflows/extension-catalog') return Response.json(current)
    if (!path.endsWith('/entry')) throw new Error('Unexpected asset: ' + path)
    return new Response(source, { headers: { 'content-type': 'text/javascript' } })
  })
  vi.spyOn(http, 'apiV2Request').mockImplementation(async () => ({ revision: current.revision }))
  const create: ViewFactory = (root, context) => {
    contexts.push(context)
    roots.push(root)
    root.textContent = 'isolated content'
    return factory(root, context)
  }
  vi.spyOn(moduleImporter, 'evaluate').mockResolvedValue({
    apiMajor: 1, views: { editor: create, review: create, display: create },
  })
  disconnect = connectExtensions()
  expect(await refreshExtensions()).toBe(true)
  await import('./workbench-host')
})

afterEach(() => {
  disconnect()
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

async function mountOutlet(create: ViewFactory, page = false, sendValue?: (value: string | number | boolean) => Promise<void>) {
  factory = create
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: {} }] })
  await router.push('/')
  const pinia = createPinia()
  useProjectStore(pinia).$patch({ selectedProjectId: 'project', projects: [{ project_id: 'project' }] })
  useSessionStore(pinia).$patch({
    accessToken: 'session',
    currentUser: { principal_id: 'operator', principal_type: 'user', scopes: ['*'], project_ids: ['project'] },
  })
  const commit = vi.fn().mockResolvedValue({ status: 'ok' })
  const action = vi.fn().mockResolvedValue({ state: 'started' })
  const snapshot = { projectId: 'project', parameters: { limit: 1 }, revision: 1 }
  const wrapper = mount(ExtensionOutlet, {
    attachTo: document.body,
    props: { binding: page ? resolvePage(pack, 'diagnostics')! : sendValue ? resolveContribution('appWidget', nodeType)! : binding(),
      snapshot, commit, action, sendValue },
    slots: { fallback: '<div class="fallback">通用控件</div>' },
    global: { plugins: [pinia, i18n, router] },
  })
  return { wrapper, commit, action, snapshot }
}

async function start(create: ViewFactory, page = false) {
  const { wrapper, commit, action, snapshot } = await mountOutlet(create, page)
  await vi.waitFor(() => {
    expect(wrapper.emitted('error')?.[0]).toBeUndefined()
    expect(contexts.length).toBe(1)
  }, { timeout: 2500 })
  await flushPromises()
  return { wrapper, commit, action, snapshot, context: contexts[0], root: roots[0] }
}

it('limits widget sends to one live authorized app view and revokes its callback on disposal', async () => {
  current = catalog(2)
  const ui = current.extensions[pack].extension
  ui.contributions.push({ kind: 'appWidget', nodeType, exportId: 'display' })
  ui.hostCapabilities.push('widget.send')
  await refreshExtensions()
  const create = () => ({ update() {}, dispose() {} })
  const pending = deferred<void>()
  const send = vi.fn(() => pending.promise)
  const { wrapper } = await mountOutlet(create, false, send)
  await vi.waitFor(() => expect(wrapper.emitted('ready')).toHaveLength(1))
  const submit = contexts[0].host.sendValue!
  const running = submit(0)
  await expect(submit(1)).rejects.toThrow()
  await vi.waitFor(() => expect(send).toHaveBeenCalledExactlyOnceWith(0))
  wrapper.unmount()
  pending.resolve()
  await expect(running).rejects.toThrow()
  await expect(submit(2)).rejects.toThrow()
  const page = await mountOutlet(create, true, send)
  await vi.waitFor(() => expect(page.wrapper.emitted('ready')).toHaveLength(1))
  expect(contexts.at(-1)!.host.sendValue).toBeUndefined()
  expect(contexts.at(-1)!.capabilities).not.toContain('widget.send')
  expect(send).toHaveBeenCalledTimes(1)
})

it('cancels the asset request on close without emitting an error or poisoning a later mount', async () => {
  const slow = deferred<Response>()
  const read = vi.mocked(http.apiV2Response).mockReturnValueOnce(slow.promise)
  const { wrapper } = await mountOutlet(() => ({ update() {}, dispose() {} }))
  const signal = read.mock.calls.at(-1)![1]!.signal!
  wrapper.unmount()
  expect(signal.aborted).toBe(true)
  slow.reject(new Error('late response'))
  await flushPromises()
  expect(moduleImporter.evaluate).not.toHaveBeenCalled()
  expect(extensionStatus.value[pack].state).toBe('idle')
  expect(wrapper.emitted('error')).toBeUndefined()
  const fresh = await start(() => ({ update() {}, dispose() {} }))
  expect(fresh.wrapper.emitted('ready')).toHaveLength(1)
})

it('keeps the shared download while another view of the same pack is mounted', async () => {
  const slow = deferred<Response>()
  const read = vi.mocked(http.apiV2Response).mockReturnValueOnce(slow.promise)
  const first = await mountOutlet(() => ({ update() {}, dispose() {} }))
  const signal = read.mock.calls.at(-1)![1]!.signal!
  const second = await mountOutlet(() => ({ update() {}, dispose() {} }), true)
  first.wrapper.unmount()
  expect(signal.aborted).toBe(false)
  slow.resolve(new Response(source, { headers: { 'content-type': 'text/javascript' } }))
  await vi.waitFor(() => expect(second.wrapper.emitted('ready')).toHaveLength(1))
  expect(first.wrapper.emitted('error')).toBeUndefined()
  expect(first.wrapper.emitted('ready')).toBeUndefined()
  expect(contexts.map(ctx => ctx.kind)).toEqual(['page'])
  expect(moduleImporter.evaluate).toHaveBeenCalledOnce()
})

it('mounts a verified export in a ShadowRoot and limits host writes to the ready, authorized view', async () => {
  const dispose = vi.fn()
  const update = vi.fn()
  const { wrapper, commit, action, snapshot, context, root } = await start(async (_, ctx) => {
    expect(await ctx.host.commit('old', {})).toEqual({ status: 'readonly' })
    await expect(ctx.host.action('preview.start')).rejects.toThrow()
    return { update, dispose }
  })
  expect(wrapper.emitted('ready')).toHaveLength(1)
  expect(root.getRootNode()).toBeInstanceOf(ShadowRoot)
  expect(root.isConnected).toBe(true)
  expect(wrapper.text()).not.toContain('isolated content')
  expect(update).toHaveBeenCalledWith(snapshot)
  expect(context.snapshot.parameters).not.toBe(snapshot.parameters)
  expect(Object.isFrozen(context.snapshot.parameters)).toBe(true)
  expect(Object.isFrozen(context.host)).toBe(true)
  expect(Object.isFrozen(context.capabilities)).toBe(true)
  context.host.setDirty(true)
  expect(wrapper.emitted('dirty')).toBeUndefined()
  const patch = { set: { limit: 4 } }
  const saved = context.host.commit('revision-1', patch)
  patch.set.limit = 8
  expect(await saved).toEqual({ status: 'ok' })
  expect(commit).toHaveBeenCalledExactlyOnceWith('revision-1', { set: { limit: 4 } })
  await expect(context.host.action('preview.cancel')).rejects.toThrow()
  const payload = { value: 1 }
  const started = context.host.action('preview.start', payload)
  payload.value = 2
  expect(await started).toEqual({ state: 'started' })
  expect(action).toHaveBeenCalledExactlyOnceWith('preview.start', { value: 1 })
  wrapper.unmount()
  expect(context.signal.aborted).toBe(true)
  expect(root.isConnected).toBe(false)
  await flushPromises()
  expect(dispose).toHaveBeenCalledOnce()
  expect(await context.host.commit('revision-2', {})).toEqual({ status: 'readonly' })
})

it('removes preview actions from independent pages and ignores dirty events after revocation', async () => {
  const { wrapper, context, action } = await start(() => ({ update() {}, dispose() {} }), true)
  expect(context.capabilities).toEqual(['tasks.progress'])
  await expect(context.host.action('preview.start')).rejects.toThrow()
  expect(action).not.toHaveBeenCalled()
  context.host.setDirty(true)
  applyCatalog(null)
  context.host.setDirty(false)
  expect(wrapper.emitted('dirty')).toEqual([[true]])
})

it('coalesces snapshots while an update is pending and renders the fallback after a failed update', async () => {
  const pending = deferred<void>()
  const seen: unknown[] = []
  const dispose = vi.fn()
  const { wrapper, root, context } = await start(() => ({
    dispose,
    update(input: Snapshot) {
      seen.push(input.revision)
      if (input.revision === 2) return pending.promise
      if (input.revision === 5) throw new Error('bad update')
    },
  }))
  for (const revision of [2, 3, 4]) await wrapper.setProps({ snapshot: { revision } })
  expect(seen).toEqual([1, 2])
  pending.resolve()
  await flushPromises()
  expect(seen).toEqual([1, 2, 4])
  await wrapper.setProps({ snapshot: { revision: 5 } })
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toContain('bad update')
  expect(wrapper.get('.fallback').text()).toBe('通用控件')
  expect(extensionStatus.value[pack]).toMatchObject({ stage: 'update', state: 'error' })
  expect(context.signal.aborted).toBe(true)
  expect(root.isConnected).toBe(false)
  expect(dispose).toHaveBeenCalledOnce()
})

it('rejects a commit awaiting verification across an upgrade and ignores the previous late update', async () => {
  const late = deferred<void>()
  const dispose = vi.fn()
  const { wrapper, commit, context, root } = await start(() => ({
    update: data => data.revision === 2 ? late.promise : undefined, dispose,
  }))
  await wrapper.setProps({ snapshot: { revision: 2 } })
  const check = deferred<{ revision: string }>()
  vi.mocked(http.apiV2Request).mockReturnValueOnce(check.promise)
  const write = context.host.commit('revision-2', { set: { limit: 42 } })
  current = catalog(2)
  applyCatalog(current)
  expect(context.signal.aborted).toBe(true)
  expect(root.isConnected).toBe(false)
  check.resolve({ revision: current.revision })
  expect(await write).toEqual({ status: 'conflict' })
  expect(await context.host.commit('stale', {})).toEqual({ status: 'readonly' })
  expect(commit).not.toHaveBeenCalled()
  factory = () => ({ update() {}, dispose() {} })
  await wrapper.setProps({ binding: binding(), snapshot: { revision: 3 } })
  await vi.waitFor(() => expect(wrapper.emitted('ready')).toHaveLength(2))
  late.reject(new Error('late failure'))
  await flushPromises()
  expect(dispose).toHaveBeenCalledOnce()
  expect(roots[1].isConnected).toBe(true)
  expect(wrapper.emitted('error')).toBeUndefined()
  expect(extensionStatus.value[pack].state).toBe('ready')
})

it('disposes a late factory once after a mount timeout without attaching or updating it', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  const pending = deferred<View>()
  const { wrapper, context, root } = await start(() => pending.promise)
  await vi.advanceTimersByTimeAsync(10_001)
  expect(wrapper.get('[role="alert"]').text()).toContain('扩展挂载超时')
  expect(wrapper.find('.fallback').exists()).toBe(true)
  expect(context.signal.aborted).toBe(true)
  expect(root.isConnected).toBe(false)
  const view = { update: vi.fn(), dispose: vi.fn() }
  pending.resolve(view)
  await flushPromises()
  expect(view.dispose).toHaveBeenCalledOnce()
  expect(view.update).not.toHaveBeenCalled()
  expect(wrapper.emitted('ready')).toBeUndefined()
})

it('removes writes and DOM before an unresponsive dispose finishes', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  const cleanup = deferred<void>()
  const { wrapper, root, context } = await start(() => ({ update() {}, dispose: () => cleanup.promise }))
  wrapper.unmount()
  expect(root.isConnected).toBe(false)
  expect(context.signal.aborted).toBe(true)
  await vi.advanceTimersByTimeAsync(2501)
  expect(extensionStatus.value[pack]).toMatchObject({ state: 'error', stage: 'dispose' })
  cleanup.resolve()
  await flushPromises()
  expect(extensionStatus.value[pack].state).toBe('error')
})

it('stops all host callbacks and releases the view synchronously on loss of connectivity', async () => {
  const dispose = vi.fn()
  const { context, root, commit, action } = await start(() => ({ update() {}, dispose }))
  window.dispatchEvent(new Event('offline'))
  expect(extensionError.value).toContain('无法确认')
  expect(context.signal.aborted).toBe(true)
  expect(root.isConnected).toBe(false)
  expect(await context.host.commit('stale', {})).toEqual({ status: 'readonly' })
  await expect(context.host.action('preview.start')).rejects.toThrow()
  expect(action).not.toHaveBeenCalled()
  expect(commit).not.toHaveBeenCalled()
  await flushPromises()
  expect(dispose).toHaveBeenCalledOnce()
})

it('does not deliver an already dispatched host operation result to a revoked view', async () => {
  const { context, commit, action } = await start(() => ({ update() {}, dispose() {} }))
  const saved = deferred<unknown>()
  const started = deferred<unknown>()
  commit.mockReturnValueOnce(saved.promise)
  action.mockReturnValueOnce(started.promise)
  const write = context.host.commit('current', { set: { limit: 2 } })
  const run = context.host.action('preview.start')
  await flushPromises()
  expect(commit).toHaveBeenCalledOnce()
  expect(action).toHaveBeenCalledOnce()
  applyCatalog(null)
  const revoked = expect(run).rejects.toThrow()
  saved.resolve({ status: 'ok', privateResult: 'old project' })
  started.resolve({ state: 'started', privateResult: 'old project' })
  await revoked
  expect(await write).toEqual({ status: 'conflict' })
})
