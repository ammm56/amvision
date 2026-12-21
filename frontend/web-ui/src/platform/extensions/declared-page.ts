import { i18n } from '@/platform/i18n'
import type { Context, ExtensionBinding, PanelHandle, View } from './types'

/** 纯声明页面只显示已知的授权引用，不输出任意对象、异常原文或图片内容。 */
function describeSelection(value: Record<string, unknown>, zh: boolean) {
  if (value.status !== 'selected') return zh ? '面板已关闭，未选择内容。' : 'Panel closed without a selection.'
  const selected = zh ? '已选择 ' : 'Selected '
  if (typeof value.deploymentId === 'string') return selected + value.deploymentId
  const ref = value.reference as { resource_id?: string; version?: number } | undefined
  if (ref?.resource_id) return selected + ref.resource_id + ' · v' + ref.version
  if (Array.isArray(value.bboxXyxy)) return selected + 'ROI [' + value.bboxXyxy.join(', ') + ']'
  return zh ? '已选择。' : 'Selected.'
}

export async function declaredPage(root: HTMLElement, ctx: Context, binding: ExtensionBinding): Promise<View> {
  const page = binding.page
  if (!page || !(page.open || page.panel)) throw new Error('缺少声明界面入口')
  const { open, panel: capability, options } = page
  const zh = i18n.global.locale.value.startsWith('zh')
  const messages = zh
    ? { missing: '未找到目标', cancelled: '已取消', conflict: '导航冲突', invalid: '页面参数无效', forbidden: '无权访问', unsupported: '未提供此页面', opened: '' }
    : { missing: 'Target not found', cancelled: 'Cancelled', conflict: 'Navigation conflict', invalid: 'Invalid page options', forbidden: 'Access denied', unsupported: 'Page unavailable', opened: '' }
  const wrapper = document.createElement('div')
  const slot = document.createElement('div')
  const button = document.createElement('button')
  const notice = document.createElement('span')
  button.type = 'button'
  button.textContent = page.title
  Object.assign(button.style, {
    padding: '6px 12px', border: '1px solid var(--am-border-strong)', borderRadius: 'var(--am-radius-sm)',
    background: 'var(--am-surface)', color: 'var(--am-text)', font: 'inherit', cursor: 'pointer',
  })
  notice.setAttribute('role', 'status')
  notice.style.marginInlineStart = '10px'
  notice.style.overflowWrap = 'anywhere'
  wrapper.append(slot, button, notice)
  root.append(wrapper)

  let disposed = false
  let panel: PanelHandle | undefined
  function dispose() {
    if (disposed) return
    disposed = true
    ctx.signal.removeEventListener('abort', dispose)
    button.removeEventListener('click', run)
    panel?.dispose()
    wrapper.remove()
  }
  function showError() {
    button.hidden = false
    button.textContent = zh ? '重试' : 'Retry'
    notice.textContent = zh ? '无法打开，请检查当前项目、权限和扩展配置。' : 'Check the current project, permissions and extension settings.'
  }
  async function run() {
    if (disposed || button.disabled || panel) return
    button.disabled = true
    notice.textContent = ''
    try {
      if (open) {
        const result = await ctx.host.openPage(open, options)
        if (!disposed) notice.textContent = messages[result.status]
        return
      }
      if (!capability) return
      button.hidden = true
      const handle = await ctx.host.mountPanel(capability, slot, options)
      if (disposed) { handle.dispose(); return }
      panel = handle
      void handle.result.then(result => {
        if (disposed || panel !== handle) return
        panel = undefined
        notice.textContent = describeSelection(result, zh)
        button.textContent = zh ? '重新打开面板' : 'Reopen panel'
        button.hidden = false
      }).catch(() => {
        if (disposed) return
        panel = undefined
        handle.dispose()
        showError()
      })
    } catch {
      if (!disposed) showError()
    } finally {
      button.disabled = false
    }
  }

  if (ctx.signal.aborted) dispose()
  else {
    ctx.signal.addEventListener('abort', dispose, { once: true })
    button.addEventListener('click', run)
    if (page.panel) await run()
  }
  return { update() {}, dispose }
}
