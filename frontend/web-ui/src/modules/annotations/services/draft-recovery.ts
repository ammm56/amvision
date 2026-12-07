import type { Draft } from './annotation.service'

export interface RecoveryCopy { revision: number; rulesRevision?: number; base?: Draft; draft: Draft }
const pending = new Map<string, Promise<unknown>>()
// 同一副本的写入和清理串行，避免较晚完成的写入复活已保存内容。
function serial<T>(key: string, action: () => Promise<T>): Promise<T> {
  const work = (pending.get(key) ?? Promise.resolve()).catch(() => {}).then(action)
  pending.set(key, work)
  void work.finally(() => { if (pending.get(key) === work) pending.delete(key) }).catch(() => {})
  return work
}
async function database(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open('amvision-annotation-recovery', 1)
    request.onupgradeneeded = () => request.result.createObjectStore('drafts')
    request.onsuccess = () => resolve(request.result)
    request.onerror = () => reject(request.error)
    request.onblocked = () => reject(new Error('本地恢复数据库暂不可用'))
  })
}
async function operation<T>(mode: IDBTransactionMode, action: (store: IDBObjectStore) => IDBRequest<T>): Promise<T> {
  const db = await database()
  try {
    return await new Promise<T>((resolve, reject) => {
      const tx = db.transaction('drafts', mode), request = action(tx.objectStore('drafts'))
      tx.oncomplete = () => resolve(request.result)
      tx.onabort = () => reject(tx.error ?? new Error('本地恢复副本写入失败'))
      tx.onerror = () => reject(tx.error)
    })
  } finally { db.close() }
}
export const readRecovery = (key: string): Promise<RecoveryCopy | null> => serial(key, async () => {
  if (typeof indexedDB === 'undefined') return JSON.parse(localStorage.getItem(key) ?? 'null')
  const stored = await operation('readonly', store => store.get(key)) as RecoveryCopy | undefined
  if (stored) return stored
  const legacy = localStorage.getItem(key)
  if (!legacy) return null
  const copy = JSON.parse(legacy) as RecoveryCopy
  await operation('readwrite', store => store.put(copy, key))
  localStorage.removeItem(key)
  return copy
})
export const writeRecovery = (key: string, value: RecoveryCopy): Promise<void> => {
  const copy: RecoveryCopy = JSON.parse(JSON.stringify(value))
  return serial(key, async () => {
    if (typeof indexedDB === 'undefined') localStorage.setItem(key, JSON.stringify(copy))
    else await operation('readwrite', store => store.put(copy, key))
  })
}
export const removeRecovery = (key: string): Promise<void> => serial(key, async () => {
  if (typeof indexedDB !== 'undefined') await operation('readwrite', store => store.delete(key))
  localStorage.removeItem(key)
})
