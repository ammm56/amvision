/** 离线浏览器验收。加载实际模块与 CSS，模拟宿主的项目模板和提交回执。 */
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const require = createRequire(resolve(import.meta.dirname, '../../../frontend/web-ui/package.json'))
const { chromium } = require('playwright')
const asset = name => readFileSync(resolve(process.argv[2], name), 'utf8')
const browser = await chromium.launch({ headless: true, channel: process.env.PLAYWRIGHT_BROWSER_CHANNEL || 'chrome' })
try {
  const page = await browser.newPage({ offline: true, viewport: { width: 1440, height: 900 } })
  const errors = []
  page.setDefaultTimeout(4000)
  page.on('pageerror', error => errors.push(error.message))
  page.on('console', message => { if (message.type() === 'error') errors.push(message.text()) })
  await page.setContent('<html lang="zh-CN"><body><section></section></body></html>')
  await page.evaluate(async ({ js, css }) => {
    const url = URL.createObjectURL(new Blob([js], { type: 'text/javascript' }))
    const { views } = await import(url)
    URL.revokeObjectURL(url)
    const shadow = document.querySelector('section').attachShadow({ mode: 'open' })
    const style = document.createElement('style')
    style.textContent = css
    const root = document.createElement('div')
    shadow.append(style, root)
    const canvas = document.createElement('canvas')
    canvas.width = 400
    canvas.height = 300
    canvas.getContext('2d').fillRect(0, 0, 400, 300)
    const image = await new Promise(resolve => canvas.toBlob(resolve))
    const reference = { kind: 'localization-template', sha256: 'a'.repeat(64), resource_id: 'tpl', version: 1, project_id: 'p' }
    const template = { name: 'tpl', reference, content: { template: { reference_id: 'ref', image_width: 400, image_height: 300 } } }
    const source = { nodeTypeId: 'custom.connector.pin-array-locate', nodeId: 'pin', parameters: { layout: {
      reference_id: 'ref', reference_sha256: reference.sha256, types: [{ type_id: 'normal' }],
      pins: [{ pin_id: 'R1P01', row_id: 'R1', pin_type: 'normal', center: [110,110], expected_present: true }],
    } } }
    window.mountEditor = pin => {
      const controller = new AbortController()
      let state = {
        expected: 'rev1', locale: 'zh-CN', nodeId: 'n', readonly: false, parameter: pin ? 'layout' : 'items',
        nodeType: pin ? source.nodeTypeId : 'custom.connector.measure',
        parameters: pin ? source.parameters : { items: [{ item_id: 'width', kind: 'width', pin_a: 'R1P01' }] },
        upstream: pin ? {} : { pins: [source], features: [source] },
      }
      window.commits = []
      const host = {
        async listMeasurementResources() { return [template] },
        async readMeasurementResource() { return template },
        async readMeasurementResourceImage() { return image },
        async commit(expected, { set }) {
          window.commits.push({ expected, set })
          state = { ...state, parameters: set, expected: 'rev2' }
          view.update(state)
          return { status: 'applied' }
        },
      }
      const factory = pin ? views.PinLayoutEditor : views.MeasurementEditor
      const view = factory(root, { projectId: 'p', snapshot: state, host, signal: controller.signal })
      view.update(state)
      window.readonly = () => view.update({ ...state, readonly: true })
      window.dispose = () => { controller.abort(); view.dispose(); return root.childElementCount }
    }
  }, { js: asset('index.mjs'), css: asset('style.css') })
  for (const pin of [true, false]) {
    await page.evaluate(pin => window.mountEditor(pin), pin)
    const open = page.locator(pin ? '.pin-edit' : '.measurement-edit')
    const viewer = pin ? page.getByText('在图中标记', { exact: false }) : page.locator('.measurement-reference')
    await open.click()
    await viewer.click()
    await page.locator('.zoom button').last().click()
    const pane = page.locator('.viewport')
    assert.ok(await pane.evaluate(node => node.scrollLeft > 0 && node.scrollTop > 0))
    const svg = pane.locator('svg')
    const pick = async (x, y) => {
      const point = await svg.evaluate((el, [x, y]) => {
        const p = new DOMPoint(x, y).matrixTransform(el.getScreenCTM())
        return { x: p.x, y: p.y }
      }, [x, y])
      await page.mouse.click(point.x, point.y)
    }
    await pick(175, 135)
    if (!pin) await pick(225, 135)
    await page.locator('dialog .apply').last().click()
    await page.locator('dialog .apply').click()
    const commits = await page.evaluate(() => window.commits)
    assert.equal(commits.length, 1)
    assert.equal(commits[0].expected, 'rev1')
    const { layout, items } = commits[0].set
    if (pin) {
      const [x, y] = layout.pins[0].center
      assert.ok(Math.abs(x - 175) < 1 && Math.abs(y - 135) < 1)
    } else {
      assert.deepEqual(items[0].direction, [1, 0])
      assert.ok(Math.abs(items[0].section - 135) < 1)
    }
    await open.click()
    if (pin) assert.equal(Number(await page.locator('[aria-label="X 1"]').inputValue()), layout.pins[0].center[0])
    await viewer.click()
    assert.equal(await page.locator('.zoom output').textContent(), '1×')
    await page.evaluate(() => window.readonly())
    assert.equal(await page.locator('dialog').count(), 0)
    assert.ok(await open.isDisabled())
    assert.equal(await page.evaluate(() => window.dispose()), 0)
  }
  assert.deepEqual(errors, [])
  console.log('Connector browser smoke passed')
} finally {
  await browser.close()
}
