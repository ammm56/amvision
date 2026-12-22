// 通过 python -m tests.node_pack_workbench_smoke 运行。只接受该命令创建的隔离工作目录。
import assert from 'node:assert/strict'
import { readFile, mkdir, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium } from 'playwright'

const [, , root, screenshots, vue, rounds, scenario] = process.argv
const cycles = Number(rounds || 0)
const read = name => readFile(join(root, 'server', name), 'utf8')
const packs = join(root, 'packs')
const baseURL = 'http://127.0.0.1:' + Number(await read('port'))
const token = await read('bearer.txt')
const id = 'example.station'
const station = '/extensions/' + id + '/calibration'
const errors = []
let commits = 0
let assets = 0
let attempts = 0
const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_BROWSER_CHANNEL || 'chrome', headless: true })
const context = await browser.newContext({
  baseURL, viewport: { width: 1440, height: 940 }, locale: 'zh-CN', reducedMotion: 'reduce',
})
context.setDefaultTimeout(18000)
context.on('page', page => page.on('pageerror', error => {
  const detail = [new URL(page.url()).pathname, error.stack ?? error.message].join(' ')
  errors.push(detail)
  console.error('页面抛错', detail.slice(0, 600))
}))
context.on('request', request => {
  const url = new URL(request.url())
  if (url.pathname.includes('/extension-assets/')) assets++
  if (url.pathname.endsWith('/node-packs/changes') && request.method() === 'POST') commits++
  if (['https:', 'http:'].includes(url.protocol) && url.origin !== baseURL) errors.push('非本机请求 ' + url.origin)
})
await context.addInitScript(({ origin, value }) => {
  // 新标签初始的 about:blank 没有持久化权限。测试凭证仅写给本次本地服务。
  if (location.origin === origin && window === window.top) {
    sessionStorage.setItem('amvision.web-ui.session-token', value)
  }
}, { origin: baseURL, value: token })

async function shot(page, name) {
  if (!screenshots) return
  await mkdir(screenshots, { recursive: true })
  await page.screenshot({ path: join(screenshots, name + '.png'), animations: 'disabled' })
}

async function get(path) {
  const response = await context.request.get('/api/v2/workflows/' + path, {
    headers: { Authorization: 'Bearer ' + token }, maxRedirects: 0,
  })
  assert.equal(response.status(), 200)
  return response.json()
}

async function state(backend, ui, active) {
  const status = await get('node-packs/status')
  const pack = status.packages[id]
  assert.equal(pack?.backend.version ?? null, backend)
  assert.equal(pack?.ui.version ?? null, ui)
  assert.equal(Boolean((await get('extension-catalog')).extensions[id]), active)
}

