import { computed, onBeforeUnmount, provide, reactive, ref, shallowRef, watch, type InjectionKey } from 'vue'
import { getErrorMessage } from '@/shared/api/error'
import { apiRequest } from '@/shared/api/http-client'
import type { WorkflowGraphNode, WorkflowJsonObject } from '../types'

export type Action = 'read' | 'write' | 'capture' | 'latest'
export type Scalar = number | boolean | string
export interface Property {
  type: string
  title: string
  minimum?: number
  maximum?: number
  default?: Scalar
  enum?: Scalar[]
  enum_titles?: string[]
}
export type Schema = { properties: Record<string, Property>; required?: string[] }
export interface Driver {
  driver: string
  pack_id: string
  version: string
  operations: Partial<Record<Action, string>>
  schema: {title: string; connection: Schema; channel: Schema}
}
export interface Channel {
  key: string
  name: string
  unit: string
  actions: Action[]
  applications: string[]
  parameters: Record<string, Scalar>
  freshness_ms: number
}
export interface Device {
  driver: string
  connection: Record<string, Scalar>
  channels: Channel[]
  revision: number
  device_id: string
  name: string
  area: string
}
export interface DeviceRow extends Device {
  runtime_ids: string[]
  references?: {
    stopped_runtime_ids: string[]
    draft_application_ids: string[]
    version_ids: string[]
  }
  status: {
    connection_id?: string
    available?: boolean
    busy?: boolean
    waiting?: number
    reason?: string
    pack_version?: string
    samples?: Record<string, [number, number]>
  }
}
export interface DeviceList {
  drivers: Driver[]
  devices: DeviceRow[]
}
export type Binding = {
  node: WorkflowGraphNode
  driver: string
  owners?: { value: string; label: string }[]
  action?: {driver: string; action: Action}
  resource?: WorkflowJsonObject
}
interface DeviceContext {
  project: () => string
  application: () => string
  writable: () => boolean
  inspect?: (id: string) => void
  resume?: () => void
  binding: (id: string) => Binding | undefined
  apply: (id: string, values: Record<string, unknown>) => void
}

export interface DeviceEdit {
  row: Device
  shared: boolean
  owner?: string
}

export const bindingKey: InjectionKey<ReturnType<typeof provideDeviceEditor>> = Symbol('workflow-device-node')

/** 画布内共享一次只读目录请求。设备连接由节点声明，画布离开时取消读取。 */
export function provideDeviceEditor(context: DeviceContext) {
  const data = shallowRef<DeviceList>()
  const loading = ref(false)
  const error = ref('')
  const drafts = reactive(new WeakMap<WorkflowGraphNode, DeviceEdit>())
  const choosing = reactive(new WeakSet<WorkflowGraphNode>())
  const saving = reactive(new WeakSet<WorkflowGraphNode>())
  const pending = (node: WorkflowGraphNode) => drafts.has(node) || choosing.has(node) || saving.has(node)
  const project = computed(context.project)
  let current: AbortController | undefined
  function clear() {
    current?.abort()
    current = undefined
    data.value = undefined
    loading.value = false
    error.value = ''
  }
  watch(project, clear, { flush:'sync' })
  onBeforeUnmount(clear)

  async function load(force = false) {
    if (!project.value || (!force && (data.value || loading.value))) return
    current?.abort()
    const controller = current = new AbortController()
    loading.value = true
    error.value = ''
    try {
      const result = await listDevices(project.value, controller.signal)
      if (!controller.signal.aborted) data.value = result
    } catch (e) {
      if (!controller.signal.aborted) error.value = getErrorMessage(e)
    } finally {
      if (!controller.signal.aborted) loading.value = false
    }
  }
  const editor = { ...context, drafts, choosing, saving, pending, data, load, loading, error }
  provide(bindingKey, editor)
  return editor
}
const endpoint = (project: string) => '/workflows/projects/' + encodeURIComponent(project) + '/devices'
export const listDevices = (project: string, signal?: AbortSignal) =>
  apiRequest<DeviceList>(endpoint(project), { signal })
export const saveDevice = (project: string, body: Device) =>
  apiRequest<Device>(endpoint(project) + '/' + encodeURIComponent(body.device_id), { method: 'PUT', body })
export const checkDevice = (project: string, {driver, connection, channels}: Device) =>
  apiRequest<{valid: true}>(endpoint(project) + '/validate', { method: 'POST', body: {driver, connection, channels} })
export const deleteDevice = (project: string, row: DeviceRow, allowReferenced = false) =>
  apiRequest<void>(
    endpoint(project)
      + '/'
      + encodeURIComponent(row.device_id)
      + '?revision='
      + row.revision
      + (allowReferenced ? '&allow_referenced=true' : ''),
    { method: 'DELETE' },
  )

/** 仅回填静态登记字段，不能把运行时状态传回后端。 */
export function deviceDraft(row?: Partial<Device>): Device {
  const { driver = '', device_id = '', revision = 0, area = '', name = '', connection = {}, channels = [] } = row ?? {}
  // 独立配置随图保存，允许省略服务端约定的可选字段。
  const points = Array.isArray(channels) ? channels.map(point => ({
    ...point, parameters: point?.parameters ?? {}, unit: point?.unit ?? '',
    freshness_ms: point?.freshness_ms ?? 0,
    actions: Array.isArray(point?.actions) ? point.actions : [],
    applications: Array.isArray(point?.applications) ? point.applications : [],
  })) : []
  return JSON.parse(JSON.stringify({ driver, device_id, revision, area, name, connection, channels: points }))
}

/** 变更绑定时同时移除互斥字段，避免把项目共用连接当成实例参数。 */
export function bindingUpdate(device: Device, shared: boolean) {
  return {
    driver: device.driver, device_id: shared ? device.device_id : undefined,
    connection: shared ? undefined : device.connection, channels: shared ? undefined : device.channels,
    owner_group: undefined,
  }
}

export function newChannel(driver: Driver, index: number): Channel {
  const action = Object.keys(driver.operations).find(item => ['read', 'capture'].includes(item)) as Action | undefined
  const parameters = action === 'read' && driver.schema.channel.properties.address ? {address: index - 1} : {}
  return { key: 'ch' + index, name: '', actions: action ? [action] : [], freshness_ms: 0, applications: [],
    unit: '', parameters: parameters as Record<string, Scalar> }
}

export function eligibleChannels(device: Device, binding: Binding, appId: string) {
  const action = binding.action
  return action && action.driver === device.driver
    ? device.channels.filter(c => c.actions.includes(action.action) && (!c.applications.length || c.applications.includes(appId)))
    : []
}
