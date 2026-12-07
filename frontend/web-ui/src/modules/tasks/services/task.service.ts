import { apiRequest, apiRequestWithHeaders } from '@/shared/api/http-client'
import { parsePaginationHeaders, type PaginatedResult } from '@/shared/api/pagination'
import type { TaskEvent, TaskRecord } from '@/shared/contracts'

export interface TaskListQuery {
  projectId?: string | null
  offset?: number
  limit?: number
  compact?: boolean
}

export interface TaskEventListQuery {
  offset?: number
  limit?: number
}

const TASK_EVENT_PAGE_SIZE = 500

export async function listTasks(query: TaskListQuery = {}): Promise<PaginatedResult<TaskRecord>> {
  const { payload, headers } = await apiRequestWithHeaders<TaskRecord[]>('/tasks', {
    query: {
      project_id: query.projectId || undefined,
      offset: query.offset ?? 0,
      limit: query.limit ?? 50,
      compact: query.compact ?? false,
    },
  })
  return { items: payload, pagination: parsePaginationHeaders(headers) }
}

export async function getTask(taskId: string, signal?: AbortSignal): Promise<TaskRecord> {
  return apiRequest<TaskRecord>(`/tasks/${encodeURIComponent(taskId)}`, { signal })
}

export async function getTaskEvents(taskId: string, query: TaskEventListQuery = {}, signal?: AbortSignal): Promise<TaskEvent[]> {
  return apiRequest<TaskEvent[]>(`/tasks/${encodeURIComponent(taskId)}/events`, {
    signal,
    query: {
      offset: query.offset ?? 0,
      limit: query.limit ?? TASK_EVENT_PAGE_SIZE,
    },
  })
}

export async function getAllTaskEvents(taskId: string, signal?: AbortSignal): Promise<TaskEvent[]> {
  const events: TaskEvent[] = []
  let offset = 0

  while (true) {
    signal?.throwIfAborted()
    const page = await getTaskEvents(taskId, {
      offset,
      limit: TASK_EVENT_PAGE_SIZE,
    }, signal)
    signal?.throwIfAborted()
    events.push(...page)
    if (page.length < TASK_EVENT_PAGE_SIZE) {
      return events
    }
    offset += page.length
  }
}

export async function cancelTask(taskId: string): Promise<TaskRecord> {
  return apiRequest<TaskRecord>(`/tasks/${encodeURIComponent(taskId)}/cancel`, { method: 'POST' })
}
