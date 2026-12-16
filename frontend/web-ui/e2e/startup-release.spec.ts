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
] as const) {
  test(title, async ({ page }) => {
    let navigations = 0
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
    await expect(page.getByRole('link', { name: '项目', exact: true })).toBeVisible()
    expect(navigations).toBe({ normal: 1, legacy: 1, transient: 2, slow: 2, missing: 3 }[scenario])
    expect(bootstrapQueries.slice(0, 2)).toEqual(['?include_devices=false', '?include_devices=false'])
  })
}
