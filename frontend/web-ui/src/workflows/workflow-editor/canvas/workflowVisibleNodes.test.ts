import { describe, expect, it, vi } from 'vitest'
import { visibleWorkflowNodes, workflowVisibleRect } from './workflowVisibleNodes'

describe('workflow viewport rendering', () => {
  it('converts translated and zoomed viewport with a fixed screen margin', () => {
    expect(workflowVisibleRect(200, -100, 2, 1000, 600)).toEqual({ left: -180, top: -30, right: 480, bottom: 430 })
    expect(workflowVisibleRect(0, 0, 1, 1, 600)).toBeNull()
    expect(workflowVisibleRect(0, 0, 0, 1000, 600)).toBeNull()
  })

  it('retains intersecting tall nodes, pinned nodes, and original document objects', () => {
    const nodes = [
      { node: { node_id: 'visible' }, x: 0, y: 0, width: 100 },
      { node: { node_id: 'tall' }, x: 100, y: -1000, width: 100 },
      { node: { node_id: 'left' }, x: -101, y: 0, width: 100 },
      { node: { node_id: 'below' }, x: 0, y: 601, width: 100 },
      { node: { node_id: 'editing' }, x: 2000, y: 2000, width: 100 },
    ]
    const readHeight = vi.fn(node => node.node.node_id === 'tall' ? 1100 : 100)
    const visible = visibleWorkflowNodes(nodes, { left: 0, top: 0, right: 1000, bottom: 600 }, new Set(['editing']), readHeight)
    expect(visible).toEqual([nodes[0], nodes[1], nodes[4]])
    expect(visible[0]).toBe(nodes[0])
    expect(nodes).toHaveLength(5)
    expect(readHeight).toHaveBeenCalledTimes(2)
    expect(visibleWorkflowNodes(nodes, null, new Set(), readHeight)).toBe(nodes)
  })
})