async function change(manager, action, parts, file, {
  stage = false, loseReply = false, pack = id, blocked = false, codes = [], details = [], capture,
} = {}) {
  await manager.bringToFront()
  if (!blocked) ++attempts
  const elapsed = []
  let mark = performance.now()
  function sample() {
    elapsed.push(Math.round(performance.now() - mark))
    mark = performance.now()
  }
  const ref = id => manager.getByTestId('pack-' + id)
  if (action === 'install') {
    await ref('install').click()
  } else {
    const row = manager.locator(`[data-pack-id="${pack}"]`)
    await row.locator('.resource-table__row-action').click()
    await ref('action-' + action).click()
  }
  if (file === 'history') {
    await manager.locator('.change input[type=radio]').last().check()
  } else if (file) {
    await manager.locator('input[type=file]').last().setInputFiles(file === 'vue' ? vue : join(packs, file + '.zip'))
    await manager.locator('.change h3').filter({ hasText: pack }).waitFor()
  }
  for (const part of ['backend', 'ui']) {
    const box = ref(part)
    if (!parts.includes(part) && !await box.count()) continue
    await box.waitFor()
    if (await box.isEnabled()) await box.setChecked(parts.includes(part))
    assert.equal(await box.isChecked(), parts.includes(part))
  }
  if (action === 'install') await ref('enable-after').setChecked(!stage)
  const waitFor = tail => manager.waitForResponse(r => r.url().endsWith('/node-packs/changes' + tail)
    && r.request().method() === 'POST', { timeout: 90000 })
  sample()
  const check = waitFor('/preview')
  await ref('preview').click()
  const checked = await check
  assert.equal(checked.status(), 200, (await checked.text()).slice(0, 450))
  const preview = await checked.json()
  assert.equal(preview.change.node_pack_id, pack)
  if (scenario === 'dependencies') {
    await ref('confirm').waitFor()
    assert.equal(await ref('confirm').isDisabled(), blocked)
    assert.deepEqual(preview.dependency_issues.map(issue => issue.code).sort(), [...codes].sort())
    assert.ok(preview.dependency_issues.every(issue => issue.blocking === blocked))
    if (codes.length) {
      const causes = manager.locator('.change .pack-causes')
      assert.equal(await manager.locator('.change .pack-impact__summary').count(), 0)
      assert.equal(await manager.locator('.change .technical[open]').count(), 0)
      const text = await causes.innerText()
      for (const detail of details) assert.ok(text.includes(detail), text)
      const groups = new Set(preview.dependency_issues.map(issue => issue.node_pack_id))
      assert.equal(await causes.locator('[role=alert]').count(), blocked ? groups.size : 0)
      assert.equal(await causes.locator('.pack-causes__row').count(), codes.length)
      const style = await causes.locator('article').first().evaluate(element => {
        const css = getComputedStyle(element)
        return [css.borderLeft, css.borderRight, element.scrollWidth <= element.clientWidth]
      })
      assert.equal(style[0], style[1])
      assert.ok(style[2], '诊断内容出现横向溢出')
      await causes.scrollIntoViewIfNeeded()
      if (capture) await shot(manager, capture)
      if (capture === 'python') {
        assert.equal(await causes.getByText('维护窗口', { exact: false }).count(), 1)
        await manager.setViewportSize({ width: 420, height: 820 })
        await causes.scrollIntoViewIfNeeded()
        assert.ok(await causes.evaluate(el => el.scrollWidth <= el.clientWidth))
        await shot(manager, 'python-narrow')
        await manager.setViewportSize({ width: 1440, height: 940 })
      }
    }
    if (blocked) {
      assert.ok(preview.blockers.length)
      await manager.getByRole('button', { name: '关闭', exact: true }).last().click()
      await manager.locator('.change').waitFor({ state: 'detached' })
      assert.equal((await get('node-packs/status')).generation, preview.generation)
      assert.equal(commits, attempts)
      console.log('阻断且未提交', action, pack, codes.join(', '))
      return
    }
  }
  assert.deepEqual(preview.blockers, [])
  assert.deepEqual(preview.change.parts.slice().sort(), parts.slice().sort())
  assert.equal(preview.change.action, action)
  sample()
  if (action === 'install' && file.includes('joint')) await shot(manager, 'install')
  let delivered
  if (loseReply) {
    // 服务端已提交，浏览器在收到响应前断线。客户端只能按编号读回执，不能再提交。
    await manager.route('**/node-packs/changes', async route => {
      const completed = await route.fetch({ maxRedirects: 0, timeout: 90000 })
      delivered = await completed.json()
      await route.abort('connectionfailed')
    }, { times: 1 })
  }
  const submitted = loseReply
    ? manager.waitForResponse(r => r.request().method() === 'GET'
      && r.url().includes('/node-packs/operations/'), { timeout: 90000 })
    : waitFor('')
  await ref('confirm').click()
  const response = await submitted
  assert.equal(response.status(), 200, (await response.text()).slice(0, 450))
  const receipt = await response.json()
  assert.equal(receipt.status, 'succeeded')
  assert.equal(receipt.generation, preview.generation + 1)
  if (loseReply) {
    assert.equal(receipt.operation_id, delivered.operation_id)
    assert.equal(receipt.generation, delivered.generation)
    assert.equal(attempts, commits)
    console.log('提交应答丢失后按操作编号恢复，未重复提交')
  }
  sample()
  await manager.locator('.change h3[role=status]').filter({ hasText: '节点包操作已完成' }).waitFor()
  await manager.getByRole('button', { name: '关闭', exact: true }).last().click()
  await manager.locator('.change').waitFor({ state: 'detached' })
  await manager.getByText('代次 ' + receipt.generation, { exact: true }).first().waitFor()
  sample()
  console.log('change', receipt.generation, action, parts.join('+'), JSON.stringify(receipt.versions),
    '选择 / 预检 / 提交 / 刷新 (ms)', elapsed.join(' / '))
  return receipt
}

