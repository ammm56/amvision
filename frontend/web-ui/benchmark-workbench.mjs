import { parseArgs } from 'node:util'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium } from 'playwright'

const { values } = parseArgs({
  options: {
    url: { type: 'string', default: 'http://127.0.0.1:15600' },
    mode: { type: 'string', default: 'browser' },
    rounds: { type: 'string', default: '3' },
    samples: { type: 'string' },
    routes: { type: 'string' },
    concurrency: { type: 'string', default: '1' },
    'compare-url': { type: 'string' },
    'deployment-fixture': { type: 'string' },
    'status-concurrency': { type: 'string' },
    'inference-scenario': { type: 'string', default: 'both' },
    'permissions-delay': { type: 'string' },
    width: { type: 'string' },
  },
})

function benchmarkOrigin(url) {
  const parsed = new URL(url)
  if (parsed.protocol !== 'http:' || !['127.0.0.1', 'localhost'].includes(parsed.hostname)
    || !parsed.port || ['5600', '5601', '6601'].includes(parsed.port)) {
    throw new Error('Use an isolated loopback service on a dedicated port')
  }
  return parsed.origin
}

const origin = benchmarkOrigin(values.url)
const compareOrigin = values['compare-url'] ? benchmarkOrigin(values['compare-url']) : undefined
const selectedRoutes = values.routes?.split(',').map(name => name.trim())
const fixture = values['deployment-fixture']
const deploymentIds = fixture ? JSON.parse(await readFile(join(fixture, 'deployment-ids.json'), 'utf8')) : []
const fixtureImage = fixture ? join(fixture, 'input.png') : undefined
const deploymentId = deploymentIds.at(-1)
const fixtureDeploymentName = 'Benchmark deployment 25'
const requestMetrics = new WeakMap()

function resetRequestMetrics(page) {
  requestMetrics.set(page, { requests: new WeakSet(), started: 0, completed: 0, failed: 0 })
}

const routes = {
  projects: ['/projects', '.project-workspace .project-table-panel'],
  tasks: ['/tasks', '.task-list :is(table, .empty-state)'],
  datasets: ['/datasets', '.dataset-workspace .dataset-heading'],
  models: ['/models', '.model-workspace .model-ops-navigation'],
  deployments: ['/deployments', fixture ? '[data-deployment-id]' : '.deployment-ops-navigation'],
  inference: ['/inference', fixture ? '.inf-deploy-select__trigger[title]' : '.inf-page .inf-nav'],
  apps: ['/workflows/apps', '.app-list-toolbar'],
  graph: ['/workflows/graph/new', '.workflow-graph-stage', '/workflows/graph'],
  integrations: ['/integrations/trigger-sources', '.trigger-source-list__toolbar'],
  nodes: ['/custom-nodes', '.custom-node-catalog__navigation'],
  settings: ['/settings?category=services', '.settings-services-overview .settings-service-item', '/settings', /运行状态|Service status/i],
  about: ['/settings', '.settings-metadata-grid a'],
}

const navigationSelectors = {
  projects: ['.project-toolbar', '.project-table tbody tr, .project-table-panel[aria-busy="false"] .project-empty'],
  tasks: ['.task-list .page-header', '.task-list table tbody tr, .task-list .empty-state'],
  datasets: ['.dataset-heading', '.dataset-catalog table tbody tr'],
  models: ['.model-ops-navigation', '.model-catalog__table tbody tr, .model-catalog__initial-empty'],
  deployments: ['.deployment-ops-navigation', '[data-deployment-id], .deployment-empty-card'],
  inference: ['.inf-nav', fixture ? '.inf-deploy-select__trigger[title]' : '.inf-canvas-stage .inf-viewer__empty'],
  apps: ['.app-list-toolbar', '.app-list-page .paged-list table tbody tr, .app-list-page .paged-list .app-list-empty'],
  integrations: ['.trigger-source-list__toolbar', '.trigger-source-list .paged-list :is(tbody tr, .empty-state)'],
  nodes: ['.custom-node-catalog__navigation', '.custom-node-catalog__table tbody tr'],
  settings: ['.settings-workspace__navigation, .settings-panel__heading', '.settings-services-overview .settings-service-item'],
}

