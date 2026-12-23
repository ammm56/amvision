import { join } from 'node:path'
import { expect, test, type Page } from 'playwright/test'

test.use({ video:'off', trace:'off' })
test.skip(!process.env.AMVAR_EDITOR_TEST_PORT, 'Run via AMVAR_EDITOR_E2E=1 pytest tests/test_workflow_project_browser.py')

async function openWorkspace(page: Page) {
  const errors: string[] = []
  page.on('console', msg => { if (['error','warning'].includes(msg.type())) errors.push(msg.text().slice(0,180)) })
  page.on('pageerror', error => errors.push(error.message))
  const user = { principal_id:'test', principal_type:'user', display_name:'Operator', scopes:['*'], project_ids:['project-1'] }
  const projects = [{project_id:'project-1',display_name:'Station'}]
  await page.addInitScript(() => localStorage.setItem('amvision.web-ui.locale','zh-CN'))
  await page.route('**/runtime-config.json', route => route.fulfill({json:{
    apiBaseUrl:'http://127.0.0.1:5601/api/v1',auth:{defaultUserToken:'test-only',autoLoginEnabled:true},
  }}))
  await page.route('**/api/v*/**', async route => {
    const req = route.request()
    const path = new URL(req.url()).pathname.slice('/api/v1'.length)
    if (path === '/system/bootstrap') return route.fulfill({json:{
      default_auto_login_allowed:true, auth_mode:'local',bearer_auth_enabled:true,
      current_user:req.headers().authorization ? user : null, visible_projects:projects,providers:[],capabilities:{},devices:{},
    }})
    if (path === '/system/startup') return route.fulfill({json:{
      phase:'ready',workspace_ready:true,daemon_ready:true,triggers_checked:true,required:{total:0,ready:0},
      deployments:{total:0,ready:0},triggers:{total:0,ready:0},workflows:{completed:0,total:0},
    }})
    if (path === '/system/me') return route.fulfill({json:user})
    if (path === '/projects') return route.fulfill({json:projects})
    const url = new URL(req.url())
    const response = await route.fetch({
      url: 'http://127.0.0.1:' + process.env.AMVAR_EDITOR_TEST_PORT + url.pathname + url.search,
      headers:{...req.headers(), 'x-editor-test': process.env.AMVAR_EDITOR_TEST_TOKEN!},
    })
    if (!response.ok()) console.log(req.method(), url.pathname, response.status(), (await response.text()).slice(0, 300))
    return route.fulfill({ response })
  })
  await page.goto('/workflows/apps')
  await expect(page).toHaveURL(/\/workflows\/apps$/)
  await expect(page).toHaveTitle(/amvar|amvision/i)
  await expect(page.locator('vite-error-overlay')).toHaveCount(0)
  return errors
}

async function hideMap(page: Page) {
  const toggle = page.locator('.workflow-graph-viewport-controls__minimap')
  if (await toggle.getAttribute('aria-pressed') === 'true') await toggle.click()
  await expect(page.locator('.workflow-graph-minimap')).not.toBeVisible()
  return toggle
}

