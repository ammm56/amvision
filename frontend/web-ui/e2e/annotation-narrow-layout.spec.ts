import { expect, test, type Locator, type Page } from 'playwright/test'

const apiBaseUrl = process.env.AMVISION_ANNOTATION_E2E_API_BASE_URL
const projectId = process.env.AMVISION_ANNOTATION_E2E_PROJECT_ID
const jobId = process.env.AMVISION_ANNOTATION_E2E_JOB_ID
const sampleId = process.env.AMVISION_ANNOTATION_E2E_SAMPLE_ID
const username = process.env.AMVISION_ANNOTATION_E2E_USERNAME
const password = process.env.AMVISION_ANNOTATION_E2E_PASSWORD
const jobPath = `/annotations/${encodeURIComponent(jobId ?? '')}`

test.skip(
  !apiBaseUrl || !projectId || !jobId || !sampleId || !username || !password,
  'Requires AMVISION_ANNOTATION_E2E_API_BASE_URL, PROJECT_ID, JOB_ID, SAMPLE_ID, USERNAME and PASSWORD with the same prefix',
)

test.use({
  viewport: { width: 1024, height: 768 },
  // 登录请求中包含环境变量传入的凭据。
  trace: 'off',
  screenshot: 'off',
  video: 'off',
})

async function openAnnotationPage(page: Page, path: string): Promise<void> {
  const api = new URL(apiBaseUrl!)
  const ws = new URL(api)
  if (!['http:', 'https:'].includes(api.protocol) || !/\/api\/v1\/?$/.test(api.pathname)
    || api.username || api.password || api.search || api.hash) {
    throw new Error('AMVISION_ANNOTATION_E2E_API_BASE_URL must be an HTTP(S) URL ending in /api/v1')
  }
  ws.protocol = api.protocol === 'https:' ? 'wss:' : 'ws:'
  ws.pathname = api.pathname.replace(/\/api\/v1\/?$/, '/ws/v1')
  await page.route(/\/runtime-config(?:\.local|\.template)?\.json$/, route => route.fulfill({
    json: {
      apiBaseUrl: api.href,
      wsBaseUrl: ws.href,
      defaultProjectId: projectId,
      auth: { autoLoginEnabled: false, defaultUsername: '', defaultUserToken: '' },
    },
  }))
  await page.addInitScript(() => localStorage.setItem('amvision.web-ui.locale', 'zh-CN'))
  await page.goto(`/login?redirect=${encodeURIComponent(path)}`)
  const form = page.locator('form.auth-form')
  await form.getByLabel('用户名', { exact: true }).fill(username!)
  await form.getByLabel('密码', { exact: true }).evaluate((element: HTMLInputElement, value) => {
    // 避免 Playwright 在填写失败时将密码写入操作日志。
    element.value = value
    element.dispatchEvent(new Event('input', { bubbles: true }))
  }, password!)
  await form.getByRole('button', { name: '登录', exact: true }).click()
  await expect(page).toHaveURL(url => url.pathname !== '/login')
  if (new URL(page.url()).pathname !== path) await page.goto(path)
  await expect(page).toHaveURL(url => url.pathname === path)
}

async function expectNoHorizontalOverflow(region: Locator, name: string): Promise<void> {
  await expect(region, name).toBeVisible()
  await expect.poll(() => region.evaluate(element => element.scrollWidth - element.clientWidth), {
    message: `${name}的水平溢出宽度`,
  }).toBeLessThanOrEqual(1)
}

async function expectPageFits(page: Page): Promise<void> {
  await page.evaluate(() => document.fonts.ready.then(() => undefined))
  await expectNoHorizontalOverflow(page.locator('html'), '页面')
  await expectNoHorizontalOverflow(page.locator('.workbench-shell__content'), '工作区')
  await expectNoHorizontalOverflow(page.locator('.annotation-page'), '标注页面')
}

function tableScroller(table: Locator): Locator {
  return table.locator('..')
}

