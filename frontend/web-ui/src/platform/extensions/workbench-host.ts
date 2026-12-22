import type { Pinia } from 'pinia'
import { panelContainer } from './panel-container'
import { h, render, watch, type AppContext } from 'vue'
import type { Router } from 'vue-router'
import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { listTaskDeployments } from '@/modules/deployments/services/deployment.service'
import { isModelVersionTaskType, modelVersionTaskTypes } from '@/modules/models/model-version-action'
import { getTask } from '@/modules/tasks/services/task.service'
import { canAccessPage, hasProjectAccess } from '@/platform/auth/page-access'
import { ApiError } from '@/shared/api/error'
import { getWorkflowApplication } from '@/workflows/workflow-editor/services/workflow-application.service'
import {
  isCurrentMeasurementResource, listMeasurementResources, readMeasurementResource, readMeasurementResourceImage,
  type MeasurementResourceReference,
} from '@/workflows/workflow-editor/services/measurement-resource.service'
import { navigateToObject, type NavigationStatus } from './page-navigation'
import { pageTargets, panelTargets } from './capabilities'
import type { PanelCapability, PanelHandle } from './types'

interface WorkbenchContext {
  router: Router
  pinia: Pinia
  appContext: AppContext
  signal: AbortSignal
  projectId: string
  capabilities: readonly string[]
  root: HTMLElement
  guard: () => Promise<boolean>
}

type Data = Record<string, unknown>

function identifier(value: unknown): value is string {
  return typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(value)
}

function fields(options: Data, ...names: string[]) {
  return Object.keys(options).every(key => key === 'projectId' || names.includes(key))
}

function validPanel(capability: PanelCapability, options: Data) {
  switch (capability) {
    case 'tasks.progress': return fields(options, 'taskId') && identifier(options.taskId)
    case 'deployments.select':
      return fields(options, 'taskType', 'deploymentId') && isModelVersionTaskType(options.taskType)
        && (options.deploymentId === undefined || identifier(options.deploymentId))
    case 'resources.select':
      return fields(options, 'kind', 'version') && ['planar-calibration', 'localization-template', 'point-cloud'].some(kind => kind === options.kind)
        && (options.version === undefined || positiveVersion(options.version))
    default: return fields(options, 'resourceId', 'version') && identifier(options.resourceId) && positiveVersion(options.version)
  }
}

function positiveVersion(value: unknown) {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0
}

const occupied = new WeakSet<HTMLElement>()

