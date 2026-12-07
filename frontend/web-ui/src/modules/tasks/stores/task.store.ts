import { defineStore } from 'pinia'
import { markRaw } from 'vue'
import { useSessionStore } from '@/app/stores/session.store'

import { cancelTask, getAllTaskEvents, getTask, listTasks } from '../services/task.service'
import type { PaginationMeta } from '@/shared/api/pagination'
import type { TaskDisplayState, TaskEvent, TaskRecord } from '@/shared/contracts'
import { translate } from '@/platform/i18n'
import { revalidateWorkbenchList } from '@/shared/api/workbench-snapshot'

export const DEFAULT_TASK_PAGE_SIZE = 50
let nextListRequest = 0

interface TaskListLoadOptions {
  offset?: number
  limit?: number
  reset?: boolean
  replaceVisible?: boolean
}

function createPaginationState(): PaginationMeta {
  return {
    offset: 0,
    limit: DEFAULT_TASK_PAGE_SIZE,
    totalCount: 0,
    hasMore: false,
    nextOffset: null,
  }
}

export function normalizeTaskState(task: TaskRecord): TaskDisplayState {
  const rawState = String(task.state ?? task.status ?? '').toLowerCase()
  if (rawState === 'paused' || rawState.includes('pause')) return 'paused'
  if (rawState === 'timed_out' || rawState.includes('time_out') || rawState.includes('timeout')) return 'timed_out'
  if (rawState.includes('queue')) return 'queued'
  if (rawState.includes('run')) return 'running'
  if (rawState.includes('complete') || rawState.includes('success') || rawState.includes('succeed')) return 'succeeded'
  if (rawState.includes('fail') || rawState.includes('error')) return 'failed'
  if (rawState.includes('cancel')) return 'cancelled'
  return 'unknown'
}

export function getTaskProgressPercent(task: TaskRecord): number {
  const progress = task.progress as Record<string, unknown> | undefined
  const value = task.progress_percent ?? task.percent ?? progress?.percent ?? progress?.progress_percent ?? progress?.progress
  return typeof value === 'number' && Number.isFinite(value) ? value : 0
}

export const useTaskStore = defineStore('tasks', {
  state: () => ({
    tasks: [] as TaskRecord[],
    selectedTask: null as TaskRecord | null,
    selectedTaskEvents: [] as TaskEvent[],
    listProjectId: null as string | null,
    pagination: createPaginationState(),
    loading: false,
    listRequest: 0,
    listLoaded: false,
    detailLoading: false,
    detailController: null as AbortController | null,
    error: null as string | null,
  }),
  actions: {
    async loadTasks(projectId?: string | null, options: TaskListLoadOptions = {}): Promise<void> {
      const request = ++nextListRequest
      this.listRequest = request
      const normalizedProjectId = projectId ?? null
      const shouldResetOffset = options.reset === true || normalizedProjectId !== this.listProjectId
      const nextLimit = typeof options.limit === 'number' && options.limit > 0 ? options.limit : this.pagination.limit
      const nextOffset = shouldResetOffset ? 0 : Math.max(0, options.offset ?? this.pagination.offset)
      if (options.replaceVisible || normalizedProjectId !== this.listProjectId || nextOffset !== this.pagination.offset || nextLimit !== this.pagination.limit) {
        this.tasks = []
        this.listLoaded = false
      }
      this.loading = true
      this.error = null
      const isCurrent = () => this.listRequest === request
      const apply = (response: Awaited<ReturnType<typeof listTasks>>) => {
        this.tasks = response.items
        this.listProjectId = normalizedProjectId
        this.pagination = response.pagination
        this.listLoaded = true
      }
      try {
        const response = await revalidateWorkbenchList(
          ['tasks', normalizedProjectId, nextOffset, nextLimit, 'compact'],
          () => listTasks({ projectId: normalizedProjectId, offset: nextOffset, limit: nextLimit, compact: true }),
          apply,
          isCurrent,
          undefined,
          { share: true },
        )
        if (isCurrent()) apply(response)
      } catch (error) {
        if (isCurrent()) this.error = error instanceof Error ? error.message : translate('tasks.listLoadFailed')
      } finally {
        if (isCurrent()) this.loading = false
      }
    },
    async loadPreviousTasks(projectId?: string | null): Promise<void> {
      if (this.pagination.offset <= 0) return
      await this.loadTasks(projectId, {
        offset: Math.max(0, this.pagination.offset - this.pagination.limit),
      })
    },
    async loadNextTasks(projectId?: string | null): Promise<void> {
      if (!this.pagination.hasMore) return
      await this.loadTasks(projectId, {
        offset: this.pagination.nextOffset ?? this.pagination.offset + this.pagination.limit,
      })
    },
    async loadTask(taskId: string): Promise<void> {
      this.cancelTaskLoad()
      const controller = markRaw(new AbortController())
      this.detailController = controller
      const session = useSessionStore()
      const revision = session.accessRevision
      const isCurrent = () => this.detailController === controller && !controller.signal.aborted
        && session.accessRevision === revision
      this.detailLoading = true
      this.error = null
      if (this.selectedTask?.task_id !== taskId) this.selectedTask = null
      this.selectedTaskEvents = []
      try {
        // 摘要和事件独立读取，摘要就绪即可显示；切换后旧请求不得回写。
        await Promise.all([
          getTask(taskId, controller.signal).then(task => {
            if (isCurrent()) this.selectedTask = task
          }),
          getAllTaskEvents(taskId, controller.signal).then(events => {
            if (isCurrent()) this.selectedTaskEvents = events
          }),
        ])
      } catch (error) {
        if (isCurrent()) this.error = error instanceof Error ? error.message : translate('tasks.detailLoadFailed')
        controller.abort()
      } finally {
        if (this.detailController === controller) {
          this.detailController = null
          this.detailLoading = false
        }
      }
    },
    cancelTaskLoad(clear = false): void {
      this.detailController?.abort()
      this.detailController = null
      this.detailLoading = false
      if (clear) {
        this.selectedTask = null
        this.selectedTaskEvents = []
        this.error = null
      }
    },
    appendTaskEvent(event: TaskEvent): void {
      const eventKey = event.sequence ?? event.event_id ?? `${event.event_type}-${event.created_at ?? event.occurred_at}`
      const exists = this.selectedTaskEvents.some((currentEvent) => {
        const currentKey = currentEvent.sequence ?? currentEvent.event_id ?? `${currentEvent.event_type}-${currentEvent.created_at ?? currentEvent.occurred_at}`
        return currentKey === eventKey
      })
      if (!exists) {
        this.selectedTaskEvents.push(event)
      }
    },
    async cancelSelectedTask(): Promise<void> {
      if (!this.selectedTask) return
      const selected = this.selectedTask
      const taskId = selected.task_id
      const revision = useSessionStore().accessRevision
      const task = await cancelTask(taskId)
      if (this.selectedTask === selected && useSessionStore().accessRevision === revision) this.selectedTask = task
    },
  },
})