async function startNavigationMeasurement(link, path, controls, data) {
  await link.evaluate((element, { path, controls, data }) => {
    window.benchmarkNavigation = null
    element.addEventListener('click', () => {
      const start = performance.now()
      let visibleControls
      let visibleData
      let lastFrame = start
      let skeletonMs = 0
      let priorSkeleton = false
      const visible = selector => Array.from(document.querySelectorAll(selector)).some(node =>
        node.getClientRects().length && getComputedStyle(node).visibility === 'visible',
      )
      const sample = () => {
        const now = performance.now()
        if (priorSkeleton) skeletonMs += Math.max(0, now - lastFrame)
        priorSkeleton = visible('.page-loading__skeleton')
        lastFrame = now
        if (location.pathname + location.search === path) {
          if (visibleControls === undefined && visible(controls)) visibleControls = now - start
          if (data && visibleData === undefined && visible(data)) visibleData = now - start
        }
        if (visibleControls !== undefined && (!data || visibleData !== undefined)) {
          window.benchmarkNavigation = { controlsMs: visibleControls, firstDataMs: visibleData ?? visibleControls, skeletonMs }
        } else if (now - start < 30_000) requestAnimationFrame(sample)
      }
      requestAnimationFrame(sample)
    }, { once: true, capture: true })
  }, { path, controls, data })
}

function positiveInteger(value) {
  const number = Number(value)
  if (!Number.isSafeInteger(number) || number <= 0) throw new Error('Sample counts must be positive integers')
  return number
}

function percentiles(values) {
  const sorted = [...values].sort((left, right) => left - right)
  const result = {}
  for (const percentile of [50, 95, 99]) {
    const index = Math.ceil(sorted.length * percentile / 100) - 1
    result[`p${percentile}`] = Math.round(sorted[index] * 100) / 100
  }
  return result
}

function summarize(rounds) {
  const metrics = Object.keys(rounds[0][0])
  return Object.fromEntries(metrics.map(metric => {
    const distribution = rounds.map(round => percentiles(round.map(sample => sample[metric])))
    const median = Object.fromEntries(['p50', 'p95', 'p99'].map(key => [
      key, percentiles(distribution.map(round => round[key])).p50,
    ]))
    return [metric, { ...median, rounds: distribution }]
  }))
}

async function runRounds(sample, rounds, count, concurrency = 1, onRound) {
  const result = []
  const throughput = []
  for (let round = 0; round < rounds; round++) {
    const current = []
    const start = performance.now()
    for (let index = 0; index < count; index += concurrency) {
      const batch = Array.from({ length: Math.min(concurrency, count - index) }, sample)
      current.push(...await Promise.all(batch))
    }
    throughput.push(count / ((performance.now() - start) / 1000))
    result.push(current)
    onRound?.(round + 1, rounds)
  }
  return { ...summarize(result), samplesPerSecond: percentiles(throughput).p50 }
}

function compareSamples(sample) {
  let pairs = 0
  return async () => {
    if (!compareOrigin) return sample(origin)
    const baseline = [origin, 'baseline']
    const candidate = [compareOrigin, 'candidate']
    const order = pairs++ % 2 === 0 ? [baseline, candidate] : [candidate, baseline]
    const result = {}
    for (const [base, label] of order) {
      const metrics = await sample(base)
      for (const [metric, value] of Object.entries(metrics)) result[`${label}.${metric}`] = value
    }
    return result
  }
}

async function readResponse(base, path, token, accepted = [200]) {
  const start = performance.now()
  const response = await fetch(base + path, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    signal: AbortSignal.timeout(30_000),
  })
  const bytes = await response.arrayBuffer()
  if (!accepted.includes(response.status)) throw new Error(`${path} returned ${response.status}`)
  return { latencyMs: performance.now() - start, responseBytes: bytes.byteLength }
}

