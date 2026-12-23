/** 新目录按 SDK 声明读取，旧发布快照没有 metadata 时仅解析既有类型。 */
/** 旧图可读取历史定义，禁用独立包时也不重新开放旧实现供新建。 */
export function isLegacyOperation(id: string): boolean {
  return id.startsWith('core.service.') || (
    id.startsWith('core.io.') && ['image-preview', 'table-preview', 'value-display', 'value-preview', 'frame-window-preview'].includes(displayRole(id))
  )
}

type Definition = { metadata?: Record<string, unknown>; capability_tags?: readonly string[] } | null

export function displayRole(id: string, definition?: Definition): string {
  const declared = definition?.metadata?.display_v1
  if (declared && typeof declared === 'object' && 'renderer' in declared && typeof declared.renderer === 'string') {
    return declared.renderer
  }
  return id.startsWith('core.io.') ? id.slice('core.io.'.length) : ''
}

export function serviceRole(id: string, definition?: Definition): string {
  const operation = definition?.metadata?.operation_v1
  if (typeof operation === 'string' && operation.startsWith('system.')) return operation.slice(7)
  return id.startsWith('core.service.') ? id.slice('core.service.'.length) : ''
}
