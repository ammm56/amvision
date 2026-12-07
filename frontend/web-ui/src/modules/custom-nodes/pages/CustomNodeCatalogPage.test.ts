import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { i18n } from '@/platform/i18n'
import TabList from '@/shared/ui/navigation/TabList.vue'
import { getWorkflowNodeCatalog } from '@/workflows/workflow-editor/services/node-catalog.service'
import * as localization from '@/workflows/workflow-editor/node-definition-localization'
import type { NodeDefinition } from '@/workflows/workflow-editor/types'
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

  it('reuses search text while typing and refreshes it after catalog or language changes', async () => {
    const nodes: NodeDefinition[] = Array.from({ length: 530 }, (_, index) => ({
      format_id: 'amvision.node-definition.v1', node_type_id: `fixture.node-${index}`,
      display_name: `Node ${index}`, description: 'original description', category: 'fixture',
      implementation_kind: 'core-node', runtime_kind: 'python-callable', input_ports: [], output_ports: [],
      parameter_schema: {}, parameter_ui_schema: { groups: [], fields: [] },
      capability_tags: ['fixture-capability'], runtime_requirements: {},
      metadata: { localized_description: { 'zh-CN': '原始说明', 'en-US': 'original description' } },
    }))
    const response = { node_pack_manifests: [], payload_contracts: [], node_definitions: nodes, palette_groups: [] }
    vi.mocked(getWorkflowNodeCatalog).mockResolvedValue(response)
    vi.mocked(getNodePackStatus).mockResolvedValue(status([]))
    const description = vi.spyOn(localization, 'resolveNodeDefinitionDescription')
    const originalLocale = i18n.global.locale.value
    i18n.global.locale.value = 'en-US'
    const wrapper = mount(CustomNodeCatalogPage, {
      global: { plugins: [i18n, createPinia()], stubs: { Teleport: true, RouterLink: true, NodePackChangeDrawer: true } },
    })
    try {
      await flushPromises()
      // 初次展示只解析可见页，不能为了未使用的搜索提前扫描全部描述。
      expect(description.mock.calls.length).toBeLessThan(100)
      const search = wrapper.get('.catalog-toolbar input')
      await search.setValue('original')
      expect(wrapper.findAll('.custom-node-catalog__table tbody tr')).toHaveLength(20)
      description.mockClear()
      await search.setValue('original desc')
      // 更新结果的渲染可以读取可见行，不能重新解析整个目录。
      expect(description.mock.calls.length).toBeLessThanOrEqual(20)
      expect(wrapper.findAll('.custom-node-catalog__table tbody tr')).toHaveLength(20)

      i18n.global.locale.value = 'zh-CN'
      await flushPromises()
      expect(wrapper.find('.custom-node-catalog__table').exists()).toBe(false)
      await search.setValue('原始说明')
      expect(wrapper.findAll('.custom-node-catalog__table tbody tr')).toHaveLength(20)

      vi.mocked(getWorkflowNodeCatalog).mockResolvedValue({ ...response, node_definitions: [
        { ...nodes[0], description: 'updated description', metadata: {} },
      ] })
      await wrapper.get('.custom-node-catalog__nav-actions button').trigger('click')
      await flushPromises()
      expect(wrapper.find('.custom-node-catalog__table').exists()).toBe(false)
      await search.setValue('UPDATED')
      expect(wrapper.findAll('.custom-node-catalog__table tbody tr')).toHaveLength(1)
      expect(wrapper.get('.custom-node-catalog__table tbody').text()).toContain('Node 0')
      await search.setValue('fixture-capability')
      expect(wrapper.findAll('.custom-node-catalog__table tbody tr')).toHaveLength(1)
    } finally {
      wrapper.unmount()
      description.mockRestore()
      i18n.global.locale.value = originalLocale
    }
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

  it('distinguishes a clean diagnostics result from a failed refresh or an empty search', async () => {
    const wrapper = await openPacks([pack])
    wrapper.getComponent(TabList).vm.$emit('update:modelValue', 'diagnostics')
    await flushPromises()

    const table = wrapper.get('.node-diagnostics-workbench__table')
    const cleanTitle = i18n.global.t('customNodes.messages.noIssuesTitle')
    expect(table.get('tbody').text()).toContain(cleanTitle)
    expect(table.get('tfoot').text()).toBe(i18n.global.t('customNodes.messages.zeroIssues'))

    const refresh = wrapper.get('.custom-node-catalog__nav-actions button')
    vi.mocked(getNodePackStatus).mockRejectedValueOnce(new Error('The service is unavailable'))
    await refresh.trigger('click')
    await flushPromises()
    expect(table.get('tbody').text()).toContain(i18n.global.t('customNodes.ui.loadFailed'))
    expect(table.find('tfoot').exists()).toBe(false)

    const issue = { severity: 'warning', code: 'dependency_unsatisfied', message: 'Missing optional package', details: {} }
    vi.mocked(getNodePackStatus).mockResolvedValueOnce(status([{ ...pack, issues: [issue] }]))
    await refresh.trigger('click')
    await flushPromises()
    await wrapper.get('.node-diagnostics-workbench input').setValue('unmatched')
    expect(table.get('tbody').text()).toContain(i18n.global.t('customNodes.ui.noMatches'))
    expect(table.get('tbody').text()).not.toContain(cleanTitle)
    await table.get('.node-diagnostics-empty button').trigger('click')
    expect(table.get('tbody').text()).toContain(issue.message)
    wrapper.unmount()
  })
})
