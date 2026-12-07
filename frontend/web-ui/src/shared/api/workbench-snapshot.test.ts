import { afterEach, expect, it, vi } from 'vitest'
import { invalidateWorkbenchSnapshots, revalidateWorkbenchList } from './workbench-snapshot'

afterEach(() => {
  invalidateWorkbenchSnapshots()
  vi.useRealTimers()
})

it('paints exact criteria immediately and does not reuse stale or invalidated results', async () => {
  vi.useFakeTimers()
  const first = ['datasets', 'project-1', 0]
  const show = vi.fn()
  const current = () => true
  await revalidateWorkbenchList(first, async () => ['first'], show, current)
  expect(show).not.toHaveBeenCalled()

  const pending = revalidateWorkbenchList(first, async () => ['second'], show, current)
  expect(show).toHaveBeenCalledWith(['first'])
  invalidateWorkbenchSnapshots()
  await pending

  show.mockClear()
  await revalidateWorkbenchList(first, async () => ['third'], show, current)
  await revalidateWorkbenchList(['datasets', 'project-2', 0], async () => ['other'], show, current)
  vi.advanceTimersByTime(30_001)
  await revalidateWorkbenchList(first, async () => ['fourth'], show, current)
  expect(show).not.toHaveBeenCalled()
})

it('coalesces identical reads without letting one subscriber cancel another', async () => {
  let complete!: (value: string[]) => void
  const fetch = vi.fn((_signal: AbortSignal) => new Promise<string[]>(resolve => { complete = resolve }))
  const a = new AbortController()
  const b = new AbortController()
  const first = revalidateWorkbenchList(['models', 'p1'], fetch, vi.fn(), () => true, undefined, { share: true, signal: a.signal })
  const second = revalidateWorkbenchList(['models', 'p1'], fetch, vi.fn(), () => true, undefined, { share: true, signal: b.signal })
  const cancelled = expect(first).rejects.toMatchObject({ name: 'AbortError' })
  await Promise.resolve()
  a.abort()
  await cancelled
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(fetch.mock.calls[0][0].aborted).toBe(false)
  complete(['current'])
  expect(await second).toEqual(['current'])
})

it('separates invalidated revisions and aborts transport when every subscriber leaves', async () => {
  const signals: AbortSignal[] = []
  const fetch = vi.fn((signal: AbortSignal) => {
    signals.push(signal)
    return new Promise<string[]>(resolve => signal.addEventListener('abort', () => resolve([])))
  })
  const a = new AbortController()
  const b = new AbortController()
  const first = revalidateWorkbenchList(['datasets', 'p1'], fetch, vi.fn(), () => true, undefined, { share: true, signal: a.signal })
  const rejectedA = expect(first).rejects.toMatchObject({ name: 'AbortError' })
  invalidateWorkbenchSnapshots('datasets')
  const second = revalidateWorkbenchList(['datasets', 'p1'], fetch, vi.fn(), () => true, undefined, { share: true, signal: b.signal })
  const rejectedB = expect(second).rejects.toMatchObject({ name: 'AbortError' })
  await Promise.resolve()
  expect(fetch).toHaveBeenCalledTimes(2)
  a.abort()
  b.abort()
  await Promise.all([rejectedA, rejectedB])
  expect(signals.every(signal => signal.aborted)).toBe(true)
})
