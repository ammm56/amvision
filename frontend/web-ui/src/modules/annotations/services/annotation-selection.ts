function selectionKey(user: string, job: string, scope: string) {
  return 'annotations.selection.' + JSON.stringify([user, job, scope])
}

/** 在当前标签页保存指定样本，路由只携带范围标识。 */
export function storeAnnotationSelection(user: string | undefined, job: string, ids: string[]) {
  if (!user || !job || !ids.length) return null
  try {
    const scope = crypto.randomUUID()
    sessionStorage.setItem(selectionKey(user, job, scope), JSON.stringify(ids))
    return scope
  } catch {
    return null
  }
}

/** 只读取当前账号和作业的范围。无效范围返回空选择。 */
export function readAnnotationSelection(user: string | undefined, job: string, scope: unknown): string[] {
  if (!user || !job || typeof scope !== 'string' || !scope) return []
  try {
    const ids: unknown = JSON.parse(sessionStorage.getItem(selectionKey(user, job, scope)) ?? 'null')
    return Array.isArray(ids) && ids.every(id => typeof id === 'string' && id.length > 0) ? ids : []
  } catch {
    return []
  }
}