test('标注目录的行尾菜单与分页可用', async ({ page }) => {
  await openAnnotationPage(page, '/annotations')
  const table = page.getByRole('table', { name: '标注作业', exact: true })
  const pagination = page.getByRole('navigation', { name: '分页', exact: true })
  const next = pagination.getByRole('button', { name: '下一页', exact: true })
  const row = table.getByRole('row').filter({ has: page.getByRole('button', { name: '开始标注', exact: true }) }).first()
  const menuTrigger = row.getByRole('button', { name: /^更多操作 / })

  await expect(menuTrigger, '目录第一页至少有一个就绪作业').toBeVisible()
  await expectPageFits(page)
  await expectNoHorizontalOverflow(page.locator('.ann-catalog-toolbar'), '目录工具栏')
  await expectNoHorizontalOverflow(tableScroller(table), '标注作业表格容器')
  await expectNoHorizontalOverflow(pagination, '目录分页')
  await expect(next).toBeInViewport({ ratio: 0.99 })

  await menuTrigger.click()
  const menu = page.getByRole('menu')
  await expect(menu.getByRole('menuitem', { name: '作业工作台', exact: true })).toBeVisible()
  await menu.getByRole('menuitem', { name: '重命名', exact: true }).click()
  const rename = page.getByRole('dialog', { name: '重命名作业', exact: true })
  await expect(rename.getByRole('textbox', { name: '作业名称', exact: true })).toBeVisible()
  await rename.getByRole('button', { name: '取消', exact: true }).click()
  await expect(rename).toBeHidden()

  const previous = pagination.getByRole('button', { name: '上一页', exact: true })
  const firstPage = pagination.getByRole('button', { name: '1', exact: true })
  const size = pagination.getByRole('button', { name: '每页条数', exact: true })
  await expect(firstPage).toHaveAttribute('aria-current', 'page')
  await expect(previous).toBeDisabled()
  await expect(size).toBeEnabled()
  if (await next.isEnabled()) {
    await next.click()
    await expect(pagination.getByRole('button', { name: '2', exact: true })).toHaveAttribute('aria-current', 'page')
    await expect(tableScroller(table)).toHaveAttribute('aria-busy', 'false')
    await expectNoHorizontalOverflow(tableScroller(table), '第二页作业表格容器')
    await previous.click()
    await expect(firstPage).toHaveAttribute('aria-current', 'page')
  }
  await size.click()
  await page.getByRole('option', { name: '50 条/页', exact: true }).click()
  await expect(size).toHaveText('50 条/页')
  await expect(size).toBeEnabled()
  await expectNoHorizontalOverflow(pagination, '切换每页条数后的目录分页')
})

test('新建标注作业的来源与导航操作可用', async ({ page }) => {
  await openAnnotationPage(page, '/annotations')
  await page.getByRole('button', { name: '新建标注作业', exact: true }).click()
  await expect(page).toHaveURL(/\/annotations\/new$/)
  await expect(page.getByRole('heading', { name: '新建标注作业', exact: true })).toBeVisible()

  const sources = page.getByRole('radiogroup', { name: '数据来源类型', exact: true })
  await expect(sources.getByRole('radio', { name: '上传图片包', exact: true })).toBeChecked()
  await expectPageFits(page)
  await expectNoHorizontalOverflow(page.locator('.ann-create-columns'), '创建向导内容区')
  await expectNoHorizontalOverflow(page.locator('.ann-wizard-steps'), '创建向导步骤')

  const video = sources.getByRole('radio', { name: '视频自动抽帧', exact: true })
  await video.click()
  await expect(video).toBeChecked()
  await expect(page.getByText('选择或拖拽现场视频文件', { exact: true })).toBeVisible()
  await expectNoHorizontalOverflow(page.locator('.ann-create-columns'), '视频来源内容区')
  const choose = page.getByRole('button', { name: '选择文件', exact: true })
  await expect(choose).toBeInViewport({ ratio: 0.99 })
  await Promise.all([page.waitForEvent('filechooser'), choose.click()])
  await page.getByRole('button', { name: '返回', exact: true }).click()
  await expect(page).toHaveURL(/\/annotations$/)
})

test('作业工作台的样本工具栏、列表和操作可用', async ({ page }) => {
  await openAnnotationPage(page, jobPath)
  const grid = page.locator('.ann-sample-grid')
  await expect(grid).toBeVisible()
  await expectPageFits(page)
  await expectNoHorizontalOverflow(grid, '样本网格')
  await expectNoHorizontalOverflow(page.locator('.ann-filter-toolbar'), '样本筛选工具栏')

  await page.getByRole('button', { name: /^类别与规则/ }).click()
  const rules = page.getByRole('dialog', { name: '类别与标注规则', exact: true })
  await expect(rules).toBeVisible()
  await rules.getByRole('button', { name: '关闭', exact: true }).click()
  await expect(rules).toBeHidden()

  await page.getByRole('button', { name: '列表视图', exact: true }).click()
  const table = page.getByRole('table', { name: '样本列表', exact: true })
  await expectNoHorizontalOverflow(tableScroller(table), '样本列表容器')
  await expectNoHorizontalOverflow(page.getByRole('navigation', { name: '分页', exact: true }), '样本列表分页')
  await table.getByRole('button', { name: '标注', exact: true }).first().click({ trial: true })
  await page.getByRole('button', { name: '网格视图', exact: true }).click()
  await expect(grid).toBeVisible()
  await page.getByRole('button', { name: '进入标注', exact: true }).click({ trial: true })
})