function readWebSocket(base) {
  const start = performance.now()
  return new Promise((resolve, reject) => {
    const socket = new WebSocket(base.replace(/^http:/, 'ws:') + '/ws/v1/system/events')
    const timeout = setTimeout(() => {
      socket.close()
      reject(new Error('WebSocket first event timed out'))
    }, 5000)
    socket.addEventListener('error', () => {
      clearTimeout(timeout)
      reject(new Error('WebSocket connection failed'))
    }, { once: true })
    socket.addEventListener('message', event => {
      const latencyMs = performance.now() - start
      clearTimeout(timeout)
      socket.close()
      try {
        if (JSON.parse(event.data).event_type !== 'system.connected') throw new Error('Unexpected WebSocket first event')
        resolve({ latencyMs, responseBytes: Buffer.byteLength(event.data) })
      } catch (error) {
        reject(error)
      }
    }, { once: true })
  })
}

async function measureApi(rounds, count, concurrency) {
  const tokens = new Map()
  for (const base of [origin, compareOrigin].filter(Boolean)) {
    const config = await (await fetch(base + '/runtime-config.json')).json()
    tokens.set(base, config.auth?.defaultUserToken)
  }
  const endpoints = {
    status: '/system/status',
    bootstrap: '/system/bootstrap?include_devices=false',
    me: '/system/me',
    projects: '/projects?limit=20',
    projectSummaries: '/projects?limit=20&include_summary=true',
    diagnostics: '/system/diagnostics',
    serviceDiagnostics: '/system/diagnostics?include_devices=false',
    websocket: null,
  }
  const results = {}
  for (const name of selectedRoutes ?? []) {
    if (!Object.hasOwn(endpoints, name)) throw new Error(`Unknown endpoint: ${name}`)
  }
  for (const [name, path] of Object.entries(endpoints)) {
    if (selectedRoutes && !selectedRoutes.includes(name)) continue
    const sample = compareSamples(path
      ? base => readResponse(base, '/api/v1' + path, name === 'status' ? undefined : tokens.get(base), name === 'status' ? [200, 503] : [200])
      : readWebSocket)
    for (let index = 0; index < 5; index++) await sample()
    results[name] = await runRounds(sample, rounds, count, concurrency)
  }
  return results
}

async function readBrowserMetrics(page, includeDocument) {
  const timing = await page.evaluate(includeDocument => {
    const resources = performance.getEntriesByType('resource')
    const navigation = performance.getEntriesByType('navigation')[0]
    const scripts = resources.filter(entry => /\.m?js$/.test(new URL(entry.name).pathname))
    return {
      transferBytes: resources.reduce((total, entry) => total + entry.transferSize, includeDocument ? navigation?.transferSize ?? 0 : 0),
      jsBytes: scripts.reduce((total, entry) => total + entry.encodedBodySize, 0),
      apiRequests: resources.filter(entry => new URL(entry.name).pathname.startsWith('/api/')).length,
      longTaskMs: window.benchmarkLongTaskMs,
    }
  }, includeDocument)
  const requests = requestMetrics.get(page)
  return {
    ...timing,
    apiRequestsStarted: requests.started,
    apiRequestsCompleted: requests.completed,
    apiRequestsFailed: requests.failed,
    apiRequestsPending: requests.started - requests.completed - requests.failed,
  }
}

async function waitForPage(page, path, selector) {
  await page.waitForURL(url => url.pathname + url.search === path, { timeout: 30_000 })
  await page.locator(selector).first().waitFor({ state: 'visible', timeout: 30_000 })
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
}

const deploymentPath = id => `/api/v1/models/detection/deployment-instances/${id}`

async function fixtureResponse(base, path, token, options = {}, timeoutMs = 30_000) {
  return fetch(base + path, {
    ...options,
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    signal: AbortSignal.timeout(timeoutMs),
  })
}

async function fixtureJson(base, path, token, options, timeoutMs) {
  const response = await fixtureResponse(base, path, token, options, timeoutMs)
  if (!response.ok) throw new Error(`${path} returned ${response.status}`)
  return response.json()
}

