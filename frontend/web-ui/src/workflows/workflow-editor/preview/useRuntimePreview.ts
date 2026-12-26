import { onBeforeUnmount, ref, shallowRef } from 'vue'
import { useSessionStore } from '@/app/stores/session.store'
import { getRuntimeConfig } from '@/platform/runtime/runtime-config'
import { ApiError } from '@/shared/api/error'
import type { WorkflowError, WorkflowJsonObject } from '../types'
import {
  getWorkflowRuntimePreviewSnapshot,
  type RuntimePreviewSnapshot,
} from '../services/workflow-runtime-preview.service'
import { useWorkflowPreviewDisplays } from './useWorkflowPreviewDisplays'

export type {
  RuntimePreviewNodeDefinitionWarning,
  RuntimePreviewSnapshot,
} from '../services/workflow-runtime-preview.service'

const RUNTIME_PREVIEW_RECONNECT_DELAYS_MS = [2_000, 4_000, 8_000, 10_000] as const
const RUNTIME_PREVIEW_CONNECT_TIMEOUT_MS = 10_000
const RUNTIME_PREVIEW_CAPACITY_CLOSE_CODE = 4_429

export interface RuntimePreviewFrame {
  format_id: string
  workflow_runtime_id: string
  workflow_runtime_revision_id: string
  workflow_app_version_id: string
  runtime_generation: number
  worker_instance_id: string
  group_id?: string
  entry_key?: string
  snapshot_fingerprint: string
  workflow_run_id: string
  sequence: number
  state: string
  finished_at: string
  error: WorkflowError | null
  display_error: WorkflowError | null
  displays: Array<{
    node_id: string; node_type_id: string; output_port: string
    invocation_id: string; duration_ms: number; payload: WorkflowJsonObject
  }>
}

export function matchesRuntimePreview(snapshot: RuntimePreviewSnapshot, frame: RuntimePreviewFrame, sequence: number): boolean {
  return frame.format_id === 'amvision.workflow-runtime-preview.v1'
    && frame.workflow_runtime_id === snapshot.workflow_runtime_id
    && frame.workflow_runtime_revision_id === snapshot.workflow_runtime_revision_id
    && frame.workflow_app_version_id === snapshot.workflow_app_version_id
    && frame.runtime_generation === snapshot.runtime_generation
    && frame.worker_instance_id === snapshot.worker_instance_id
    && frame.snapshot_fingerprint === snapshot.snapshot_fingerprint
    && Number.isSafeInteger(frame.sequence) && frame.sequence > sequence
    && typeof frame.workflow_run_id === 'string' && Array.isArray(frame.displays)
}

function matchesRuntimeWorker(
  current: RuntimePreviewSnapshot,
  next: RuntimePreviewSnapshot,
): boolean {
  return current.workflow_runtime_id === next.workflow_runtime_id
    && current.workflow_runtime_revision_id === next.workflow_runtime_revision_id
    && current.workflow_app_version_id === next.workflow_app_version_id
    && current.runtime_generation === next.runtime_generation
    && current.worker_instance_id === next.worker_instance_id
    && current.snapshot_fingerprint === next.snapshot_fingerprint
}

function shouldRetrySnapshot(error: unknown): boolean {
  // HTTP 层将连接失败转换为状态 0。这里只恢复快照订阅，不重试操作请求。
  return !(error instanceof ApiError) || error.status === 0 || error.status === 429 || error.status >= 500
}