test('编辑器的手动、交互式和自动标注可在同一样本切换', async ({ page }) => {
  const path = `${jobPath}/editor/${encodeURIComponent(sampleId ?? '')}`
  await openAnnotationPage(page, path)
  const modes = page.getByRole('radiogroup', { name: '标注模式切换', exact: true })
  const manual = modes.getByRole('radio', { name: '手动标注', exact: true })
  const interactive = modes.getByRole('radio', { name: '交互式标注', exact: true })
  const automatic = modes.getByRole('radio', { name: '自动标注', exact: true })
  const center = page.locator('.ann-editor-center')
  const topbar = page.locator('.ann-editor-topbar')
  const imageQueue = page.getByRole('complementary', { name: '图片队列', exact: true })

  await test.step('手动标注', async () => {
    await expect(manual).toBeChecked()
    await expectPageFits(page)
    await expectNoHorizontalOverflow(topbar, '编辑器顶栏')
    await expectNoHorizontalOverflow(center, '手动画布区')
    await expect(topbar.getByRole('button', { name: '返回', exact: true })).toBeVisible()
    await expect(topbar.getByRole('button', { name: '保存', exact: true })).toBeVisible()
    const [topbarBounds, modeBounds] = await Promise.all([topbar.boundingBox(), modes.boundingBox()])
    expect(topbarBounds).not.toBeNull()
    expect(modeBounds).not.toBeNull()
    const topbarCenter = topbarBounds!.x + topbarBounds!.width / 2
    const modeCenter = modeBounds!.x + modeBounds!.width / 2
    expect(Math.abs(modeCenter - topbarCenter)).toBeLessThan(1)

    await expect(imageQueue.getByText(/^图片队列/)).toBeVisible()
    await imageQueue.getByRole('button', { name: /^共 \d+ 张$/ }).press('[')
    await expect(imageQueue).toBeVisible()
  })

  await test.step('交互式标注', async () => {
    await interactive.click()
    await expect(interactive).toBeChecked()
    await expect(imageQueue).toBeVisible()
    const assist = page.getByRole('tab', { name: '交互引擎', exact: true })
    await assist.click()
    await expect(assist).toHaveAttribute('aria-selected', 'true')
    await expect(page.getByRole('button', { name: /点选 \/ 框选/ })).toBeVisible()
    await expectPageFits(page)
    await expectNoHorizontalOverflow(page.locator('.ann-right-panel__body'), '交互引擎面板')
  })

  await test.step('自动标注', async () => {
    await automatic.click()
    await expect(automatic).toBeChecked()
    await expect(page).toHaveURL(url => url.pathname === path && url.searchParams.get('mode') === 'auto')
    const configuration = page.getByRole('region', { name: '自动标注配置', exact: true })
    const deployment = configuration.getByRole('button', { name: '本项目已部署模型', exact: true })
    await deployment.click()
    await expect(deployment).toHaveAttribute('aria-pressed', 'true')
    await expectPageFits(page)
    await expectNoHorizontalOverflow(configuration, '自动标注配置区')
    await expectNoHorizontalOverflow(configuration.locator('.ann-auto-panel__body'), '自动标注配置滚动区')
    await expect(configuration.getByRole('table')).toHaveCount(0)
    await expect(configuration.getByRole('button', { name: /^抽样预览/ })).toBeInViewport({ ratio: 0.99 })
    await expect(configuration.getByRole('button', { name: '开始批量自动标注', exact: true })).toBeInViewport({ ratio: 0.99 })
    await expectNoHorizontalOverflow(center, '自动画布区')

    const filmstrip = page.locator('.ann-filmstrip')
    await expectNoHorizontalOverflow(filmstrip, '胶片带容器')
    await expect.poll(() => filmstrip.locator('.ann-filmstrip__images').evaluate(element => (
      getComputedStyle(element).scrollbarWidth === 'none'
        || getComputedStyle(element, '::-webkit-scrollbar').display === 'none'
    )), { message: '胶片带隐藏原生滚动条' }).toBe(true)
    const next = filmstrip.getByRole('button', { name: '下一张', exact: true })
    await expect(next, '指定样本之后需要至少一张图片').toBeEnabled()
    await next.click()
    await expect(page).toHaveURL(url => url.pathname !== path && url.searchParams.get('mode') === 'auto')
    await expect(filmstrip.getByRole('button', { pressed: true })).toBeVisible()
  })
})

test('数据集版本的发布区和快照操作可用', async ({ page }) => {
  await openAnnotationPage(page, jobPath)
  const releases = page.getByRole('tab', { name: '数据集版本', exact: true })
  await releases.click()
  await expect(releases).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByRole('heading', { name: '发布设置', exact: true })).toBeVisible()

  const snapshots = page.getByRole('table', { name: '标注快照与发布历史', exact: true })
  await expect(snapshots, '指定作业需要至少一个标注快照').toBeVisible()
  await expectPageFits(page)
  await expectNoHorizontalOverflow(page.locator('.ann-publish-workspace'), '版本发布区')
  await expectNoHorizontalOverflow(page.locator('.ann-publish-card__form'), '版本发布表单')
  await expectNoHorizontalOverflow(tableScroller(snapshots), '标注快照表格容器')

  const targets = page.getByRole('radiogroup', { name: '目标数据集方式', exact: true })
  await targets.getByRole('radio', { name: '新建数据集', exact: true }).click()
  await expect(page.getByRole('textbox', { name: '新建数据集名称', exact: true })).toBeVisible()
  await snapshots.getByRole('button', { name: '查看', exact: true }).first().click()
  const snapshot = page.getByRole('dialog', { name: /^标注快照 v/ })
  await expect(snapshot).toBeVisible()
  await snapshot.getByRole('button', { name: '关闭', exact: true }).first().click()
  await expect(snapshot).toBeHidden()
})
