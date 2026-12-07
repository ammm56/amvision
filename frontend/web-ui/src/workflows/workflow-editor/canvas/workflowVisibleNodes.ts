export interface WorkflowVisibleRect {
  left: number
  top: number
  right: number
  bottom: number
}

/** 屏幕边缘预留固定像素，缩放后仍能提前挂载即将进入视口的节点。 */
export function workflowVisibleRect(x: number, y: number, scale: number, width: number, height: number): WorkflowVisibleRect | null {
  if (width <= 1 || height <= 1 || scale <= 0 || ![x, y, scale, width, height].every(Number.isFinite)) return null
  const margin = 160
  return { left: (-x - margin) / scale, top: (-y - margin) / scale, right: (width - x + margin) / scale, bottom: (height - y + margin) / scale }
}

/** 只裁剪节点视图，文档、连线及缩略图继续使用完整数据。 */
export function visibleWorkflowNodes<Node extends { node: { node_id: string }; x: number; y: number; width: number }>(
  nodes: Node[], rect: WorkflowVisibleRect | null | undefined, pinned: ReadonlySet<string>, readHeight: (node: Node) => number,
): Node[] {
  if (!rect) return nodes
  return nodes.filter(node => pinned.has(node.node.node_id) || (
    node.x <= rect.right && node.x + node.width >= rect.left
    && node.y <= rect.bottom && node.y + readHeight(node) >= rect.top
  ))
}
