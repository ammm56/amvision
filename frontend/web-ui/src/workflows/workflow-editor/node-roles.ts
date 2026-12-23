/** 优先读取 SDK 声明。无目录的发布快照按官方包标识解析。 */
type Definition = { metadata?: Record<string, unknown>; capability_tags?: readonly string[] } | null

export function displayRole(id: string, definition?: Definition): string {
  const declared = definition?.metadata?.display_v1
  if (declared && typeof declared === 'object' && 'renderer' in declared && typeof declared.renderer === 'string') {
    return declared.renderer
  }
  return id.startsWith('custom.amvar.ui.') ? id.slice('custom.amvar.ui.'.length) : ''
}

export function serviceRole(id: string, definition?: Definition): string {
  const operation = definition?.metadata?.operation_v1
  if (typeof operation === 'string' && operation.startsWith('system.')) return operation.slice(7)
  return id.startsWith('custom.amvar.system.') ? id.slice('custom.amvar.system.'.length) : ''
}
