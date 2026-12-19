import { existsSync } from 'node:fs'
import { resolve } from 'node:path'
import { expect, test } from 'playwright/test'

// 只读取生产静态文件。请求均由本测试处理，不连接实际项目或启动模型。
const root = resolve(process.env.AMVAR_TEST_FRONTEND_DIR || 'dist')
const origin = 'http://127.0.0.1:5600'
test.use({ video: 'off', launchOptions: { args: ['--disable-gpu'] } })
test.skip(!existsSync(resolve(root, 'index.html')), '请先执行 npm run build')

for (const [title, scenario] of [
  ['禁用浏览器 GPU 后空项目可自动登录并打开生产版工作台', 'normal'],
  ['首屏模块首次加载失败后自动恢复', 'transient'],
  ['首屏模块持续缺失时显示文件名并允许手动重载', 'missing'],
  ['自动登录后首屏长时间无响应时允许手动重载', 'slow'],
  ['初始化响应缺少项目目录时仍可进入工作台', 'legacy'],
  ['后台恢复在侧栏显示，更新和完成均不移动工作区', 'recovery'],
  ['恢复结束后仍提示未就绪的触发入口', 'blocked'],
] as const) {
  test(title, async ({ page }) => {
    let navigations = 0
    const recovering = scenario === 'recovery'
    const startup = {
      phase: recovering ? 'starting' : 'ready', workspace_ready: !recovering,
      required: { ready: recovering ? 0 : 1, total: 1 }, daemon_ready: true, triggers_checked: !recovering,
      workflows: { completed: recovering ? 6 : 11, total: 11 },
      deployments: { ready: recovering ? 5 : 15, total: 15 },
      triggers: { ready: recovering ? 6 : scenario === 'blocked' ? 7 : 8, total: 8, failed: scenario === 'blocked' ? 1 : 0 },
    }
    if (recovering || scenario === 'blocked') await page.setViewportSize({ width: 1024, height: 768 })
    if (scenario === 'slow') await page.clock.install()
    const bootstrapQueries: string[] = []
    const user = { principal_id: 'local-test', principal_type: 'user', scopes: ['*'], project_ids: [], allowed_pages: null }
    await page.route('**/*', async route => {
      const request = route.request()
      const url = new URL(request.url())
      const path = url.pathname
      if (url.origin !== origin) return route.abort()
      if (path === '/api/v1/system/bootstrap') {
        bootstrapQueries.push(url.search)
        return route.fulfill({ json: {
          default_auto_login_allowed: true, auth_mode: 'local', bearer_auth_enabled: true,
          current_user: request.headers().authorization ? user : null, visible_projects: scenario === 'legacy' ? undefined : [],
          providers: [], capabilities: {}, devices: url.searchParams.get('include_devices') === 'false'
            ? {} : { gpu: { available: false, devices: [] }, cuda: { available: false, device_count: 0 } },
        } })
      }
      if (path === '/api/v1/system/startup') return route.fulfill({ json: startup })
      if (path === '/api/v1/system/me') return route.fulfill({ json: user })
      if (path === '/api/v1/projects') return route.fulfill({ json: [] })
      if (path === '/runtime-config.json') return route.fulfill({ json: {
        apiBaseUrl: origin + '/api/v1', auth: { defaultUserToken: 'test-only', autoLoginEnabled: true },
      } })
      if (/\/ProjectListPage-.*\.js$/.test(path)) {
        // 同一页面的预加载和动态导入可能分别请求模块。按整页导航次数验证重试上限。
        if (scenario === 'missing' && navigations <= 2 || scenario === 'transient' && navigations === 1) {
          return route.fulfill({ status: 404 })
        }
        if (scenario === 'slow' && navigations === 1) return
      }
      if (path === '/' || path === '/projects') {
        navigations++
        return route.fulfill({ path: resolve(root, 'index.html') })
      }
      if (/^\/assets\/[\w.-]+$/.test(path) || path === '/favicon.svg') return route.fulfill({ path: resolve(root, path.slice(1)) })
      return route.fulfill({ status: 404 })
    })
    await page.goto(origin)
    if (scenario === 'slow') {
      await expect(page.locator('.startup-view')).toContainText('正在打开工作台')
      await page.clock.fastForward(16_000)
      await page.getByRole('button', { name: '重新载入' }).click()
    }
    if (scenario === 'missing') {
      const button = page.getByRole('button', { name: '重新载入' })
      await expect(button).toBeVisible({ timeout: 10_000 })
      await expect(page.locator('.startup-view')).toContainText('ProjectListPage-')
      expect(navigations).toBe(2)
      await button.click()
    }
    await expect(page).toHaveURL(origin + '/projects')
    await expect(page.locator('.startup-view')).toHaveCount(0)
    if (recovering) {
      await expect(page.locator('.startup-wait')).toContainText('必需项已就绪 0 / 1')
      await expect(page.locator('[data-amvar-workbench-ready]')).toHaveCount(0)
      startup.required.ready = 1
      startup.workspace_ready = true
    }
    await expect(page.getByRole('link', { name: '项目', exact: true })).toBeVisible()
    expect(navigations).toBe({ normal: 1, legacy: 1, recovery: 1, blocked: 1, transient: 2, slow: 2, missing: 3 }[scenario])
    expect(bootstrapQueries.slice(0, 2)).toEqual(['?include_devices=false', '?include_devices=false'])

    const sidebar = page.locator('.app-sidebar')
    if (scenario === 'blocked') {
      await expect(sidebar.getByRole('status')).toContainText('1 个触发入口未就绪')
      await expect(sidebar.getByRole('progressbar')).toHaveCount(0)
    }
    if (recovering) {
      const content = page.locator('[data-amvar-workbench-ready="v1"] .workbench-shell__content')
      await expect(sidebar.getByRole('status')).toContainText('后台恢复中')
      const area = await content.boundingBox()
      const bars = sidebar.getByRole('progressbar')
      await expect(bars).toHaveCount(3)
      await expect(bars.nth(0)).toHaveAttribute('aria-valuetext', '6 / 11')
      await expect(bars.nth(1)).toHaveAttribute('aria-valuetext', '5 / 15')
      await expect(bars.nth(2)).toHaveAttribute('aria-valuetext', '6 / 8')
      startup.deployments.ready = 12
      await expect(bars.nth(1)).toHaveAttribute('aria-valuenow', '12')
      expect(await content.boundingBox()).toEqual(area)

      await sidebar.locator('.app-sidebar__header-collapse').click()
      const trigger = sidebar.getByRole('button', { name: '后台恢复中' })
      await trigger.hover()
      const popup = page.locator('.recovery-popover')
      await expect(popup).toContainText('12 / 15')
      await expect(popup).not.toHaveCSS('background-color', 'rgba(0, 0, 0, 0)')
      await expect(popup.getByRole('progressbar').first()).toBeVisible()
      await page.keyboard.press('Escape')
      await expect(popup).toBeHidden()
      await trigger.focus()
      await expect(popup).toBeVisible()
      await sidebar.locator('.app-sidebar__collapsed-expand').click()
      await expect(bars).toHaveCount(3)
      await expect.poll(() => content.boundingBox()).toEqual(area)

      startup.phase = 'ready'
      startup.triggers_checked = true
      startup.workflows.completed = 11
      startup.deployments.ready = 15
      startup.triggers.ready = 8
      await expect(sidebar.getByRole('status')).toHaveCount(0)
      expect(await content.boundingBox()).toEqual(area)
    }
  })
}
