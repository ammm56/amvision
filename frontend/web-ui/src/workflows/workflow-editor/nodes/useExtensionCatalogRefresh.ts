import { watch, type Ref } from 'vue'
import { extensionCatalog, type ExtensionCatalog } from '@/platform/extensions/runtime'
import { getWorkflowNodeCatalog } from '../services/node-catalog.service'
import type { WorkflowGraphNode, WorkflowNodeCatalogResponse } from '../types'
import type { WorkflowGraphNodeView } from './useWorkflowGraphNodeViews'

interface CatalogOptions {
  nodeCatalog: Ref<WorkflowNodeCatalogResponse | null>
  graphNodes: Ref<WorkflowGraphNodeView[]>
  buildGraphNodeView: (node: WorkflowGraphNode, index: number, positions: Map<string, { x: number; y: number }>) => WorkflowGraphNodeView
  invalidate: () => void
  isPreviewNode?: (nodeId: string) => boolean
  report: (message: string) => void
}

/** 保留画布对象、位置、草稿和连线，只重新绑定变动的定义与端口。 */
export function rebindCatalog(options: CatalogOptions, next: WorkflowNodeCatalogResponse) {
  const definitions = new Map(next.node_definitions.map(item => [item.node_type_id, item]))
  options.nodeCatalog.value = next
  let changed = false
  options.graphNodes.value.forEach((view, index) => {
    const current = definitions.get(view.node.node_type_id) ?? null
    if (JSON.stringify(current) === JSON.stringify(view.definition)) return
    const { definition, title, inputs, outputs } = options.buildGraphNodeView(view.node, index, new Map())
    Object.assign(view, { definition, title, inputs, outputs })
    if (options.isPreviewNode?.(view.node.node_id) !== false) changed = true
  })
  return changed
}

export function useExtensionCatalogRefresh(options: CatalogOptions) {
  // 服务端撤销先于详细目录的网络请求。失效时保留画布和草稿，禁止继续按旧定义编辑或运行。
  function removeUnavailable(catalog: ExtensionCatalog | null) {
    const current = options.nodeCatalog.value
    if (!current) return
    const active = new Map(catalog?.nodes.map(item => [item.node_type_id, item]))
    const definitions = current.node_definitions.filter(item => {
      if (!item.node_pack_id) return true
      const next = active.get(item.node_type_id)
      return next?.node_pack_id === item.node_pack_id && next.node_pack_version === item.node_pack_version
    })
    if (definitions.length !== current.node_definitions.length &&
        rebindCatalog(options, { ...current, node_definitions: definitions })) options.invalidate()
  }
  // v1 合并了内建节点、动态参数选项和端口定义。目录切换时重新解析，避免拿旧图重新初始化文档。
  watch(() => {
    const catalog = extensionCatalog.value
    return catalog ? JSON.stringify([catalog.authorization, catalog.nodes]) : ''
  }, (_, __, onCleanup) => {
    const previous = options.nodeCatalog.value
    if (!previous || !extensionCatalog.value) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    let delay = 2000
    onCleanup(() => { clearTimeout(timer); controller.abort() })
    const current = () => !controller.signal.aborted && options.nodeCatalog.value === previous
    async function refresh() {
      if (!current()) return
      try {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)])
        const next = await getWorkflowNodeCatalog({}, signal)
        if (!current()) return
        if (rebindCatalog(options, next)) options.invalidate()
        removeUnavailable(extensionCatalog.value)
      } catch {
        if (!current()) return
        if (delay === 2000) options.report('节点目录更新失败，工作台会自动重试。')
        timer = setTimeout(refresh, delay)
        delay = Math.min(delay * 2, 30_000)
      }
    }
    void refresh()
  })
  watch(extensionCatalog, (next, previous) => {
    if (!previous) return
    const affected = options.graphNodes.value.some(({ definition, node }) => {
      if (options.isPreviewNode?.(node.node_id) === false) return false
      const pack = definition?.node_pack_id
      if (!pack) return false
      const before = previous.extensions[pack]
      const after = next?.extensions[pack]
      return !next || previous.authorization !== next.authorization || before?.activation !== after?.activation ||
        before?.ui_digest !== after?.ui_digest || before?.backend_digest !== after?.backend_digest
    })
    if (affected) options.invalidate()
    removeUnavailable(next)
  }, { flush: 'sync' })
}