async function verifyDownload(manager) {
  await manager.locator('[data-pack-id="example.station"] .resource-table__row-action').click()
  const pending = manager.waitForEvent('download')
  await manager.getByRole('button', { name: '下载 ZIP', exact: true }).first().click()
  const download = await pending
  assert.deepEqual(await readFile(await download.path()), await readFile(join(packs, 'station-joint-1.0.0.zip')))
  await manager.getByRole('button', { name: '关闭', exact: true }).last().click()
}

async function addAndSave(page) {
  await page.goto('/workflows/graph/new')
  const stage = page.locator('.workflow-graph-stage')
  await page.getByText('至少添加一个节点后才能首次保存。').waitFor()
  await stage.click({ position: { x: 275, y: 265 }, button: 'right' })
  await page.getByText('添加节点', { exact: true }).first().click()
  await page.getByText('Example Station', { exact: true }).first().click()
  await page.locator('.workflow-node-picker__search input').fill('custom.example.station')
  await page.locator('.workflow-node-picker__node').filter({ hasText: 'custom.example.station' }).first().click()
  await edit(page, '1.25')
  await page.getByRole('button', { name: '保存', exact: true }).first().click()
  await page.waitForURL('**/workflows/graph/apps/**')
  await page.locator('[data-view=bias] input').first().waitFor()
  return new URL(page.url()).pathname.split('/').pop()
}

async function edit(page, value) {
  const editor = page.locator('[data-view=bias]').first()
  await editor.locator('input').fill(value)
  await editor.getByRole('button', { name: '应用补偿' }).click()
  await editor.getByText('已应用到草稿').waitFor()
}

