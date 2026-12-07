const SNAPSHOT_TTL_MS = 30_000
const MAX_SNAPSHOTS = 32
const snapshots = new Map<string, { family: unknown; data: unknown; expiresAt: number }>()
const familyRevisions = new Map<unknown, number>()
let revision = 0
interface PendingList {
  controller: AbortController
  promise: Promise<unknown>
  subscribers: number
}
const pendingLists = new Map<string, PendingList>()

/** 共享请求使用独立信号；一个页面离开不会取消其他订阅者的请求。 */
function fetchShared<T>(key: string, fetchList: (signal: AbortSignal) => Promise<T>, signal?: AbortSignal): Promise<T> {
  if (signal?.aborted) return Promise.reject(signal.reason)
  let entry = pendingLists.get(key)
  if (!entry) {
    const controller = new AbortController()
    entry = { controller, subscribers: 0, promise: Promise.resolve().then(() => fetchList(controller.signal)) }
    const current = entry
    // 超量请求继续执行但不加入共享索引，限制筛选条件快速变化时的内存占用。
    if (pendingLists.size < 64) pendingLists.set(key, entry)
    entry.promise = entry.promise.finally(() => {
      if (pendingLists.get(key) === current) pendingLists.delete(key)
    })
  }
  const current = entry
  current.subscribers++
  return new Promise<T>((resolve, reject) => {
    let settled = false
    function finish(callback: () => void): void {
      if (settled) return
      settled = true
      signal?.removeEventListener('abort', abort)
      if (--current.subscribers === 0) {
        if (pendingLists.get(key) === current) pendingLists.delete(key)
        current.controller.abort()
      }
      callback()
    }
    function abort(): void { finish(() => reject(signal?.reason)) }
    signal?.addEventListener('abort', abort, { once: true })
    current.promise.then(value => finish(() => resolve(value as T)), error => finish(() => reject(error)))
  })
}

export function invalidateWorkbenchSnapshots(...families: string[]): void {
  if (!families.length) {
    revision++
    snapshots.clear()
    familyRevisions.clear()
    return
  }
  for (const family of families) familyRevisions.set(family, (familyRevisions.get(family) ?? 0) + 1)
  for (const [key, entry] of snapshots) {
    if (families.some(family => family === entry.family)) snapshots.delete(key)
  }
}

export async function revalidateWorkbenchList<T>(
  criteria: readonly unknown[],
  fetchList: (signal: AbortSignal) => Promise<T>,
  showSnapshot: (data: T) => void,
  isCurrent: () => boolean,
  isCacheable?: (data: T) => boolean,
  options?: { share: boolean; signal?: AbortSignal },
): Promise<T> {
  const key = JSON.stringify(criteria)
  const family = criteria[0]
  const previous = snapshots.get(key)
  if (previous && previous.expiresAt > Date.now() && isCurrent()) showSnapshot(previous.data as T)
  const requestRevision = revision
  const requestFamilyRevision = familyRevisions.get(family)
  const data = options?.share
    ? await fetchShared(`${revision}:${requestFamilyRevision ?? 0}:${key}`, fetchList, options.signal)
    : await fetchList(options?.signal ?? new AbortController().signal)
  if (requestRevision === revision && requestFamilyRevision === familyRevisions.get(family) && isCurrent() && (isCacheable?.(data) ?? true)) {
    snapshots.delete(key)
    snapshots.set(key, { family, data, expiresAt: Date.now() + SNAPSHOT_TTL_MS })
    if (snapshots.size > MAX_SNAPSHOTS) {
      const oldest = snapshots.keys().next().value
      if (oldest !== undefined) snapshots.delete(oldest)
    }
  }
  return data
}
