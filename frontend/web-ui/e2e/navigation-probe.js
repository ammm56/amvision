// 仅由隔离性能夹具注入；正常生产入口不引用，也不控制导航或读取账号数据。
(() => {
  if (!document.querySelector('meta[name="amvision-benchmark"]')
    || !['127.0.0.1', 'localhost'].includes(location.hostname)
    || ['', '5600', '5601', '6601'].includes(location.port)) return

  const routes = {
    '/projects': ['.project-toolbar', '.project-table tbody tr, .project-table-panel[aria-busy="false"] .project-empty'],
    '/tasks': ['.task-list .page-header', '.task-list table tbody tr, .task-list .empty-state'],
    '/datasets': ['.dataset-heading', '.dataset-catalog table tbody tr, .dataset-catalog-empty'],
    '/models': ['.model-ops-navigation', '.model-catalog__table tbody tr, .model-catalog__initial-empty'],
    '/deployments': ['.deployment-ops-navigation', '[data-deployment-id], .deployment-empty-card'],
    '/inference': ['.inf-nav', '.inf-canvas-stage .inf-viewer__empty'],
    '/workflows/apps': ['.app-list-toolbar', '.app-list-page table tbody tr, .app-list-empty'],
    '/workflows/graph': ['.workflow-graph-stage', '.workflow-graph-stage'],
    '/integrations/trigger-sources': ['.trigger-source-list__toolbar', '.trigger-source-list :is(tbody tr, .empty-state)'],
    '/custom-nodes': ['.custom-node-catalog__navigation', '.custom-node-catalog__table tbody tr, .custom-node-catalog .empty-state'],
  }
  const longTasks = []
  // 单独观察后台目录校验；快照提前显示后，请求可能晚于导航绘制记录完成。
  if (typeof PerformanceObserver !== 'undefined' && PerformanceObserver.supportedEntryTypes.includes('resource')) {
    new PerformanceObserver(list => {
      for (const item of list.getEntries()) {
        if (new URL(item.name).pathname !== '/api/v1/workflows/node-catalog') continue
        console.info('[amvision-catalog-resource] ' + JSON.stringify({
          durationMs: item.duration, transferBytes: item.transferSize,
          encodedBodyBytes: item.encodedBodySize, decodedBodyBytes: item.decodedBodySize,
          responseStatus: item.responseStatus,
        }))
      }
    }).observe({ type: 'resource', buffered: true })
  }
  if (typeof PerformanceObserver !== 'undefined' && PerformanceObserver.supportedEntryTypes.includes('longtask')) {
    new PerformanceObserver(list => {
      longTasks.push(...list.getEntries())
      if (longTasks.length > 500) longTasks.splice(0, longTasks.length - 500)
    }).observe({ type: 'longtask', buffered: true })
  }
  let generation = 0
  const visited = new Set([location.pathname])
  const visible = selector => Array.from(document.querySelectorAll(selector)).some(node =>
    node.getClientRects().length > 0 && getComputedStyle(node).visibility !== 'hidden',
  )
  // 直接打开和刷新从 navigationStart 计时，不能以自动化工具返回时间代替页面绘制。
  const initialPath = location.pathname
  const initialSelectors = routes[initialPath] ?? (
    /^\/datasets\/[^/]+\/versions\/[^/]+$/.test(initialPath)
      ? ['.dataset-version-workspace .dataset-heading', '.dataset-version-content[aria-busy="false"] .dataset-sample-image[aria-busy="false"] canvas']
      : undefined
  )
  if (initialSelectors) {
    let controlsMs
    let dataMs
    let readyFrames = 0
    const sampleInitial = () => {
      const now = performance.now()
      const expectedPath = initialPath === '/workflows/graph' ? '/workflows/graph/new' : initialPath
      if (location.pathname === expectedPath) {
        if (controlsMs === undefined && visible(initialSelectors[0])) controlsMs = now
        if (visible(initialSelectors[1])) {
          dataMs ??= now
          readyFrames++
        } else readyFrames = 0
      }
      if (readyFrames >= 2 || now >= 30_000) {
        const navigation = performance.getEntriesByType('navigation')[0]
        console.info('[amvision-initial-load] ' + JSON.stringify({
          path: initialPath, type: navigation?.type, controlsMs, dataMs, paintedMs: now,
          timeout: readyFrames < 2, visibility: document.visibilityState,
          resources: performance.getEntriesByType('resource').map(item => ({
            path: new URL(item.name).pathname, startMs: item.startTime,
            durationMs: item.duration, bytes: item.transferSize,
          })),
        }))
        return
      }
      requestAnimationFrame(sampleInitial)
    }
    requestAnimationFrame(sampleInitial)
  }
  document.addEventListener('click', event => {
    if (!(event.target instanceof Element)) return
    const link = event.target.closest('.app-sidebar a[href]')
    if (!link || event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
    const target = new URL(link.href)
    const selectors = routes[target.pathname]
    if (target.origin !== location.origin || !selectors || target.pathname === location.pathname) return
    const id = ++generation
    delete document.documentElement.dataset.benchmarkNavigationReady
    const documentFirstVisit = !visited.has(target.pathname)
    visited.add(target.pathname)
    const start = performance.now()
    const from = location.pathname
    const initialVisibility = document.visibilityState
    const expectedPath = target.pathname === '/workflows/graph' ? '/workflows/graph/new' : target.pathname
    let controlsMs
    let dataMs
    let skeletonMs = 0
    let lastFrame = start
    let previousSkeleton = false
    let readyFrames = 0
    const sample = () => {
      if (id !== generation) return
      const now = performance.now()
      if (previousSkeleton) skeletonMs += now - lastFrame
      previousSkeleton = visible('.page-loading__skeleton')
      lastFrame = now
      if (location.pathname === expectedPath) {
        if (controlsMs === undefined && visible(selectors[0])) controlsMs = now - start
        if (visible(selectors[1])) {
          dataMs ??= now - start
          readyFrames += 1
        } else readyFrames = 0
      }
      if ((controlsMs !== undefined && readyFrames >= 2) || now - start >= 30_000) {
        const resources = performance.getEntriesByType('resource').filter(item => item.startTime >= start && item.responseEnd <= now)
        document.documentElement.dataset.benchmarkNavigationReady = expectedPath
        console.info('[amvision-navigation] ' + JSON.stringify({
          id, from, to: expectedPath, documentFirstVisit, controlsMs, dataMs, paintedMs: now - start, skeletonMs,
          visibleDataRows: [...document.querySelectorAll(selectors[1])].filter(node =>
            node.matches('tr, [data-deployment-id]') && node.getClientRects().length > 0,
          ).length,
          timeout: readyFrames < 2, visibility: initialVisibility, endVisibility: document.visibilityState,
          resourceCount: resources.length, transferBytes: resources.reduce((sum, item) => sum + item.transferSize, 0),
          longTaskMs: longTasks.reduce((sum, item) => sum + Math.max(0, Math.min(now, item.startTime + item.duration) - Math.max(start, item.startTime)), 0),
          resources: performance.getEntriesByType('resource').filter(item => item.responseEnd >= start && item.responseEnd <= now).map(item => ({
            path: new URL(item.name).pathname, kind: item.initiatorType, startMs: item.startTime - start,
            durationMs: item.duration, bytes: item.transferSize,
          })),
        }))
        return
      }
      requestAnimationFrame(sample)
    }
    requestAnimationFrame(sample)
  }, { capture: true })
  console.info('[amvision-navigation-ready] production fixture observer installed')
})()
