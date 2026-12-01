import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { i18n } from '@/platform/i18n'
import { getNodePackOperation } from '../services/node-pack-status.service'
import NodePackChangeDrawer from './NodePackChangeDrawer.vue'

vi.mock('../services/node-pack-status.service', () => ({
  closeUnreceivedNodePackOperation: vi.fn(),
  disableNodePack: vi.fn(),
  enableNodePack: vi.fn(),
  getNodePackOperation: vi.fn(),
  installNodePack: vi.fn(),
  previewNodePackChange: vi.fn(),
  previewNodePackInstall: vi.fn(),
  reloadNodePacks: vi.fn(),
  rollbackNodePack: vi.fn(),
}))

describe('NodePackChangeDrawer', () => {
  const storageKey = 'node-pack-change-drawer-test'

  afterEach(() => {
    localStorage.removeItem(storageKey)
    vi.clearAllMocks()
  })

  it('keeps the confirmed version in a pending result and queries the original operation', async () => {
    localStorage.setItem(storageKey, JSON.stringify({
      id: 'original-operation', action: 'rollback', packId: 'demo.nodes', version: '2.0',
      targetVersion: '1.0', status: 'running', checkedAt: '2026-11-28T11:02:00Z',
    }))
    vi.mocked(getNodePackOperation).mockResolvedValue({
      operation_id: 'original-operation', status: 'succeeded', current_version: '1.0',
      changed_at: '2026-11-28T11:03:00Z', message: null,
    })
    const wrapper = mount(NodePackChangeDrawer, {
      props: { intent: null, canWrite: false, storageKey, packNames: { 'demo.nodes': 'Demo Nodes' } },
      global: { plugins: [i18n], stubs: { Teleport: true } },
    })
    wrapper.vm.reopen()
    await flushPromises()
    const dialog = wrapper.get('[role="dialog"]')
    expect(dialog.text()).toContain('2.0')
    expect(dialog.text()).toContain('1.0')
    await dialog.findAll('footer button')[1].trigger('click')
    await flushPromises()
    expect(getNodePackOperation).toHaveBeenCalledOnce()
    expect(getNodePackOperation).toHaveBeenCalledWith('original-operation')
    expect(JSON.parse(localStorage.getItem(storageKey) ?? '{}')).toMatchObject({
      status: 'succeeded', currentVersion: '1.0', version: '2.0',
    })
    expect(wrapper.emitted('changed')).toHaveLength(1)
    wrapper.unmount()
  })
})
