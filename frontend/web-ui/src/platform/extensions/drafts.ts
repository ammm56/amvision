import type { ExtensionBinding, Snapshot } from './types'

/** 只保留少量当前授权下的表单输入。浏览器重载、换项目或退出后不保留。 */
const drafts = new Map<string, { schema: string; body: string; expires: number }>()
const LIMIT = 32
const LIFETIME = 30 * 60_000

export function clearDrafts() {
  drafts.clear()
}

export function draftSlot(binding: ExtensionBinding, projectId: string, input: object, authorization = '') {
  const { applicationId, documentId, nodeId } = input as Snapshot
  const enabled = binding.kind === 'page' ||
    (['inspector', 'parameterEditor'].includes(binding.kind) && Boolean(applicationId && nodeId))
  const key = JSON.stringify([authorization, projectId, binding.packId, binding.backendDigest, binding.kind,
    binding.pageId, applicationId, documentId, nodeId, binding.nodeType, binding.parameter])
  return {
    read(schema: string): Snapshot | null {
      const item = drafts.get(key)
      if (!enabled || !item || item.schema !== schema) return null
      if (item.expires <= performance.now()) {
        drafts.delete(key)
        return null
      }
      return JSON.parse(item.body)
    },
    write(schema: string, data: Snapshot | null) {
      if (!enabled || typeof schema !== 'string' || !schema || schema.length > 96) return false
      if (data === null) {
        if (drafts.get(key)?.schema === schema) drafts.delete(key)
        return true
      }
      if (typeof data !== 'object' || Array.isArray(data)) return false
      const body = JSON.stringify(data)
      if (new TextEncoder().encode(body).length > 16 * 1024) return false
      drafts.delete(key)
      if (drafts.size >= LIMIT) drafts.delete(drafts.keys().next().value!)
      drafts.set(key, { schema, body, expires: performance.now() + LIFETIME })
      return true
    },
    drop: () => { drafts.delete(key) },
  }
}