async function warmFixture(base, token) {
  const path = deploymentPath(deploymentId) + '/sync/'
  for (let attempt = 0; attempt < 60; attempt++) {
    const status = await fixtureJson(base, path + 'status', token)
    if (status.process_state !== 'running') {
      const started = await fixtureResponse(base, path + 'start', token, { method: 'POST' }, 90_000)
      await started.arrayBuffer()
      if (!started.ok) {
        await new Promise(resolve => setTimeout(resolve, 1000))
        continue
      }
    }
    const health = await fixtureJson(base, path + 'warmup', token, { method: 'POST' }, 90_000)
    if (health.healthy_instance_count > 0 && health.warmed_instance_count > 0) return
    await new Promise(resolve => setTimeout(resolve, 1000))
  }
  throw new Error(`Benchmark deployment did not warm up on ${base}`)
}

async function measureInference(rounds, count, statusConcurrency) {
  const scenario = values['inference-scenario']
  if (!['both', 'idle', 'mixed', 'mixed-health'].includes(scenario)) {
    throw new Error(`Unknown inference scenario: ${scenario}`)
  }
  const tokens = new Map()
  for (const base of [origin, compareOrigin].filter(Boolean)) {
    const config = await fixtureJson(base, '/runtime-config.json')
    const token = config.auth?.defaultUserToken
    tokens.set(base, token)
    await warmFixture(base, token)
  }
  const input = new Blob([await readFile(fixtureImage)], { type: 'image/png' })
  const path = deploymentPath(deploymentId) + '/infer'
  let expectedResult
  async function infer(base, preview = false) {
    const form = new FormData()
    form.set('input_image', input, 'input.png')
    form.set('model_type', 'yolov8')
    form.set('score_threshold', '0.01')
    form.set('save_result_image', 'false')
    form.set('return_preview_image_base64', String(preview))
    const start = performance.now()
    const output = await fixtureJson(base, path, tokens.get(base), { method: 'POST', body: form })
    const latencyMs = performance.now() - start
    const result = JSON.stringify([
      output.model_version_id, output.model_build_id, output.image_width, output.image_height, output.labels, output.detections,
    ])
    if (expectedResult !== undefined && result !== expectedResult) throw new Error('Inference output changed between samples')
    expectedResult = result
    if (preview !== Boolean(output.preview_image_base64) || !Number.isFinite(output.infer_ms)) {
      throw new Error('Unexpected preview or missing real inference timings')
    }
    return {
      latencyMs, decodeMs: output.decode_ms, preprocessMs: output.preprocess_ms,
      inferMs: output.infer_ms, postprocessMs: output.postprocess_ms, serializeMs: output.serialize_ms ?? 0,
    }
  }
  for (const base of tokens.keys()) {
    await infer(base, true)
    await infer(base)
  }
  const results = {}
  for (const name of scenario === 'both' ? ['idle', 'mixed'] : [scenario]) {
    const sample = name === 'idle' ? infer : async base => {
      const probes = Array.from({ length: statusConcurrency }, (_, index) =>
        readResponse(base, deploymentPath(index === 0 ? deploymentId : deploymentIds[(index - 1) % (deploymentIds.length - 1)]) + '/sync/status', tokens.get(base)),
      )
      const inference = infer(base)
      const status = name === 'mixed-health'
        ? new Promise(resolve => setTimeout(resolve, 5)).then(() =>
          readResponse(base, '/api/v1/system/status', undefined, [200, 503]))
        : null
      const [result, statuses, health] = await Promise.all([inference, Promise.all(probes), status])
      return {
        ...result,
        statusMaxMs: Math.max(...statuses.map(item => item.latencyMs)),
        ...(health ? { healthMs: health.latencyMs } : {}),
      }
    }
    results[name] = await runRounds(compareSamples(sample), rounds, count, 1, (round, total) =>
      process.stderr.write(`Inference ${name}: round ${round}/${total}\n`))
  }
  return results
}