for (const [width, height] of [[1024,768], [1366,768], [1920,1080]]) {
  test('在图节点内设置连接、创建共享测点并重开 ' + width, async ({page}) => {
    await page.setViewportSize({width,height})
    const errors = await openWorkspace(page)
    await expect(page.getByRole('button',{name:'项目设备'})).toHaveCount(0)
    const app = 'line-' + width + '-app'
    await page.goto('/workflows/graph/apps/' + app)
    const summary = page.locator('.workflow-graph-node[data-node-id="plc"] .device-node-summary')
    const read = page.locator('.workflow-graph-node[data-node-id="read"] .device-node-summary')
    const node = page.locator('.workflow-device-properties .device-node')
    await summary.click()
    const toggle = await hideMap(page)
    await expect(node.getByText('温度 · temperature · 读取')).toBeVisible()
    await expect(read).toContainText('温度')
    await node.getByRole('button',{name:'配置连接'}).click()
    await expect(node.getByLabel('设备 IP')).toHaveValue('127.0.0.1')
    await node.getByRole('button',{name:'取消'}).click()
    await node.getByRole('button',{name:'项目共享'}).click()
    if (width === 1024) {
      await page.getByRole('button',{name:'保存',exact:true}).click()
      await expect(page.getByText(/Modbus TCP 连接 · 请先应用或取消/)).toBeVisible()
    }
    await node.getByRole('button',{name:'新建共享连接'}).click()
    await node.getByLabel('设备名称').fill('工位 ' + width)
    await node.getByLabel('设备 IP').fill('127.0.0.1')
    await node.getByLabel('端口',{exact:true}).fill(process.env.AMVAR_TEST_PLC_PORT!)
    await node.getByLabel('名称 *',{exact:true}).fill('温度')
    await node.getByLabel('标识 *',{exact:true}).last().fill('temperature')
    await node.getByLabel('单位').fill('℃')
    await expect(node.getByRole('button',{name:'保存并引用'})).toBeInViewport({ratio:0.98})
    await expect(page.getByText(/Modbus TCP 连接 · 请先应用或取消/)).not.toBeVisible()
    expect(await node.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
    await expect(page.getByRole('dialog')).toHaveCount(0)
    if (process.env.AMVAR_TEST_SCREEN_DIR) await page.screenshot({path:join(process.env.AMVAR_TEST_SCREEN_DIR,'node-'+width+'.png')})
    await node.getByRole('button',{name:'保存并引用'}).click()
    await expect(node).toContainText('工位 ' + width)
    await expect(read).toContainText('温度')
    const saved = page.waitForResponse(r => r.url().includes('/applications/'+app) && r.request().method()==='PUT')
    await page.getByRole('button',{name:'保存',exact:true}).click()
    expect((await saved).ok()).toBe(true)
    await page.reload()
    await expect(summary).toContainText('工位 ' + width)
    await summary.click()
    await expect(node).toContainText('工位 ' + width)
    await read.click()
    await expect(node).toContainText('温度')
    await expect(read).toContainText('温度')
    if (await toggle.getAttribute('aria-pressed') !== 'true') await toggle.click()
    const map = page.locator('.workflow-graph-minimap')
    await expect(map).toBeVisible()
    await expect.poll(async () => (await map.boundingBox())!.x + (await map.boundingBox())!.width).toBeGreaterThan(width - 25)
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(1)
    await expect(page.locator('vite-error-overlay')).toHaveCount(0)
    expect(errors).toEqual([])
  })
}

test('应用、节点、连线和输入输出仍使用原属性面板', async ({page}) => {
  await page.setViewportSize({width:1440,height:900})
  const errors = await openWorkspace(page)
  await page.goto('/workflows/graph/apps/line-1366-app')
  const inspector = page.locator('.workflow-graph-inspector-content')
  await expect(inspector.locator('.workflow-graph-node-summary')).toBeVisible()
  await page.locator('.workflow-graph-stage').click({position:{x:60,y:200}})
  const card = inspector.locator('.workflow-graph-application-summary')
  await expect(card).toBeVisible()
  await expect(card).toBeInViewport({ratio:0.98})
  await expect(inspector.getByRole('button',{name:'JSON Parameters'})).toBeInViewport({ratio:0.98})
  await expect(inspector.getByText('预览输入',{exact:true})).toBeVisible()
  if (process.env.AMVAR_TEST_SCREEN_DIR) await page.screenshot({path:join(process.env.AMVAR_TEST_SCREEN_DIR,'inspector-app.png')})
  await page.locator('.workflow-graph-node[data-node-id="call"]').click({position:{x:18,y:5}})
  await expect(inspector.locator('.workflow-graph-node-summary')).toBeInViewport({ratio:0.98})
  await expect(inspector.getByRole('checkbox',{name:'启用节点'})).toBeChecked()
  await expect(inspector.locator('.device-node')).toHaveCount(0)
  const edge = page.locator('.workflow-graph-link:not(.workflow-graph-link--boundary)').first()
  const p = await edge.evaluate(el => {
    const path = el as SVGPathElement
    const point = path.getPointAtLength(path.getTotalLength()/2).matrixTransform(path.getScreenCTM()!)
    return {x:point.x, y:point.y}
  })
  await page.mouse.click(p.x, p.y)
  await expect(inspector.locator('.workflow-graph-edge-summary')).toBeInViewport({ratio:0.98})
  await page.locator('.workflow-graph-boundary-node--entry .workflow-graph-boundary-node__title').click()
  await expect(inspector.locator('.workflow-graph-inspector-body')).toBeVisible()
  await page.locator('.workflow-graph-boundary-node--result .workflow-graph-boundary-node__title').click()
  await expect(inspector.locator('.workflow-graph-public-binding-editor').first()).toBeVisible()
  await expect(inspector.getByText('预览输入',{exact:true})).toBeVisible()
  expect(errors).toEqual([])
})

test('相机节点声明自己的参数，独立配置只做静态校验', async ({page}) => {
  await page.setViewportSize({width:1280,height:720})
  const errors = await openWorkspace(page)
  await page.goto('/workflows/graph/apps/camera-app')
  const summary = page.locator('.workflow-graph-node[data-node-id="plc"] .device-node-summary')
  const node = page.locator('.workflow-device-properties .device-node')
  await summary.click()
  await hideMap(page)
  await node.getByRole('button',{name:'配置连接'}).click()
  await expect(node.getByLabel('序列号',{exact:true})).toHaveValue('MV-STATION-01')
  await expect(node.getByLabel('设备 IP')).toHaveCount(0)
  await node.getByLabel('序列号',{exact:true}).fill('MV-STATION-02')
  await expect(node.getByRole('button',{name:'应用到节点'})).toBeInViewport({ratio:0.98})
  if (process.env.AMVAR_TEST_SCREEN_DIR) await page.screenshot({path:join(process.env.AMVAR_TEST_SCREEN_DIR,'node-camera.png')})
  const checked = page.waitForResponse(r => r.url().endsWith('/devices/validate'))
  await node.getByRole('button',{name:'应用到节点'}).click()
  expect((await checked).ok()).toBe(true)
  await expect(node).toContainText('MV-STATION-02')
  await page.locator('.workflow-graph-node[data-node-id="read"] .device-node-summary').click()
  await expect(node).toContainText('工件图')
  expect(errors).toEqual([])
})