async function exerciseRecovery(page, reading) {
  // 仅对隔离的测试页面采样。显式 GC 只用于比较相同状态的保留量，不计入用户延迟。
  const probe = await context.newCDPSession(page)
  await probe.send('Performance.enable')
  const stats = { browser: browser.version(), cycles, timings: [], retained: [] }
  const before = assets
  const button = page.getByText('选择检测部署', { exact: true })
  const panel = page.getByText('暂无可选部署实例')
  let panelStart = 0
  let requests = []
  const marks = new WeakMap()
  function requestStarted(request) {
    if (!panelStart || !['fetch', 'xhr'].includes(request.resourceType())) return
    const path = new URL(request.url()).pathname
    const kind = path.includes('deployment') ? 'deployment' : path.includes('extension') ? 'extension' : 'other'
    const row = { kind, at: performance.now() - panelStart }
    requests.push(row)
    marks.set(request, row)
  }
  function responseStarted(response) {
    const mark = marks.get(response.request())
    if (mark && panelStart && requests.includes(mark)) mark.headers = performance.now() - panelStart - mark.at
  }
  page.on('request', requestStarted)
  page.on('response', responseStarted)
  async function heapTypes() {
    // 快照可能含身份凭据，仅在进程内按 V8 类型统计浅大小，不写入名称或字符串。
    const chunks = []
    const onChunk = event => chunks.push(event.chunk)
    probe.on('HeapProfiler.addHeapSnapshotChunk', onChunk)
    try {
      await probe.send('HeapProfiler.takeHeapSnapshot')
      const { snapshot, nodes } = JSON.parse(chunks.join(''))
      const fields = snapshot.meta.node_fields
      const kind = fields.indexOf('type')
      const size = fields.indexOf('self_size')
      const groups = {}
      for (let i = 0; i < nodes.length; i += fields.length) {
        const type = snapshot.meta.node_types[kind][nodes[i + kind]]
        const group = groups[type] ??= { bytes: 0, count: 0 }
        group.bytes += nodes[i + size]
        group.count++
      }
      return groups
    } finally {
      probe.off('HeapProfiler.addHeapSnapshotChunk', onChunk)
    }
  }
  async function sample(cycle) {
    await probe.send('HeapProfiler.collectGarbage')
    const { metrics } = await probe.send('Performance.getMetrics')
    const values = Object.fromEntries(metrics.filter(m => ['JSHeapUsedSize', 'Nodes', 'JSEventListeners', 'Documents'].includes(m.name))
      .map(m => [m.name, m.value]))
    const usage = await page.evaluate(() => ({
      blobs: window.probe.blobs.size, created: window.probe.created, longTasks: window.probe.longTasks,
    }))
    const types = [0, 10, 100, cycles].includes(cycle) ? await heapTypes() : undefined
    stats.retained.push({ cycle, ...values, ...usage, types })
    assert.equal(usage.blobs, 0, '入口模块 URL 未释放')
  }
  try {
    await sample(0)
    for (let cycle = 1; cycle <= cycles; cycle++) {
      const state = await button.evaluate(el => {
        const rect = el.getBoundingClientRect()
        const hit = el.getRootNode().elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2)
        return {
          x: rect.x + rect.width / 2, y: rect.y + rect.height / 2,
          ready: document.visibilityState === 'visible' && !el.disabled && el.checkVisibility()
            && hit === el && document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2)
              === (el.getRootNode().host ?? el),
        }
      })
      assert.ok(state.ready, '恢复后面板按钮必须可见、可用、可命中')
      const start = performance.now()
      panelStart = start
      requests = []
      // 常规流程已通过 locator 点击。循环使用实际指针事件，排除自动化工具等待连续稳定帧的时间。
      await page.mouse.click(state.x, state.y)
      const clicked = performance.now()
      await panel.first().waitFor()
      const opened = performance.now()
      panelStart = 0
      await context.setOffline(true)
      await reading.waitFor({ state: 'detached' })
      assert.equal(await panel.count(), 0)
      const closed = performance.now()
      await context.setOffline(false)
      await reading.waitFor()
      assert.equal(await reading.count(), 1)
      assert.equal(await page.getByLabel('补偿量 (mm)').inputValue(), '1.25')
      stats.timings.push({ cycle, state, click: clicked - start, requests, panel: opened - start,
        revoke: closed - opened, restore: performance.now() - closed })
      assert.equal(assets, before)
      if (cycle % 10 === 0 || cycle === cycles) await sample(cycle)
    }
    console.log('重复挂载和断线恢复', cycles, '轮，额外资源请求', assets - before)
  } finally {
    page.off('request', requestStarted)
    page.off('response', responseStarted)
    await context.setOffline(false)
    await probe.detach()
    await writeFile(join(screenshots, 'browser.json'), JSON.stringify(stats, null, 2))
  }
}

