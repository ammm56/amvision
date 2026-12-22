/** 在隔离的 DOM 中加载作者构建产物，验证资源、配方提示、提交与卸载。 */
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
const require = createRequire(resolve(import.meta.dirname, '../../../frontend/web-ui/package.json'))
const { JSDOM } = require('jsdom')
const dom = new JSDOM('<html lang="zh-CN"><body><section></section></body></html>')
for (const key of ['window', 'document', 'SVGElement', 'Element', 'HTMLElement', 'Node']) globalThis[key] = dom.window[key]
// jsdom 尚未实现原生模态弹窗，在测试中只检查打开与关闭。
dom.window.HTMLDialogElement.prototype.showModal ??= function () { this.open = true }
dom.window.HTMLDialogElement.prototype.close ??= function () { this.open = false }
const shadow = document.querySelector('section').attachShadow({ mode: 'open' })
const root = document.createElement('div')
shadow.append(root)
const bundle = await import(pathToFileURL(resolve(process.argv[2], 'index.mjs')).href)
assert.equal(bundle.apiMajor, 1)
const tick = () => new Promise(resolve => setTimeout(resolve, 10))
const reference = { kind: 'localization-template', sha256: 'a'.repeat(64), resource_id: 'tpl', version: 1, project_id: 'p' }
const template = { name: 'test', reference, content: { template: { reference_id: 'ref', image_width: 240, image_height: 240 } } }
const layout = { reference_id: 'ref', reference_sha256: reference.sha256, types: [{ type_id: 'normal' }],
  pins: [{ pin_id: 'R1P01', row_id: 'R1', pin_type: 'normal', center: [110,110], expected_present: true }] }
const source = { nodeTypeId: 'custom.connector.pin-array-locate', nodeId: 'pin', parameters: { layout } }
const pose = { nodeTypeId: 'custom.opencv.rigid-locate', parameters: { template_resource: { sha256: 'b'.repeat(64) } } }
for (const pin of [true, false]) {
  const controller = new AbortController()
  const field = pin ? 'layout' : 'items'
  const state = {
    expected: 'rev1', locale: 'zh-CN', nodeId: 'n', readonly: false, parameter: field,
    nodeType: pin ? source.nodeTypeId : 'custom.connector.measure',
    parameters: pin ? { layout } : { items: [{ item_id: 'width', kind: 'width', pin_a: 'R1P01' }] },
    upstream: pin ? { pose: [pose] } : { pins: [source], features: [source] },
  }
  const commits = []
  let images = 0
  const host = {
    async listMeasurementResources() { return [template] },
    async readMeasurementResource() { return template },
    async readMeasurementResourceImage() { images++; return new Blob(['png']) },
    async commit(expected, patch) { commits.push([expected, patch]); return { status: 'conflict' } },
  }
  const factory = pin ? bundle.views.PinLayoutEditor : bundle.views.MeasurementEditor
  const view = factory(root, { projectId: 'p', snapshot: state, host, signal: controller.signal })
  await view.update(state)
  await tick()
  assert.ok(root.textContent.includes(pin ? 'presence:R1P01' : 'width · pixel'))
  if (pin) assert.match(root.textContent, /上游模板版本不同/)
  root.querySelector('button').click()
  await tick()
  assert.ok(root.querySelector('dialog[open]'))
  assert.equal(images, 1)
  const apply = root.querySelector('.apply')
  assert.equal(apply.disabled, false)
  apply.click()
  await tick()
  assert.equal(commits.length, 1)
  assert.equal(commits[0][0], state.expected)
  assert.deepEqual(Object.keys(commits[0][1].set), [field])
  assert.match(root.textContent, /参数未应用/)
  await view.update({ ...state, readonly: true, locale: 'en-US' })
  await tick()
  assert.ok(root.querySelector('button').disabled)
  assert.ok(root.querySelector('button').textContent.includes(pin ? 'Edit' : 'Measurements'))
  controller.abort()
  await view.dispose()
  assert.equal(root.childElementCount, 0)
}
dom.window.close()
console.log('Connector editors passed')
