import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { i18n } from '@/platform/i18n'
import { configureHttpClient } from '@/shared/api/http-client'
import TabList from '@/shared/ui/navigation/TabList.vue'
import { getWorkflowNodeCatalog } from '@/workflows/workflow-editor/services/node-catalog.service'
import * as localization from '@/workflows/workflow-editor/node-definition-localization'
import type { NodeDefinition } from '@/workflows/workflow-editor/types'
import { getNodePackStatus, type NodePackStatusResponse } from '../services/node-pack-status.service'
import { status } from '../services/node-pack-fixtures.spec-helper'
import { extensionCatalog, extensionStatus, retryExtension } from '@/platform/extensions/runtime'
import CustomNodeCatalogPage from './CustomNodeCatalogPage.vue'

const scope = vi.hoisted(() => ({ manage: true }))
vi.mock('@/app/stores/session.store', () => ({ useSessionStore: () => ({ hasScopes: (scopes: string[]) => scope.manage || !scopes.includes('node-packs:manage') }) }))
vi.mock('@/platform/extensions/runtime', async () => {
  const { shallowRef, ref } = await import('vue')
  return {
    extensionCatalog: shallowRef({ generation: 7, extensions: { 'fixture.nodes': { ui_digest: 'digest', backend_digest: 'digest' } } }),
    extensionStatus: shallowRef({}), extensionError: ref(''), refreshExtensions: vi.fn(), retryExtension: vi.fn(),
  }
})
vi.mock('@/workflows/workflow-editor/services/node-catalog.service')
vi.mock('../services/node-pack-status.service')

