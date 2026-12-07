import { beforeEach, expect, it, vi } from 'vitest'
import { apiRequest } from '@/shared/api/http-client'
import type { TaskEvent } from '@/shared/contracts'
import { getAllTaskEvents, getTask } from './task.service'

vi.mock('@/shared/api/http-client', () => ({ apiRequest: vi.fn(), apiRequestWithHeaders: vi.fn() }))
beforeEach(() => vi.resetAllMocks())

it('retains complete paginated history and passes the cancellation signal to each page', async () => {
  const first = Array.from({ length: 500 }, (_, sequence) => ({ sequence }))
  vi.mocked(apiRequest).mockResolvedValueOnce(first).mockResolvedValueOnce([{ sequence: 500 }])
  const controller = new AbortController()
  expect(await getAllTaskEvents('task/a', controller.signal)).toHaveLength(501)
  expect(apiRequest).toHaveBeenNthCalledWith(1, '/tasks/task%2Fa/events', {
    signal: controller.signal, query: { offset: 0, limit: 500 },
  })
  expect(apiRequest).toHaveBeenNthCalledWith(2, '/tasks/task%2Fa/events', {
    signal: controller.signal, query: { offset: 500, limit: 500 },
  })
})

it('stops pagination even if the cancelled transport returns its first page late', async () => {
  let resolve!: (value: TaskEvent[]) => void
  vi.mocked(apiRequest).mockReturnValueOnce(new Promise<TaskEvent[]>(done => { resolve = done }))
  const controller = new AbortController()
  const pending = getAllTaskEvents('a', controller.signal)
  const rejected = expect(pending).rejects.toMatchObject({ name: 'AbortError' })
  controller.abort()
  resolve(Array.from({ length: 500 }, (_, sequence) => ({ sequence })))
  await rejected
  expect(apiRequest).toHaveBeenCalledTimes(1)
})

it('does not begin pagination with an already aborted signal', async () => {
  const controller = new AbortController()
  controller.abort()
  await expect(getAllTaskEvents('a', controller.signal)).rejects.toMatchObject({ name: 'AbortError' })
  expect(apiRequest).not.toHaveBeenCalled()
})

it('passes the signal to the task summary request', async () => {
  const signal = new AbortController().signal
  vi.mocked(apiRequest).mockResolvedValue({ task_id: 'a' })
  await getTask('a', signal)
  expect(apiRequest).toHaveBeenCalledWith('/tasks/a', { signal })
})