async function createPage(context) {
  await context.addInitScript(() => {
    window.benchmarkLongTaskMs = 0
    if (PerformanceObserver.supportedEntryTypes.includes('longtask')) {
      new PerformanceObserver(entries => {
        for (const entry of entries.getEntries()) window.benchmarkLongTaskMs += entry.duration
      }).observe({ type: 'longtask', buffered: true })
    }
  })
  const page = await context.newPage()
  resetRequestMetrics(page)
  // ResourceTiming 只包含已结束请求，另记首屏时仍在途的 API，避免漏算后台复核。
  page.on('request', request => {
    if (!new URL(request.url()).pathname.startsWith('/api/')) return
    const metrics = requestMetrics.get(page)
    metrics.requests.add(request)
    metrics.started++
  })
  for (const [event, field] of [['requestfinished', 'completed'], ['requestfailed', 'failed']]) {
    page.on(event, request => {
      const metrics = requestMetrics.get(page)
      if (metrics.requests.has(request)) {
        metrics.requests.delete(request)
        metrics[field]++
      }
    })
  }
  page.setDefaultTimeout(30_000)
  return page
}

async function coldSample(browser, base, path, selector) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 960 } })
  try {
    const page = await createPage(context)
    const start = performance.now()
    await page.goto(base + path, { waitUntil: 'domcontentloaded' })
    await waitForPage(page, path, selector)
    const latencyMs = performance.now() - start
    return { latencyMs, ...await readBrowserMetrics(page, true) }
  } finally {
    await context.close()
  }
}