/** Runtime 只读观察；只接后续结果，不创建 Preview、不回放或自动调用。 */
export function useRuntimePreview() {
  const session = useSessionStore()
  const snapshot = shallowRef<RuntimePreviewSnapshot | null>(null)
  const groupId = ref('')
  const status = ref('disconnected')
  const error = ref('')
  const loading = ref(false)
  const lastRun = shallowRef<Omit<RuntimePreviewFrame, 'displays'> | null>(null)
  const invocations = shallowRef<Record<string, string>>({})
  const displays = useWorkflowPreviewDisplays()
  let socket: WebSocket | null = null
  let generation = 0
  let sequence = 0
  let rendering = false
  let monitoredRuntimeId = ''
  let reconnectTimer: ReturnType<typeof globalThis.setTimeout> | null = null
  let connectTimer: ReturnType<typeof globalThis.setTimeout> | null = null
  let reconnectAttempt = 0

  function cancelReconnect() {
    if (reconnectTimer === null) return
    globalThis.clearTimeout(reconnectTimer)
    reconnectTimer = null
  }

  function cancelConnectTimeout() {
    if (connectTimer === null) return
    globalThis.clearTimeout(connectTimer)
    connectTimer = null
  }

  function clearDisplay() {
    displays.revokePreviewImageObjectUrls()
    lastRun.value = null
    invocations.value = {}
    sequence = 0
  }

  function scheduleReconnect(runtimeId: string, requestGeneration: number) {
    if (
      reconnectTimer !== null
      || generation !== requestGeneration
      || monitoredRuntimeId !== runtimeId
    ) return
    const delay = RUNTIME_PREVIEW_RECONNECT_DELAYS_MS[
      Math.min(reconnectAttempt, RUNTIME_PREVIEW_RECONNECT_DELAYS_MS.length - 1)
    ]
    reconnectAttempt += 1
    reconnectTimer = globalThis.setTimeout(() => {
      reconnectTimer = null
      void connect(runtimeId, requestGeneration)
    }, delay)
  }

  function disconnectSocket() {
    generation += 1
    cancelReconnect()
    cancelConnectTimeout()
    const oldSocket = socket
    socket = null
    if (oldSocket) {
      oldSocket.onmessage = null
      oldSocket.onclose = null
      oldSocket.onerror = null
      oldSocket.close()
    }
    status.value = 'disconnected'
    displays.cancelPendingDisplayRefresh()
    rendering = false
    loading.value = false
  }

  function close() {
    disconnectSocket()
    monitoredRuntimeId = ''
    groupId.value = ''
    reconnectAttempt = 0
    snapshot.value = null
    error.value = ''
    clearDisplay()
  }

  async function connect(runtimeId: string, requestGeneration: number) {
    if (generation !== requestGeneration || monitoredRuntimeId !== runtimeId) return
    loading.value = true
    try {
      let next = await getWorkflowRuntimePreviewSnapshot(runtimeId)
      if (generation !== requestGeneration || monitoredRuntimeId !== runtimeId) return
      const groups = next.execution_groups ?? []
      const selected = groups.find(group => group.group_id === groupId.value)
        ?? groups.find(group => group.invoke)
        ?? groups.find(group => group.worker_instance_id)
        ?? groups[0]
      groupId.value = selected?.group_id ?? ''
      if (selected) next = { ...next, worker_instance_id: selected.worker_instance_id }
      if (snapshot.value && !matchesRuntimeWorker(snapshot.value, next)) clearDisplay()
      snapshot.value = next
      error.value = ''
      if (next.observed_state !== 'running' || !next.active || !next.worker_instance_id) {
        status.value = next.observed_state === 'starting' ? 'starting' : 'stopped'
        scheduleReconnect(runtimeId, requestGeneration)
        return
      }
      if (!session.websocketQueryTokenEnabled || !session.accessToken) {
        status.value = 'authUnavailable'
        return
      }
      const url = new URL(`${getRuntimeConfig().wsBaseUrl.replace(/\/$/, '')}/workflows/app-runtimes/preview`)
      for (const key of ['workflow_runtime_id', 'workflow_runtime_revision_id', 'runtime_generation', 'worker_instance_id'] as const) {
        url.searchParams.set(key, String(next[key]))
      }
      url.searchParams.set('access_token', session.accessToken)
      const activeSocket = new WebSocket(url)
      socket = activeSocket
      status.value = 'connecting'
      connectTimer = globalThis.setTimeout(() => {
        if (generation !== requestGeneration || socket !== activeSocket) return
        status.value = 'disconnected'
        activeSocket.close()
      }, RUNTIME_PREVIEW_CONNECT_TIMEOUT_MS)
      activeSocket.onmessage = async (event: MessageEvent<string>) => {
        if (generation !== requestGeneration || socket !== activeSocket || rendering) return
        let receivedDisplay = false
        try {
          const frame = JSON.parse(event.data) as RuntimePreviewFrame
          if (frame.state === 'connected') {
            cancelConnectTimeout()
            reconnectAttempt = 0
            status.value = 'waiting'
            return
          }
          if (!matchesRuntimePreview(next, frame, sequence) || (selected && frame.group_id !== selected.group_id)) {
            // 切版或组进程更换后，旧连接不得继续占用预览容量。
            activeSocket.close()
            return
          }
          receivedDisplay = true
          const nodes = new Map(next.template.nodes.map((node) => [node.node_id, node.node_type_id]))
          if (frame.displays.some((item) => nodes.get(item.node_id) !== item.node_type_id)) return
          rendering = true
          sequence = frame.sequence
          const { displays: items, ...summary } = frame
          await displays.refreshDisplayOutputs({
            project_id: next.project_id, readonly: true, workflow_run_id: frame.workflow_run_id,
            package_digests: next.package_digests,
          }, items.map((item) => ({
            nodeId: item.node_id, nodeTypeId: item.node_type_id, outputName: item.output_port, payload: item.payload,
          })), {
            keyByOutput: true,
            isCurrent: () => generation === requestGeneration && socket === activeSocket,
            // 执行编号与读数必须同时发布，避免新帧渲染时清空上一帧的趋势采样。
            onReady() {
              lastRun.value = summary
              invocations.value = Object.fromEntries(items.map((item) => [item.node_id, item.invocation_id]))
            },
          })
          if (generation === requestGeneration && socket === activeSocket) {
            status.value = 'live'
            error.value = frame.error?.message || frame.display_error?.message || ''
          }
        } catch (cause) {
          if (generation === requestGeneration && socket === activeSocket) {
            error.value = String(cause)
            activeSocket.close()
          }
        } finally {
          if (generation === requestGeneration && socket === activeSocket) {
            rendering = false
            if (receivedDisplay && activeSocket.readyState === WebSocket.OPEN) activeSocket.send('ready')
          }
        }
      }
      activeSocket.onclose = (event) => {
        if (generation !== requestGeneration || socket !== activeSocket) return
        cancelConnectTimeout()
        socket = null
        generation += 1
        const reconnectGeneration = generation
        clearDisplay()
        rendering = false
        if (event.code === 4403 || event.code === 4401) {
          snapshot.value = null
          status.value = 'authUnavailable'
          if (event.code === 4403) {
            void session.refreshPermissions()
            return
          }
          // 仅通过只读快照走已有会话刷新流程，绝不重放现场操作。
          scheduleReconnect(runtimeId, reconnectGeneration)
          return
        }
        if (event.code === RUNTIME_PREVIEW_CAPACITY_CLOSE_CODE) {
          status.value = 'capacityExceeded'
          return
        }
        status.value = 'disconnected'
        scheduleReconnect(runtimeId, reconnectGeneration)
      }
      activeSocket.onerror = () => {
        if (generation !== requestGeneration || socket !== activeSocket) return
        status.value = 'disconnected'
        activeSocket.close()
      }
    } catch (cause) {
      if (generation === requestGeneration && monitoredRuntimeId === runtimeId) {
        error.value = cause instanceof Error ? cause.message : String(cause)
        status.value = 'disconnected'
        if (cause instanceof ApiError && [401, 403, 404].includes(cause.status)) {
          snapshot.value = null
          clearDisplay()
          if (cause.status !== 404) status.value = 'authUnavailable'
        }
        if (shouldRetrySnapshot(cause)) scheduleReconnect(runtimeId, requestGeneration)
      }
    } finally {
      if (generation === requestGeneration) loading.value = false
    }
  }

  async function load(runtimeId: string) {
    const normalizedRuntimeId = runtimeId.trim()
    const preserveDisplay = Boolean(normalizedRuntimeId)
      && monitoredRuntimeId === normalizedRuntimeId
    disconnectSocket()
    reconnectAttempt = 0
    error.value = ''
    if (!preserveDisplay) {
      groupId.value = ''
      snapshot.value = null
      clearDisplay()
    }
    monitoredRuntimeId = normalizedRuntimeId
    if (!normalizedRuntimeId) return
    await connect(normalizedRuntimeId, generation)
  }

  function switchGroup(id: string) {
    if (groupId.value === id || !snapshot.value?.execution_groups?.some(g => g.group_id === id)) return
    groupId.value = id
    clearDisplay()
    return load(monitoredRuntimeId)
  }

  onBeforeUnmount(close)
  return { snapshot, status, error, loading, lastRun, invocations, displays, groupId, switchGroup, load, close }
}
