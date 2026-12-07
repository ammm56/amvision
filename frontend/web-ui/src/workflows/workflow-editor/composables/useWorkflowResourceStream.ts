import { onBeforeUnmount, ref } from 'vue'

import { useSessionStore } from '@/app/stores/session.store'
import { invalidateWorkbenchSnapshots } from '@/shared/api/workbench-snapshot'
import type { ResourceStreamState, WebSocketEnvelope } from '@/shared/contracts'
import { isControlEvent } from '@/shared/contracts'
import { ResourceStreamClient } from '@/shared/ws/resource-stream-client'

export type WorkflowResourceStreamKind = 'run' | 'app-runtime'

interface WorkflowResourceStreamSpec {
  stream: string
  path: string
  queryKey: string
  terminalEventTypes: ReadonlySet<string>
  refreshEveryBusinessEvent: boolean
}

export interface WorkflowResourceStreamOptions<TSnapshot> {
  kind: WorkflowResourceStreamKind
  getSnapshot: (resourceId: string, signal?: AbortSignal) => Promise<TSnapshot>
  onSnapshot: (snapshot: TSnapshot) => void
  isTerminal: (snapshot: TSnapshot) => boolean
  pollingIntervalMs?: number
  onError?: (error: unknown) => void
}

const DEFAULT_POLLING_INTERVAL_MS = 2000

const STREAM_SPECS: Record<WorkflowResourceStreamKind, WorkflowResourceStreamSpec> = {
  run: {
    stream: 'workflows.runs.events',
    path: '/workflows/runs/events',
    queryKey: 'workflow_run_id',
    terminalEventTypes: new Set([
      'run.succeeded',
      'run.failed',
      'run.cancelled',
      'run.timed_out',
    ]),
    refreshEveryBusinessEvent: true,
  },
  'app-runtime': {
    stream: 'workflows.app-runtimes.events',
    path: '/workflows/app-runtimes/events',
    queryKey: 'workflow_runtime_id',
    terminalEventTypes: new Set(),
    refreshEveryBusinessEvent: true,
  },
}

/**
 * 订阅现有 Workflow WebSocket 资源流；断线时退回轮询，终态和 lagging
 * 都通过 REST 快照收敛，避免把事件载荷误当作完整资源记录。
 */
export function useWorkflowResourceStream<TSnapshot>(
  options: WorkflowResourceStreamOptions<TSnapshot>,
) {
  const sessionStore = useSessionStore()
  const streamState = ref<ResourceStreamState | null>(null)
  const activeResourceId = ref<string | null>(null)
  const spec = STREAM_SPECS[options.kind]
  const pollingIntervalMs = Math.max(
    250,
    options.pollingIntervalMs ?? DEFAULT_POLLING_INTERVAL_MS,
  )
  let client: ResourceStreamClient | null = null
  let pollingTimer: number | null = null
  let refreshPromise: Promise<void> | null = null
  let snapshotController: AbortController | null = null
  let generation = 0
  let refreshPending = false

  function start(resourceId: string): void {
    const normalizedResourceId = resourceId.trim()
    if (!normalizedResourceId) {
      stop()
      return
    }
    if (activeResourceId.value === normalizedResourceId && client !== null) return
    stop()
    activeResourceId.value = normalizedResourceId
    const currentGeneration = generation
    startPolling()
    if (!sessionStore.isAuthenticated || !sessionStore.websocketQueryTokenEnabled) return
    client = new ResourceStreamClient({
      stream: spec.stream,
      path: spec.path,
      resourceId: normalizedResourceId,
      query: {
        [spec.queryKey]: normalizedResourceId,
        limit: 200,
      },
      getAccessToken: () => sessionStore.accessToken,
      queryTokenEnabled: () => sessionStore.websocketQueryTokenEnabled,
      onMessage: (message) => {
        if (currentGeneration === generation) handleMessage(message)
      },
      onStateChange: (state) => {
        if (currentGeneration !== generation) return
        streamState.value = state
        if (state.connected && !state.stale) {
          stopPolling()
          return
        }
        startPolling()
      },
    })
    try {
      client.connect()
    } catch (error) {
      options.onError?.(error)
      client.close()
      client = null
      startPolling()
    }
  }

  function stop(): void {
    generation++
    snapshotController?.abort()
    snapshotController = null
    refreshPending = false
    refreshPromise = null
    client?.close()
    client = null
    stopPolling()
    activeResourceId.value = null
    streamState.value = null
  }

  function handleMessage(message: WebSocketEnvelope): void {
    if (document.hidden) {
      if (options.kind === 'app-runtime' && !isControlEvent(message.event_type)) {
        invalidateWorkbenchSnapshots('workflow-apps', 'trigger-sources')
      }
      // 后台标签页只保留订阅，重新可见时统一读取权威快照。
      return
    }
    if (message.event_type.endsWith('.lagging')) {
      void refreshAuthoritativeSnapshot()
      startPolling()
      return
    }
    if (isControlEvent(message.event_type)) return
    if (options.kind === 'app-runtime') invalidateWorkbenchSnapshots('workflow-apps', 'trigger-sources')
    if (
      spec.refreshEveryBusinessEvent
      || spec.terminalEventTypes.has(message.event_type)
    ) {
      void refreshAuthoritativeSnapshot()
    }
  }

  function startPolling(): void {
    if (pollingTimer !== null || activeResourceId.value === null || document.hidden) return
    pollingTimer = window.setInterval(() => {
      void refreshAuthoritativeSnapshot(false)
    }, pollingIntervalMs)
  }

  function stopPolling(): void {
    if (pollingTimer === null) return
    window.clearInterval(pollingTimer)
    pollingTimer = null
  }

  async function refreshAuthoritativeSnapshot(trailing = true): Promise<void> {
    if (refreshPromise !== null) {
      // 事件到达期间已有请求时补一次末尾刷新；轮询不制造无尽请求链。
      refreshPending ||= trailing
      return refreshPromise
    }
    const resourceId = activeResourceId.value
    if (resourceId === null) return
    const currentGeneration = generation
    const read = new AbortController()
    snapshotController = read
    refreshPromise = (async () => {
      do {
        refreshPending = false
        try {
          const snapshot = await options.getSnapshot(resourceId, read.signal)
          if (currentGeneration !== generation) return
          options.onSnapshot(snapshot)
          if (options.isTerminal(snapshot)) stop()
        } catch (error) {
          if (currentGeneration === generation) options.onError?.(error)
        }
      } while (currentGeneration === generation && refreshPending && !document.hidden)
    })().finally(() => {
      if (currentGeneration === generation) {
        refreshPromise = null
        snapshotController = null
      }
    })
    return refreshPromise
  }

  function handleVisibilityChange(): void {
    if (document.hidden) {
      stopPolling()
    } else if (activeResourceId.value !== null) {
      void refreshAuthoritativeSnapshot()
      if (!streamState.value?.connected || streamState.value.stale) {
        startPolling()
      }
    }
  }

  document.addEventListener('visibilitychange', handleVisibilityChange)
  onBeforeUnmount(() => {
    document.removeEventListener('visibilitychange', handleVisibilityChange)
    stop()
  })

  return {
    activeResourceId,
    streamState,
    start,
    stop,
    refreshNow: refreshAuthoritativeSnapshot,
  }
}
