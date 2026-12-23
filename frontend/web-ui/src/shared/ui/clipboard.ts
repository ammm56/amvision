/** 仅用于用户点击复制。内嵌浏览器可能没有异步剪贴板接口或无法聚焦文档。 */
export async function copyPlainText(value: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(value)
    return
  } catch (error) {
    if (!document.execCommand) throw error
  }

  // 保持在当前抽屉的焦点范围内，复制后立即恢复焦点。
  const active = document.activeElement
  const field = document.createElement('textarea')
  field.readOnly = true
  field.value = value
  field.style.cssText = 'position:fixed;top:0;left:0;opacity:0;pointer-events:none'
  const parent = active?.parentElement && active !== document.body ? active.parentElement : document.body
  parent.appendChild(field)
  try {
    field.select()
    if (!document.execCommand('copy')) throw new Error('Copy failed')
  } finally {
    field.remove()
    if (active instanceof HTMLElement) active.focus({ preventScroll: true })
  }
}
