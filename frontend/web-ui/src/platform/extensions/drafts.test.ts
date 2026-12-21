import { afterEach, expect, it, vi } from 'vitest'
import { clearDrafts, draftSlot } from './drafts'
import type { ExtensionBinding } from './types'

const field: ExtensionBinding = {
  key: 'binding-1', packId: 'meter', backendDigest: 'backend', uiDigest: 'ui', kind: 'parameterEditor',
  exportId: 'adjust', nodeType: 'meter.read', parameter: 'bias',
}
const input = { applicationId: 'graph', documentId: 'original', nodeId: 'node' }

afterEach(() => {
  clearDrafts()
  vi.restoreAllMocks()
})

it('同账号项目的同一控件跨界面版本保留输入，数据只复制不共享', () => {
  const slot = draftSlot(field, 'project', input, 'user')
  const value = { input: '1.0', base: 0 }
  expect(slot.write('v1', value)).toBe(true)
  value.input = '2.0'
  const upgraded = draftSlot({ ...field, key: 'new', uiDigest: 'next' }, 'project', input, 'user')
  expect(upgraded.read('v1')).toEqual({ input: '1.0', base: 0 })
  expect(upgraded.read('v2')).toBeNull()
  upgraded.write('v2', null)
  expect(slot.read('v1')).not.toBeNull()
  upgraded.write('v1', null)
  expect(slot.read('v1')).toBeNull()
})

it('不能跨主体、项目、应用、节点、参数、包或后端内容读取', () => {
  const slot = (binding = field, data = input, project = 'project', user = 'user') => draftSlot(binding, project, data, user)
  slot().write('v1', { input: 1 })
  for (const different of [
    slot(field, input, 'other'), slot(field, input, 'project', 'other'),
    slot({ ...field, backendDigest: 'next' }), slot({ ...field, packId: 'other' }),
    slot({ ...field, parameter: 'other' }), slot(field, { ...input, applicationId: 'other' }),
    slot(field, { ...input, nodeId: 'other' }),
    slot(field, { ...input, documentId: 'reimport' }),
  ]) expect(different.read('v1')).toBeNull()
  expect(draftSlot(field, 'project', {}).write('v1', {})).toBe(false)
  expect(draftSlot({ ...field, kind: 'resultView' }, 'project', input).write('v1', {})).toBe(false)
  clearDrafts()
  expect(slot().read('v1')).toBeNull()
})

it('限制 UTF-8 大小、条目数和存活时长，离开页面时可主动清空', () => {
  const now = vi.spyOn(performance, 'now').mockReturnValue(0)
  const slot = (id: number) => draftSlot({ ...field, kind: 'page', pageId: String(id) }, 'project', {})
  expect(slot(1).write('', {})).toBe(false)
  expect(slot(1).write('v1', { text: '测'.repeat(6000) })).toBe(false)
  for (let i = 0; i < 33; ++i) expect(slot(i).write('v1', { i })).toBe(true)
  expect(slot(0).read('v1')).toBeNull()
  expect(slot(1).read('v1')).toEqual({ i: 1 })
  slot(1).drop()
  expect(slot(1).read('v1')).toBeNull()
  now.mockReturnValue(30 * 60_000)
  expect(slot(32).read('v1')).toBeNull()
})