async function measureBrowser(rounds, count) {
  if (values.mode === 'inference-browser') {
    for (const base of [origin, compareOrigin].filter(Boolean)) {
      const config = await fixtureJson(base, '/runtime-config.json')
      await warmFixture(base, config.auth?.defaultUserToken)
    }
  }
  const channel = process.env.PLAYWRIGHT_BROWSER_CHANNEL || (process.platform === 'win32' ? 'chrome' : undefined)
  const browser = await chromium.launch({ channel })
  try {
    const mode = values.mode
    const selected = mode === 'inference-browser' ? ['inference'] : selectedRoutes ?? Object.keys(routes)
    const results = {}
    for (const name of selected) {
      const [path, selector, link = path, subpage] = routes[name] ?? []
      if (!path) throw new Error(`Unknown route: ${name}`)
      if (mode === 'browser') {
        const sample = compareSamples(base => coldSample(browser, base, path, selector))
        results[name] = await runRounds(sample, rounds, count)
        continue
      }
      const contexts = new Map()
      try {
        const coldNavigation = mode === 'cold-navigate'
        const navigating = mode === 'navigate' || coldNavigation
        const anchor = path === '/projects' ? '/tasks' : '/projects'
        const anchorSelector = routes[anchor.slice(1)][1]
        const nav = (page, href) => page.locator(`.workbench-shell a[href="${href}"]`).first()
        const initial = navigating ? anchor : path
        async function openSampleContext(base) {
          const width = values.width ? positiveInteger(values.width) : 1280
          const context = await browser.newContext({ viewport: { width, height: 960 } })
          if (values['permissions-delay']) {
            const delayMs = positiveInteger(values['permissions-delay'])
            await context.route('**/api/v1/system/me', async route => {
              await new Promise(resolve => setTimeout(resolve, delayMs))
              await route.continue().catch(() => {})
            })
          }
          const page = await createPage(context)
          contexts.set(base, { context, page })
          await page.goto(base + initial, { waitUntil: 'domcontentloaded' })
          await waitForPage(page, initial, navigating ? anchorSelector : selector)
        }
        if (!coldNavigation) {
          for (const base of [origin, compareOrigin].filter(Boolean)) await openSampleContext(base)
        }
        const sampleExistingPage = async base => {
          const { page } = contexts.get(base)
          await page.bringToFront()
          if (navigating && new URL(page.url()).pathname !== anchor) {
            await nav(page, anchor).click()
            await waitForPage(page, anchor, anchorSelector)
          }
          await page.evaluate(() => {
            performance.clearResourceTimings()
            window.benchmarkLongTaskMs = 0
          })
          resetRequestMetrics(page)
          const start = performance.now()
          if (mode === 'reload') {
            await page.reload({ waitUntil: 'domcontentloaded' })
          } else if (navigating) {
            const target = nav(page, link)
            const [controls, data] = navigationSelectors[name] ?? [selector, null]
            await startNavigationMeasurement(target, path, controls, data)
            await target.click()
            if (subpage) await page.getByRole('button', { name: subpage, exact: true }).first().click()
          }
          await waitForPage(page, path, selector)
          let latencyMs
          if (mode === 'inference-browser') {
            const trigger = page.locator('.inf-deploy-select__trigger')
            if (await trigger.getAttribute('title') !== fixtureDeploymentName) {
              await trigger.click()
              await page.getByRole('option', { name: fixtureDeploymentName }).click()
            }
            const input = page.locator('input[type="file"]').first()
            await input.setInputFiles([])
            await input.setInputFiles(fixtureImage)
            const button = page.locator('[data-run-inference]')
            await button.click({ trial: true })
            await button.evaluate(element => {
              window.benchmarkInferenceMs = undefined
              element.addEventListener('click', () => {
                const clickTime = performance.now()
                const canvas = document.querySelector('[data-canvas-stage]')
                const observer = new MutationObserver(() => {
                  if (!canvas.querySelector('.inf-canvas-footer__row--result')) return
                  observer.disconnect()
                  requestAnimationFrame(() => requestAnimationFrame(() => {
                    window.benchmarkInferenceMs = performance.now() - clickTime
                  }))
                })
                observer.observe(canvas, { childList: true, subtree: true })
              }, { once: true, capture: true })
            })
            const response = page.waitForResponse(res => res.request().method() === 'POST' && new URL(res.url()).pathname === deploymentPath(deploymentId) + '/infer')
            await button.click()
            if (!(await response).ok()) throw new Error('Browser inference failed')
            await page.locator('.inf-canvas-footer__row--result').waitFor({ state: 'visible' })
            await page.waitForFunction(() => Number.isFinite(window.benchmarkInferenceMs))
            latencyMs = await page.evaluate(() => window.benchmarkInferenceMs)
          } else {
            latencyMs = performance.now() - start
          }
          let navigation = {}
          if (navigating) {
            await page.waitForFunction(() => window.benchmarkNavigation !== null)
            navigation = await page.evaluate(() => window.benchmarkNavigation)
          }
          return { latencyMs, ...navigation, ...await readBrowserMetrics(page, mode === 'reload') }
        }
        if (mode !== 'reload' && !coldNavigation) {
          for (const base of contexts.keys()) await sampleExistingPage(base)
        }
        results[name] = await runRounds(compareSamples(async base => {
          if (!coldNavigation) return sampleExistingPage(base)
          try {
            await openSampleContext(base)
            return await sampleExistingPage(base)
          } finally {
            await contexts.get(base)?.context.close()
            contexts.delete(base)
          }
        }), rounds, count)
      } finally {
        await Promise.all([...contexts.values()].map(({ context }) => context.close()))
      }
    }
    return results
  } finally {
    await browser.close()
  }
}

const { mode } = values
if (!['api', 'browser', 'reload', 'navigate', 'cold-navigate', 'inference', 'inference-browser'].includes(mode)) throw new Error(`Unknown mode: ${mode}`)
const rounds = positiveInteger(values.rounds)
const samples = positiveInteger(values.samples ?? (['api', 'navigate', 'inference'].includes(mode) ? 100 : 20))
const concurrency = positiveInteger(values.concurrency)
if (mode !== 'api' && concurrency !== 1) throw new Error('Run browser samples serially')
if (compareOrigin && (origin === compareOrigin || concurrency !== 1)) {
  throw new Error('Comparison requires serial samples on two isolated origins')
}
if (mode.startsWith('inference') && !deploymentId) throw new Error('This mode requires --deployment-fixture')
const results = mode === 'api'
  ? await measureApi(rounds, samples, concurrency)
  : mode === 'inference'
    ? await measureInference(rounds, samples, positiveInteger(values['status-concurrency'] ?? '4'))
    : await measureBrowser(rounds, samples)
console.log(JSON.stringify({ origin, compareOrigin, mode, rounds, samples, concurrency, permissionsDelayMs: values['permissions-delay'], results }, null, 2))
