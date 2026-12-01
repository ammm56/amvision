import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { i18n } from '@/platform/i18n'
import TabList from '@/shared/ui/navigation/TabList.vue'
import { getWorkflowNodeCatalog } from '@/workflows/workflow-editor/services/node-catalog.service'
import { getNodePackStatus, validateNodePack, type NodePackStatusItem } from '../services/node-pack-status.service'
import CustomNodeCatalogPage from './CustomNodeCatalogPage.vue'

vi.mock('@/app/stores/session.store', () => ({ useSessionStore: () => ({ hasScopes: () => true }) }))
vi.mock('@/workflows/workflow-editor/services/node-catalog.service')
vi.mock('../services/node-pack-status.service')

const pack: NodePackStatusItem = {
  node_pack_id: 'fixture.nodes', display_name: 'Fixture Nodes', version: '1.0.0',
  state: 'loaded', enabled: true, source_dir: 'fixture', manifest_path: null,
  custom_node_catalog_path: null, loaded_at: null, node_count: 0, capabilities: [],
  dependencies: [], issues: [], logs: [], manifest: null,
}
const status = (items: NodePackStatusItem[]) => ({ items, generated_at: '', custom_nodes_root_dir: '', logs: [] })

async function openPacks(items: NodePackStatusItem[]) {
  vi.mocked(getNodePackStatus).mockResolvedValue(status(items))
  const wrapper = mount(CustomNodeCatalogPage, {
    global: { plugins: [i18n, createPinia()], stubs: { Teleport: true, RouterLink: true, NodePackChangeDrawer: true } },
  })
  await flushPromises()
  wrapper.getComponent(TabList).vm.$emit('update:modelValue', 'packs')
  await flushPromises()
  return wrapper
}

describe('CustomNodeCatalogPage', () => {
  beforeEach(() => {
    vi.mocked(getWorkflowNodeCatalog).mockResolvedValue({
      node_pack_manifests: [], payload_contracts: [], node_definitions: [], palette_groups: [],
    })
  })

  it('shows one install entry when there are no node packs', async () => {
    const wrapper = await openPacks([])
    const installButtons = wrapper.findAll('button').filter((button) => button.text() === i18n.global.t('customNodes.actions.install'))
    expect(installButtons).toHaveLength(1)
    expect(installButtons[0].attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('shows the validation result from the check even when the list refresh reports a different state', async () => {
    const issue = { severity: 'error', code: 'dependency', message: 'Required package is missing', details: {} }
    vi.mocked(validateNodePack).mockResolvedValue(status([{ ...pack, state: 'failed', issues: [issue] }]))
    const wrapper = await openPacks([pack])
    await wrapper.get('.node-pack-row-actions > button').trigger('click')
    const dialog = wrapper.get('[role="dialog"]')
    const validate = dialog.findAll('footer button').find((button) => button.text() === i18n.global.t('customNodes.actions.validate'))
    expect(validate).toBeDefined()
    await validate?.trigger('click')
    await flushPromises()
    expect(dialog.get('[role="alert"]').text()).toContain(i18n.global.t('customNodes.ui.validationFailed'))
    expect(dialog.get('[role="alert"]').text()).toContain(issue.message)
    wrapper.unmount()
  })
})