async function exercisePage(page, manager) {
  if (cycles) await page.addInitScript(() => {
    const probe = window.probe = { blobs: new Set(), created: 0, longTasks: 0 }
    const create = URL.createObjectURL.bind(URL)
    const release = URL.revokeObjectURL.bind(URL)
    URL.createObjectURL = blob => {
      const url = create(blob)
      if (blob.type === 'text/javascript') {
        probe.blobs.add(url)
        probe.created++
      }
      return url
    }
    URL.revokeObjectURL = url => {
      probe.blobs.delete(url)
      return release(url)
    }
    new PerformanceObserver(list => { probe.longTasks += list.getEntries().length }).observe({ type: 'longtask' })
  })
  // 首次下载时替换等长字节，确认校验发生在执行前，恢复时必须重新下载。
  await page.route('**/extension-assets/**/entry', async route => {
    const response = await route.fetch()
    const body = Buffer.from(await response.body())
    body[0] ^= 1
    await route.fulfill({ response, body })
  }, { times: 1 })
  await page.goto('/custom-nodes')
  await page.getByText('量规校验', { exact: true }).first().click()
  await page.getByText('扩展资源 SHA-256 校验失败').waitFor()
  await shot(page, 'integrity')
  await page.getByRole('button', { name: '重新加载', exact: true }).first().click()
  await page.getByText('标准件校验', { exact: true }).waitFor()
  assert.equal(new URL(page.url()).pathname, station)
  await page.getByLabel('补偿量 (mm)').fill('1.25')
  const result = page.getByText('21.25 mm', { exact: true })
  await result.waitFor()
  await shot(page, 'station')
  await page.setViewportSize({ width: 390, height: 844 })
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
  await shot(page, 'station-narrow')
  await page.setViewportSize({ width: 1440, height: 940 })
  await page.getByText('选择检测部署', { exact: true }).click()
  await page.getByText('暂无可选部署实例').first().waitFor()
  await shot(page, 'panel')
  // 宿主负责关闭已挂载的面板和断线时的写入权限，恢复连接不得自动提交。
  const fetched = assets
  await context.setOffline(true)
  await result.waitFor({ state: 'detached' })
  await context.setOffline(false)
  await result.waitFor()
  assert.equal(assets, fetched, '恢复同一授权后不应反复导入已校验的脚本')
  if (cycles) await exerciseRecovery(page, result)
  await page.getByRole('button', { name: '归零' }).click()
  await page.getByText('20.00 mm').waitFor()
  await manager.getByTestId('pack-install').waitFor()
  assert.equal(attempts, commits)
  console.log('完整性拦截、重新加载、嵌入部署面板、离线恢复通过')
}

async function dependencies(manager) {
  const provider = 'example.gauge'
  const consumer = 'example.inspect'
  const perform = (pack, action, file, options) => change(manager, action, ['backend'], file, { pack, ...options })
  async function selected(gauge, inspect) {
    const status = await get('node-packs/status')
    assert.equal(status.packages[provider].backend.version, gauge)
    assert.equal(status.packages[consumer].backend.version, inspect)
    assert.deepEqual(status.unavailable, [])
  }
  await manager.goto('/custom-nodes')
  await manager.getByText('节点包', { exact: true }).first().click()
  const missing = { codes: ['pack_missing'], details: [provider, '缺少节点包后端', '>=1,<2', '导入并启用'] }
  await perform(consumer, 'install', consumer, { ...missing, stage: true, capture: 'stage-missing' })
  await perform(consumer, 'enable', null, { ...missing, blocked: true, capture: 'enable-missing' })
  await perform(provider, 'install', provider, { stage: true })
  await perform(consumer, 'enable', null, { blocked: true, codes: ['pack_disabled'], details: [provider, '先启用'] })
  await perform(provider, 'enable')
  await perform(consumer, 'enable')
  await selected('1.0.0', '1.0.0')
  await perform(provider, 'upgrade', 'python', {
    blocked: true, codes: ['python_missing', 'python_version', 'pack_unavailable'], capture: 'python',
    details: ['amvar-offline-missing', 'packaging', '>=999', '维护窗口', consumer, '依赖的节点包加载失败'],
  })
  await perform(provider, 'upgrade', 'conflict', {
    blocked: true, codes: ['pack_version'], capture: 'upgrade-conflict',
    details: [consumer, provider, '>=1,<2', '2.0.0', '选择符合范围'],
  })
  await perform(provider, 'install', 'upgrade', { stage: true })
  await selected('1.0.0', '1.0.0')
  await perform(provider, 'upgrade', 'history')
  // 当前为 1.0.1，已装的 1.0.0 只供回滚，不应出现在升级来源中。
  await manager.locator('[data-pack-id="example.gauge"] .resource-table__row-action').click()
  await manager.getByTestId('pack-action-upgrade').click()
  await manager.locator('.change input[type=file]').waitFor({ state: 'attached' })
  assert.equal(await manager.locator('.change input[type=radio]').count(), 0, '旧版仍可作为升级来源')
  await manager.getByRole('button', { name: '关闭', exact: true }).last().click()
  await manager.locator('.change').waitFor({ state: 'detached' })
  await perform(consumer, 'upgrade', 'requires-new')
  await selected('1.0.1', '1.1.0')
  // 通过工作台保存的主题偏好重新打开页面，同时验证刷新后仍可读取历史版本。
  await manager.evaluate(() => localStorage.setItem('amvision.web-ui.theme', 'dark'))
  await manager.reload()
  await manager.locator('html[data-theme=dark]').waitFor({ state: 'attached' })
  await manager.getByText('节点包', { exact: true }).first().click()
  await perform(provider, 'rollback', null, {
    blocked: true, codes: ['pack_version'], capture: 'rollback-conflict',
    details: [consumer, provider, '>=1.0.1,<2', '1.0.0', '选择符合范围'],
  })
  await selected('1.0.1', '1.1.0')
  await perform(consumer, 'rollback')
  await perform(provider, 'rollback')
  await selected('1.0.0', '1.0.0')
  assert.equal(commits, attempts)
  assert.deepEqual(errors, [])
  console.log('Chrome', browser.version(), '依赖检查通过，实际提交', commits)
}