async function openPacks(response: NodePackStatusResponse) {
  vi.mocked(getNodePackStatus).mockResolvedValue(response)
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
    vi.clearAllMocks()
    extensionStatus.value = {}
    scope.manage = true
    vi.mocked(getWorkflowNodeCatalog).mockResolvedValue({
      node_pack_manifests: [], payload_contracts: [], node_definitions: [], palette_groups: [],
    })
  })

  it('counts only installed packages, including disabled and single-part installations', async () => {
    const response = status()
    const pack = response.packages['fixture.nodes']
    const empty = { enabled: false, version: null, versions: {} }
    response.packages['removed.nodes'] = { ...pack, backend: empty, ui: empty, bound: false,
      releases: { old: { ...pack.releases.original, installed_parts: [] } } }
    response.packages['disabled.nodes'] = { ...pack, backend: { ...pack.backend, enabled: false }, ui: empty, bound: false }
    response.packages['ui.nodes'] = { ...pack, backend: empty, bound: false }
    response.backend_errors['removed.nodes'] = 'old error'
    const wrapper = await openPacks(response)
    const tabs = wrapper.getComponent(TabList)
    expect(tabs.props('tabs').find(tab => tab.id === 'packs')?.count).toBe(3)
    expect(tabs.props('tabs').find(tab => tab.id === 'diagnostics')?.count).toBe(1)
    expect(wrapper.findAll('[data-pack-id]').map(row => row.attributes('data-pack-id')))
      .toEqual(['fixture.nodes', 'disabled.nodes', 'ui.nodes'])
    expect(wrapper.find('[data-pack-id] td:first-child small').exists()).toBe(false)
    await wrapper.get('.node-pack-workbench input').setValue('removed')
    expect(wrapper.find('[data-pack-id]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('distinguishes same-version archives by the selected component digest', async () => {
    const response = status()
    const pack = response.packages['fixture.nodes']
    const id = 'dev-' + 'a'.repeat(64)
    pack.releases[id] = { ...pack.releases.original, archive_sha256: 'archive' }
    const wrapper = await openPacks(response)
    await wrapper.get('.node-pack-row-actions > button').trigger('click')
    const archives = wrapper.findAll('.pack-release')
    expect(archives).toHaveLength(2)
    expect(archives[0].find('[role="img"]').exists()).toBe(false)
    expect(archives[1].get('[role="img"]').attributes('aria-label')).toBe(i18n.global.t('customNodes.ui.currentVersion'))
    expect(archives[1].get('small').attributes('title')).toBe(id)
    expect(archives[1].text()).not.toContain(id)
    expect(wrapper.get('details').text()).not.toContain(id)
    expect(wrapper.get('details').findAll('[title]').some(item => item.attributes('title')?.startsWith(id))).toBe(true)
    expect(wrapper.get('details').text()).not.toContain('digest')
    expect(wrapper.get('details').findAll('button[aria-label*="SHA-256"]').length).toBeGreaterThan(1)
    wrapper.unmount()
  })

  it('hides removed releases and clears the selection after the last component is removed', async () => {
    const response = status()
    const pack = response.packages['fixture.nodes']
    pack.releases['removed-release'] = { ...pack.releases.original, installed_parts: [] }
    const wrapper = await openPacks(response)
    await wrapper.get('.node-pack-row-actions > button').trigger('click')
    const dialog = wrapper.get('[role="dialog"]')
    expect(dialog.text()).toContain('original')
    expect(dialog.text()).not.toContain('removed-release')
    expect(dialog.get('details').attributes('open')).toBeUndefined()
    expect(dialog.get('details').text()).toContain('SHA-256')
    const empty = { enabled: false, version: null, versions: {} }
    const removed = { ...pack, backend: empty, ui: empty, bound: false, releases: { 'removed-release': pack.releases['removed-release'] } }
    vi.mocked(getNodePackStatus).mockResolvedValueOnce({ ...response, packages: { 'fixture.nodes': removed } })
    const refresh = wrapper.get('.custom-node-catalog__nav-actions button')
    await refresh.trigger('click')
    await flushPromises()
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    expect(wrapper.find('[data-pack-id]').exists()).toBe(false)
    await refresh.trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-pack-id]').exists()).toBe(true)
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('traces a failed provider to its Python dependency in package details', async () => {
    const state = status()
    state.packages['provider.nodes'] = { ...state.packages['fixture.nodes'] }
    state.unavailable = ['fixture.nodes', 'provider.nodes']
    state.backend_errors = { 'fixture.nodes': 'generic backend error' }
    state.dependency_issues = [
      { node_pack_id: 'fixture.nodes', version: '2.0', code: 'pack_unavailable', dependency: 'provider.nodes' },
      { node_pack_id: 'provider.nodes', version: '2.0', code: 'python_version',
        dependency: 'opencv-python', required: '>=4.11', actual: '4.9.0' },
    ]
    const wrapper = await openPacks(state)
    await wrapper.get('[data-pack-id="fixture.nodes"] .node-pack-row-actions > button').trigger('click')
    const panel = wrapper.get('.pack-causes')
    expect(panel.text()).toContain('provider.nodes')
    expect(panel.text()).toContain('opencv-python')
    expect(panel.text()).toContain('4.9.0')
    expect(panel.text()).toContain(i18n.global.t('customNodes.dependencies.repairPython'))
    expect(wrapper.text()).not.toContain('generic backend error')
    wrapper.unmount()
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
    vi.mocked(getNodePackStatus).mockResolvedValue(status())
    const description = vi.spyOn(localization, 'resolveNodeDefinitionDescription')
    const originalLocale = i18n.global.locale.value
    i18n.global.locale.value = 'en-US'
    const wrapper = mount(CustomNodeCatalogPage, {
      attachTo: document.body,
      global: { plugins: [i18n, createPinia()], stubs: { RouterLink: true, NodePackChangeDrawer: true } },
    })
    try {
      await flushPromises()
      // 初次展示只解析可见页，不能为了未使用的搜索提前扫描全部描述。
      expect(description.mock.calls.length).toBeLessThan(100)
      const nameCell = wrapper.get('.custom-node-catalog__table td:first-child')
      expect(nameCell.text()).toBe('Node 0')
      const name = nameCell.get('button')
      expect(name.attributes('title')).toBeUndefined()
      name.element.dispatchEvent(new PointerEvent('pointermove', { pointerType: 'mouse', bubbles: true }))
      const tooltip = () => document.querySelector('.catalog-node-tooltip [role="tooltip"]')
      await vi.waitFor(() => expect(tooltip()?.textContent).toBe('original description'))
      await name.trigger('blur')
      await vi.waitFor(() => expect(tooltip()).toBeNull())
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
      const localizedName = wrapper.get('.custom-node-catalog__table td:first-child button')
      expect(wrapper.get('.custom-node-catalog__table tbody').text()).not.toContain('原始说明')
      await localizedName.trigger('focus')
      await vi.waitFor(() => expect(tooltip()?.textContent).toBe('原始说明'))
      await localizedName.trigger('blur')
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
    const wrapper = await openPacks({ ...status(), packages: {} })
    const installButtons = wrapper.findAll('button').filter((button) => button.text() === i18n.global.t('customNodes.actions.install'))
    expect(installButtons).toHaveLength(1)
    expect(installButtons[0].attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })
  it('reports a pack timeout separately and restores the list on retry', async () => {
    vi.mocked(getNodePackStatus).mockRejectedValueOnce(new DOMException('Timeout', 'TimeoutError'))
    const wrapper = await openPacks(status())
    const resource = i18n.global.t('customNodes.tabs.packs')
    expect(wrapper.text()).toContain(i18n.global.t('customNodes.managed.readTimeout', { resource }))
    expect(wrapper.get<HTMLButtonElement>('[data-testid="pack-install"]').element.disabled).toBe(true)
    await wrapper.get('.empty-state button').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-pack-id="fixture.nodes"]').exists()).toBe(true)
    expect(wrapper.get<HTMLButtonElement>('[data-testid="pack-install"]').element.disabled).toBe(false)
    wrapper.unmount()
  })

  it('releases navigation and install at the catalog deadline while login renewal is still pending', async () => {
    const actual = await vi.importActual<typeof import('@/workflows/workflow-editor/services/node-catalog.service')>(
      '@/workflows/workflow-editor/services/node-catalog.service',
    )
    vi.mocked(getWorkflowNodeCatalog).mockImplementationOnce(actual.getWorkflowNodeCatalog)
    const clock = new AbortController()
    const deadline = vi.spyOn(AbortSignal, 'timeout').mockReturnValue(clock.signal)
    let finish!: (ok: boolean) => void
    const renew = vi.fn(() => new Promise<boolean>(resolve => { finish = resolve }))
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(new Response(null, { status: 401 }))
    vi.stubGlobal('fetch', fetchMock)
    configureHttpClient({ getAccessToken: () => 'test', refreshAccessToken: renew, onUnauthorized: vi.fn() })
    const wrapper = await openPacks(status())
    try {
      expect(deadline).toHaveBeenCalledWith(20_000)
      expect(renew).toHaveBeenCalledOnce()
      const refresh = '.custom-node-catalog__nav-actions button'
      expect(wrapper.get<HTMLButtonElement>(refresh).element.disabled).toBe(true)
      clock.abort(new DOMException('Timeout', 'TimeoutError'))
      await flushPromises()
      expect(wrapper.get<HTMLButtonElement>(refresh).element.disabled).toBe(false)
      expect(wrapper.get<HTMLButtonElement>('[data-testid="pack-install"]').element.disabled).toBe(false)
      finish(true)
      await flushPromises()
      expect(fetchMock).toHaveBeenCalledOnce()
    } finally {
      wrapper.unmount()
      deadline.mockRestore()
      vi.unstubAllGlobals()
      configureHttpClient({ getAccessToken: () => null, refreshAccessToken: async () => false, onUnauthorized: vi.fn() })
    }
  })

  it.each([
    ['integrity_error', 'error'], ['backend_mismatch', 'waiting'], ['backend_unavailable', 'waiting'],
  ])('classifies an unpaired UI using the server reason %s', async (reason, label) => {
    const response = status()
    response.packages['fixture.nodes'].bound = false
    response.ui_errors['fixture.nodes'] = 'diagnostic'
    response.ui_error_codes = { 'fixture.nodes': reason }
    const wrapper = await openPacks(response)
    expect(wrapper.get('[data-pack-id="fixture.nodes"]').text()).toContain(i18n.global.t('customNodes.managed.' + label))
    wrapper.unmount()
  })

  it('does not request management data with workflows:read only', async () => {
    scope.manage = false
    const wrapper = mount(CustomNodeCatalogPage, {
      global: { plugins: [i18n, createPinia()], stubs: { Teleport: true, RouterLink: true } },
    })
    await flushPromises()
    expect(getNodePackStatus).not.toHaveBeenCalled()
    expect(wrapper.getComponent(TabList).props('tabs').map(item => item.id)).toEqual(['nodes'])
    wrapper.unmount()
  })
  it.each([7, 8])('keeps the first pending read and reconciles extension generation %i', async generation => {
    const original = extensionCatalog.value!
    extensionCatalog.value = null
    let finish!: (value: NodePackStatusResponse) => void
    vi.mocked(getNodePackStatus).mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    const wrapper = await openPacks({ ...status(), generation })
    try {
      extensionCatalog.value = { ...original, generation }
      await flushPromises()
      expect(getNodePackStatus).toHaveBeenCalledOnce()
      finish(status())
      await flushPromises()
      expect(getNodePackStatus).toHaveBeenCalledTimes(generation === 7 ? 1 : 2)
      expect(wrapper.find('[data-pack-id="fixture.nodes"]').exists()).toBe(true)
    } finally {
      wrapper.unmount()
      extensionCatalog.value = original
    }
  })
  it('ignores an in-flight status read if another tab switches generations', async () => {
    const wrapper = await openPacks(status())
    let resolve!: (value: NodePackStatusResponse) => void
    const next = status()
    next.generation = 8
    next.packages['fixture.nodes'].ui.version = '3.0'
    vi.mocked(getNodePackStatus).mockReturnValueOnce(new Promise(done => { resolve = done })).mockResolvedValue(next)
    await wrapper.get('.custom-node-catalog__nav-actions button').trigger('click')
    const old = extensionCatalog.value!
    extensionCatalog.value = { ...old, generation: 8 }
    await flushPromises()
    resolve(status())
    await flushPromises()
    expect(wrapper.get('[data-pack-id="fixture.nodes"]').text()).toContain('3.0')
    wrapper.unmount()
    extensionCatalog.value = old
  })

  it('shows separate states, retries only the affected extension and lists release actions', async () => {
    extensionStatus.value = { 'fixture.nodes': { state: 'error', message: 'asset denied', elapsedMs: 2 } }
    const wrapper = await openPacks(status())
    await wrapper.get('[data-testid="pack-retry"]').trigger('click')
    expect(retryExtension).toHaveBeenCalledWith('fixture.nodes')
    await wrapper.get('.node-pack-row-actions > button').trigger('click')
    expect(wrapper.get('[role="dialog"]').text()).toContain('asset denied')
    expect(wrapper.find('[data-testid="pack-action-rollback"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="pack-action-uninstall"]').exists()).toBe(true)
    expect(wrapper.get('[role="dialog"]').text()).toContain('original')
    wrapper.unmount()
  })

  it('distinguishes a clean diagnostics result from a failed refresh or an empty search', async () => {
    const wrapper = await openPacks(status())
    wrapper.getComponent(TabList).vm.$emit('update:modelValue', 'diagnostics')
    await flushPromises()
    const table = wrapper.get('.node-diagnostics-workbench__table')
    expect(table.get('tbody').text()).toContain(i18n.global.t('customNodes.messages.noIssuesTitle'))
    expect(table.find('tfoot').exists()).toBe(false)
    const refresh = wrapper.get('.custom-node-catalog__nav-actions button')
    vi.mocked(getNodePackStatus).mockRejectedValueOnce(new Error('unavailable'))
    await refresh.trigger('click')
    await flushPromises()
    expect(table.get('tbody').text()).toContain(i18n.global.t('customNodes.ui.loadFailed'))
    expect(table.text()).not.toContain(i18n.global.t('customNodes.messages.noIssuesTitle'))
    vi.mocked(getNodePackStatus).mockResolvedValueOnce({ ...status(), backend_errors: { 'fixture.nodes': 'Unavailable dependency' } })
    await refresh.trigger('click')
    await flushPromises()
    await wrapper.get('.node-diagnostics-workbench input').setValue('unmatched')
    expect(table.get('tbody').text()).toContain(i18n.global.t('customNodes.ui.noMatches'))
    await table.get('.node-diagnostics-empty button').trigger('click')
    expect(table.get('tbody').text()).toContain('Unavailable dependency')
    wrapper.unmount()
  })
})
