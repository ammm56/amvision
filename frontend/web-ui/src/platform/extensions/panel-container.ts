let nextPanelId = 0

// 宿主组件保留在 light DOM，复用工作台主题与组件样式。扩展仅提供布局位置。
export function panelContainer(root: HTMLElement, slot: HTMLElement) {
  const container = document.createElement('div')
  const tree = root.getRootNode()
  if (!(tree instanceof ShadowRoot)) {
    slot.append(container)
    return { container, present: () => container.parentElement === slot, remove: () => container.remove() }
  }
  const outlet = document.createElement('slot')
  outlet.name = container.slot = 'workbench-panel-' + ++nextPanelId
  slot.append(outlet)
  tree.host.append(container)
  return {
    container,
    present: () => outlet.parentElement === slot && container.parentElement === tree.host,
    remove() { container.remove(); outlet.remove() },
  }
}