async function run(manager, page) {
  await manager.goto('/custom-nodes')
  await manager.getByText('节点包', { exact: true }).first().click()
  await change(manager, 'install', ['backend', 'ui'], 'station-joint-1.0.0')
  await state('1.0.0', '1.0.0', true)
  await verifyDownload(manager)
  assert.equal(assets, 0, '目录和安装管理不应主动执行或下载扩展脚本')
  await exercisePage(page, manager)
  const app = await addAndSave(page)
  await page.goto(station)
  await page.getByLabel('工作流应用 ID').fill(app)
  await page.getByRole('button', { name: '打开编辑器' }).click()
  await page.waitForURL('**/workflows/graph/apps/' + app)
  const editor = page.locator('[data-view=bias]').first()
  const field = editor.locator('input')
  const expectField = async value => assert.equal(await field.inputValue(), value)
  await expectField('1.25')
  await page.getByRole('button', { name: '预览', exact: true }).first().click()
  await page.getByText('Preview succeeded', { exact: true }).first().waitFor({ timeout: 60000 })
  // 真实 Worker 返回普通数值，画布和属性面板按该次执行的后端内容分别分发。
  const readings = page.locator('[data-view=reading] output')
  await readings.nth(1).waitFor()
  assert.deepEqual(await readings.allTextContents(), ['21.25 mm', '21.25 mm'])
  await shot(page, 'preview')
  await edit(page, '2.5')
  await shot(page, 'editor')
  const live = await field.elementHandle()
  const beforeStage = assets
  await change(manager, 'install', ['ui'], 'station-ui-1.1.0', { stage: true })
  await state('1.0.0', '1.0.0', true)
  assert.equal(await live.evaluate(element => element.isConnected), true)
  await live.dispose()
  await expectField('2.5')
  assert.equal(assets, beforeStage, '预存候选不得重新加载使用中的资源')
  await change(manager, 'upgrade', ['ui'], 'history', { loseReply: true })
  await editor.getByText(/1\.1\.0/).waitFor()
  await expectField('2.5')
  await state('1.0.0', '1.1.0', true)
  await field.fill('3.25')
  await change(manager, 'rollback', ['ui'])
  await editor.getByText(/1\.0\.0/).waitFor()
  await expectField('3.25')
  await change(manager, 'disable', ['ui'])
  await field.waitFor({ state: 'detached' })
  // 没有点击应用的控件输入不会进入宿主工作流。
  const generic = page.locator('.workflow-graph-node-widget input').first()
  await generic.waitFor()
  assert.equal(await generic.inputValue(), '2.5')
  await change(manager, 'enable', ['ui'])
  await expectField('3.25')
  await change(manager, 'upgrade', ['backend'], 'station-backend-1.1.0')
  await state('1.1.0', '1.0.0', true)
  await expectField('2.5')
  await change(manager, 'rollback', ['backend'])
  await state('1.0.0', '1.0.0', true)
  await change(manager, 'disable', ['backend'])
  await field.waitFor({ state: 'detached' })
  await page.getByText(/已保留原始参数和连线/).first().waitFor()
  await page.getByText(/bias_mm/).first().waitFor()
  await shot(page, 'missing')
  await change(manager, 'enable', ['backend'])
  await field.waitFor()
  await change(manager, 'upgrade', ['ui'], 'station-declarative-1.2.0')
  await field.waitFor({ state: 'detached' })
  const count = assets
  const view = await context.newPage()
  await view.goto('/extensions/example.station/deployments')
  await view.getByText('暂无可选部署实例').first().waitFor()
  assert.equal(count, assets, '复用已有面板无需脚本')
  await view.close()
  await change(manager, 'rollback', ['ui'])
  await field.waitFor()
  if (vue) {
    await change(manager, 'upgrade', ['ui'], 'vue')
    const example = await context.newPage()
    await example.goto('/extensions/example.station/vue-gauge')
    await example.getByText('量规读数模拟').waitFor()
    await example.getByRole('slider').press('ArrowRight')
    await example.locator('output').filter({ hasText: '20.25' }).waitFor()
    await shot(example, 'vue')
    await change(manager, 'rollback', ['ui'])
    await example.getByText('量规读数模拟').waitFor({ state: 'detached' })
    await example.close()
  }
  await change(manager, 'uninstall', ['ui'])
  await state('1.0.0', null, false)
  await generic.waitFor()
  await change(manager, 'uninstall', ['backend'])
  await state(null, null, false)
  await change(manager, 'install', ['backend'], 'station-backend-1.0.0')
  await state('1.0.0', null, false)
  await change(manager, 'install', ['ui'], 'station-ui-1.0.0')
  await state('1.0.0', '1.0.0', true)
  await field.waitFor()
  await change(manager, 'uninstall', ['backend', 'ui'])
  await state(null, null, false)
  await field.waitFor({ state: 'detached' })
  // 先安装单独的界面时保持待配对，补齐后端后已打开的编辑器自动恢复。
  const untouched = assets
  await change(manager, 'install', ['ui'], 'station-ui-1.0.0')
  await state(null, '1.0.0', false)
  assert.equal((await get('node-packs/status')).ui_error_codes[id], 'backend_unavailable')
  assert.equal(assets, untouched)
  await change(manager, 'install', ['backend'], 'station-backend-1.0.0')
  await state('1.0.0', '1.0.0', true)
  await field.waitFor()
  await change(manager, 'uninstall', ['backend', 'ui'])
  await state(null, null, false)
  await field.waitFor({ state: 'detached' })
  assert.deepEqual(errors, [])
  assert.equal(commits, attempts, '变更提交次数不符')
  console.log('工作台跨标签页验证通过，共', commits, '次独立提交')
}

try {
  const manager = await context.newPage()
  const page = await context.newPage()
  if (scenario === 'dependencies') await dependencies(manager)
  else await run(manager, page)
} catch (error) {
  console.error('运行失败', error.message, { attempts, commits })
  for (const [index, page] of context.pages().entries()) {
    console.error(new URL(page.url()).pathname, (await page.locator('body').innerText()).slice(0, 760))
    await shot(page, 'failure-' + index)
  }
  console.error(errors)
  throw error
} finally {
  await browser.close()
}
