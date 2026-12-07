// 仅供回环地址上的隔离生产构建测量；不读取或修改编辑器状态。
(() => {
  if (!document.querySelector('meta[name="amvision-benchmark"]')
    || !['127.0.0.1', 'localhost'].includes(location.hostname)
    || ['', '5600', '5601', '6601'].includes(location.port)) return
  const tasks = []
  if (PerformanceObserver.supportedEntryTypes.includes('longtask')) {
    new PerformanceObserver(list => tasks.push(...list.getEntries()))
      .observe({ type: 'longtask', buffered: true })
  }
  function measure(count, start, mode) {
    delete document.documentElement.dataset.benchmarkGraphReady
    let readyFrames = 0
    let firstReadyMs
    const frame = () => {
      const now = performance.now()
      const nodes = document.querySelectorAll('.workflow-graph-node').length
      const stage = document.querySelector('.workflow-graph-stage')
      const logicalNodes = Number(stage?.getAttribute('data-node-count') ?? nodes)
      const links = document.querySelectorAll('.workflow-graph-link').length
      const refresh = [...document.querySelectorAll('.workflow-graph-toolbar button')]
        .find(button => button.textContent.trim() === '刷新')
      // 裁剪后挂载数小于文档节点数；仍要求完整文档、全部连线和可用工具栏。
      const ready = logicalNodes === count && nodes > 0 && links === count * 0.9 && refresh && !refresh.disabled && stage?.getAttribute('aria-busy') !== 'true'
      if (ready) { firstReadyMs ??= now - start; readyFrames++ } else readyFrames = 0
      if (readyFrames >= 2 || now - start > 60_000) {
        document.documentElement.dataset.benchmarkGraphReady = String(count)
        console.info('[amvision-graph-load] ' + JSON.stringify({
          count, mode, firstReadyMs, paintedMs: now - start, nodes, logicalNodes, links,
          timeout: readyFrames < 2, visibility: document.visibilityState,
          longTaskMs: tasks.reduce((sum, task) => sum + Math.max(0, Math.min(now, task.startTime + task.duration) - Math.max(start, task.startTime)), 0),
          resources: performance.getEntriesByType('resource')
            .filter(item => item.responseEnd >= start && item.responseEnd <= now)
            .map(item => ({ path: new URL(item.name).pathname, durationMs: item.duration })),
        }))
      } else requestAnimationFrame(frame)
    }
    requestAnimationFrame(frame)
  }
  // 只观察真实 UI 输入，不合成事件或读取 Vue 内部状态。
  function nodeIdentity(element) {
    return element.querySelector('[data-node-id]')?.getAttribute('data-node-id') ?? null
  }
  function interactionResult(kind, start, extra) {
    const end = performance.now()
    console.info('[amvision-graph-interaction] ' + JSON.stringify({
      kind, count: document.querySelectorAll('.workflow-graph-node').length,
      elapsedMs: end - start, visibility: document.visibilityState, ...extra,
      longTaskMs: tasks.reduce((sum, task) => sum + Math.max(0, Math.min(end, task.startTime + task.duration) - Math.max(start, task.startTime)), 0),
    }))
  }
  document.addEventListener('input', event => {
    const field = event.target
    if (!(field instanceof HTMLInputElement || field instanceof HTMLTextAreaElement)) return
    const node = field.closest('.workflow-graph-node')
    if (!node) return
    const start = performance.now()
    requestAnimationFrame(() => requestAnimationFrame(() => {
      interactionResult('parameter-input', start, { nodeId: nodeIdentity(node), inputType: field.type })
    }))
  }, { capture: true })
  document.addEventListener('mousedown', event => {
    const target = event.target instanceof Element ? event.target : null
    const node = target?.closest('.workflow-graph-node')
    if (!node || !target.closest('.workflow-graph-node__title') || event.button !== 0) return
    const start = performance.now()
    const initial = { left: node.style.left, top: node.style.top }
    const intervals = []
    let previous = start
    let moves = 0
    let stopped = false
    const frame = () => {
      const now = performance.now()
      intervals.push(now - previous)
      previous = now
      if (!stopped) requestAnimationFrame(frame)
    }
    const move = () => { moves++ }
    const finish = () => {
      if (stopped) return
      stopped = true
      document.removeEventListener('mousemove', move, true)
      document.removeEventListener('mouseup', finish, true)
      window.removeEventListener('blur', finish)
      requestAnimationFrame(() => requestAnimationFrame(() => {
        interactionResult('node-drag', start, {
          nodeId: nodeIdentity(node), moves, intervalsMs: intervals,
          initial, final: { left: node.style.left, top: node.style.top },
        })
      }))
    }
    document.addEventListener('mousemove', move, true)
    document.addEventListener('mouseup', finish, true)
    window.addEventListener('blur', finish)
    requestAnimationFrame(frame)
  }, { capture: true })
  const direct = location.pathname.match(/^\/workflows\/graph\/apps\/benchmark-graph-(50|200|500)$/)
  if (direct) measure(Number(direct[1]), 0, 'document')
  document.addEventListener('click', event => {
    const detail = location.pathname.match(/^\/workflows\/apps\/benchmark-graph-(50|200|500)$/)
    const button = event.target instanceof Element ? event.target.closest('button') : null
    if (detail && button?.textContent.trim() === '编辑流程') measure(Number(detail[1]), performance.now(), 'editor-navigation')
  }, { capture: true })
})()