export function createWorkbenchHost(ctx: WorkbenchContext) {
  const { router, signal, projectId, root } = ctx
  const session = useSessionStore(ctx.pinia)
  const projects = useProjectStore(ctx.pinia)
  const revision = session.accessRevision
  const principal = session.currentUser?.principal_id
  const declared = new Set(ctx.capabilities)

  function hasAccess(page: string) {
    return session.isAuthenticated && session.accessRevision === revision
      && session.currentUser?.principal_id === principal && hasProjectAccess(session.currentUser, projectId)
      && projects.selectedProjectId === projectId && !!projects.selectedProject && canAccessPage(session.currentUser, page)
  }
  function allowed(page: string) {
    return !signal.aborted && hasAccess(page)
  }
  function scoped(options: Data) {
    return options && typeof options === 'object' && !Array.isArray(options)
      && (options.projectId === undefined || options.projectId === projectId)
  }

  async function openPage(capability: string, options: Data): Promise<{ status: NavigationStatus }> {
    if (!Object.hasOwn(pageTargets, capability)) return { status: 'unsupported' }
    const [page, key] = pageTargets[capability as keyof typeof pageTargets]
    if (!declared.has(capability) || !allowed(page) || !scoped(options)) return { status: 'forbidden' }
    const id = options[key]
    if (!fields(options, key) || !identifier(id)) return { status: 'invalid' }
    const source = router.currentRoute.value
    const lookup = AbortSignal.any([signal, AbortSignal.timeout(15_000)])
    try {
      let path: string
      if (page === 'tasks') {
        const task = await getTask(id, lookup)
        if (task.task_id !== id || task.project_id !== projectId) return { status: 'missing' }
        path = '/tasks/' + id
      } else if (page === 'workflow-graph') {
        const app = await getWorkflowApplication(projectId, id, lookup)
        if (app.application_id !== id || app.project_id !== projectId) return { status: 'missing' }
        path = '/workflows/graph/apps/' + id
      } else {
        const groups = await Promise.all(modelVersionTaskTypes.map(type => listTaskDeployments(type, projectId, lookup)))
        if (!groups.flat().some(row => row.project_id === projectId && row.deployment_instance_id === id)) return { status: 'missing' }
        path = router.resolve({ path: '/deployments', query: { deployment: id } }).fullPath
      }
      if (lookup.aborted || !allowed(page) || !await ctx.guard() || !allowed(page)) return { status: 'forbidden' }
      if (router.currentRoute.value !== source) return { status: 'conflict' }
      const status = await navigateToObject(router, path, projectId, id, () => allowed(page))
      return { status: hasAccess(page) ? status : 'forbidden' }
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) return { status: 'missing' }
      if (!allowed(page) || error instanceof ApiError && [401, 403].includes(error.status)) return { status: 'forbidden' }
      return { status: 'conflict' }
    }
  }

  async function mountPanel(name: string, slot: HTMLElement, options: Data): Promise<PanelHandle> {
    if (!Object.hasOwn(panelTargets, name) || !declared.has(name)) throw new Error('未声明或不支持的面板能力')
    const capability = name as PanelCapability
    const page = panelTargets[capability]
    const current = () => allowed(page) && slot instanceof HTMLElement && slot !== root && root.contains(slot)
    function read(input: Data) {
      if (!current() || !scoped(input)) throw new Error('面板或项目已失效')
      const copy = structuredClone(input)
      if (!validPanel(capability, copy)) throw new Error('面板参数无效')
      return copy
    }
    const initial = read(options)
    if (!await ctx.guard() || !current()) throw new Error('扩展已失效')
    const { default: Panel } = await import('./WorkbenchPanel.vue')
    if (!current() || occupied.has(slot) || slot.hasChildNodes()) throw new Error('面板位置不可用')
    let finish!: (value: Data) => void
    const result = new Promise<Data>(resolve => { finish = resolve })
    let disposed = false
    let generation = 0
    occupied.add(slot)
    const location = panelContainer(root, slot)
    const observer = new MutationObserver(() => { if (!current() || !location.present()) cancel() })
    observer.observe(root, { childList: true, subtree: true })
    if (location.container.parentElement !== slot && location.container.parentElement) {
      observer.observe(location.container.parentElement, { childList: true })
    }
    const stop = watch(current, active => { if (!active) cancel() }, { flush: 'sync' })
    signal.addEventListener('abort', cancel, { once: true })

    function close(value: Data) {
      if (disposed) return
      disposed = true
      signal.removeEventListener('abort', cancel)
      stop()
      observer.disconnect()
      occupied.delete(slot)
      render(null, location.container)
      location.remove()
      finish(value)
    }
    function cancel() { close({ status: 'cancelled' }) }
    function draw(input: Data, token: number) {
      const vnode = h(Panel, {
        key: token, capability, projectId, options: input,
        onClose: cancel,
        onSelect: async (value: Data) => {
          if (disposed || token !== generation) return
          const active = current() && await ctx.guard().catch(() => false)
          if (disposed || token !== generation) return
          if (active && current() && location.present()) close({ status: 'selected', projectId, ...value })
          else cancel()
        },
      })
      vnode.appContext = ctx.appContext
      render(vnode, location.container)
    }
    async function update(input: Data) {
      if (disposed) throw new Error('面板已关闭')
      const next = read(input)
      const token = ++generation
      if (!await ctx.guard().catch(() => false) || disposed || !current() || !location.present()) {
        cancel()
        throw new Error('面板已失效')
      }
      if (token === generation) draw(next, token)
    }
    try { draw(initial, generation) } catch (error) { cancel(); throw error }
    return { result, update, cancel, dispose: cancel }
  }

  // 资源读取绑定创建视图时的项目和授权。扩展不可指定其他项目或自行拼接路径。
  function resourceReference(input: MeasurementResourceReference) {
    const { project_id, resource_id, version, kind, sha256 } = input
    if (project_id !== projectId || typeof resource_id !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(resource_id)
      || !positiveVersion(version) || version > 2147483647
      || !['planar-calibration', 'localization-template', 'point-cloud'].includes(kind)
      || typeof sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(sha256)) throw new Error('计量资源引用无效')
    return { project_id, resource_id, version, kind, sha256 }
  }

  async function resourceRead<T>(abort: AbortSignal | undefined, read: (lookup: AbortSignal, check: () => void) => Promise<T>) {
    const lookup = AbortSignal.any([signal, AbortSignal.timeout(15_000), ...(abort ? [abort] : [])])
    const check = () => {
      lookup.throwIfAborted()
      if (!declared.has('resources.read') || !allowed('workflow-graph')) throw new Error('无权读取项目计量资源')
    }
    check()
    if (!await ctx.guard()) throw new Error('扩展已失效')
    check()
    const result = await read(lookup, check)
    check()
    return result
  }

  async function readVersion(ref: MeasurementResourceReference, lookup: AbortSignal) {
    const item = await readMeasurementResource(ref, lookup)
    const actual = item.reference
    if (actual.project_id !== projectId || actual.resource_id !== ref.resource_id || actual.version !== ref.version
      || actual.sha256 !== ref.sha256 || actual.kind !== ref.kind || item.content.kind !== ref.kind) {
      throw new Error('计量资源版本与引用不符')
    }
    return item
  }

  return {
    openPage, mountPanel,
    listMeasurementResources: (abort?: AbortSignal) => resourceRead(abort, async lookup =>
      (await listMeasurementResources(projectId, lookup)).filter(isCurrentMeasurementResource)
        .filter(item => item.reference.project_id === projectId)),
    async readMeasurementResource(input: MeasurementResourceReference, abort?: AbortSignal) {
      const ref = resourceReference(input)
      return resourceRead(abort, lookup => readVersion(ref, lookup))
    },
    async readMeasurementResourceImage(input: MeasurementResourceReference, abort?: AbortSignal) {
      const ref = resourceReference(input)
      if (ref.kind !== 'localization-template') throw new Error('仅定位模板提供参考图片')
      return resourceRead(abort, async (lookup, check) => {
        await readVersion(ref, lookup)
        check()
        return readMeasurementResourceImage(ref, lookup)
      })
    },
  }
}
