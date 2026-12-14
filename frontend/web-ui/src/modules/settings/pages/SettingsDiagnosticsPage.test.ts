import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { expect, it, vi } from 'vitest'

import { useSessionStore } from '@/app/stores/session.store'
import { i18n, setI18nLocale } from '@/platform/i18n'
import { getServiceReadiness, getSystemDiagnostics } from '../services/settings-diagnostics.service'
import SettingsDiagnosticsPage from './SettingsDiagnosticsPage.vue'

vi.mock('../services/settings-diagnostics.service', async importOriginal => ({
  ...await importOriginal<typeof import('../services/settings-diagnostics.service')>(),
  getServiceReadiness: vi.fn(),
  getSystemDiagnostics: vi.fn(),
}))

it('在关于页离线查看随版许可、教学授权和商业授权', async () => {
  const pinia = createPinia()
  setActivePinia(pinia)
  setI18nLocale('zh-CN')
  useSessionStore().$patch({
    currentUser: { principal_id: 'admin', scopes: ['*'], project_ids: [], allowed_pages: null } as never,
  })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/settings', component: SettingsDiagnosticsPage }],
  })
  await router.push('/settings?category=system&section=about')
  vi.mocked(getSystemDiagnostics).mockResolvedValueOnce({
    generated_at: '', request_id: '', system: {}, python_runtime: {}, devices: {}, services: {},
    about: { license: 'PolyForm Noncommercial License 1.0.0', license_spdx: 'PolyForm-Noncommercial-1.0.0' },
  })
  const wrapper = mount(RouterView, { global: { plugins: [pinia, i18n, router] } })
  await flushPromises()
  expect(wrapper.text()).toContain('Community Edition')
  expect(wrapper.text()).toContain('PolyForm Noncommercial License 1.0.0')
  await wrapper.get('.settings-details summary').trigger('click')
  for (const [id, expected] of Object.entries({
    notice: '教育教学免费', commercial: '一台设备一份授权',
    translation: '中文参考译文', original: 'Noncommercial Organizations',
  })) {
    await wrapper.get(`[data-tab-id="${id}"]`).trigger('click')
    expect(wrapper.get('.settings-license-text').text()).toContain(expected)
    if (id === 'commercial' || id === 'original') {
      expect(wrapper.get('.settings-license-text h1').text()).not.toContain('#')
      expect(wrapper.find('.settings-license-text a').exists()).toBe(false)
    }
  }
  wrapper.unmount()
  vi.mocked(getSystemDiagnostics).mockClear()
})

it('keeps last service data on a failed refresh and updates readiness independently', async () => {
  const pinia = createPinia()
  setActivePinia(pinia)
  setI18nLocale('zh-CN')
  useSessionStore().$patch({
    currentUser: { principal_id: 'admin', scopes: ['*'], project_ids: [], allowed_pages: null } as never,
  })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/settings', component: SettingsDiagnosticsPage }],
  })
  await router.push('/settings?category=services')
  let resolveDiagnostics!: (value: Awaited<ReturnType<typeof getSystemDiagnostics>>) => void
  vi.mocked(getSystemDiagnostics).mockImplementationOnce(() => new Promise(resolve => { resolveDiagnostics = resolve }))
  vi.mocked(getServiceReadiness)
    .mockResolvedValueOnce({
      ready: false, state: 'starting', checked_at: null,
      summary: { runtimes: { ready: 0, expected: 1 } },
      blockers: [{ kind: 'runtimes', code: 'model_dependency_unavailable' }],
    })
    .mockResolvedValueOnce({
      ready: true, state: 'ready', checked_at: '2026-12-01T00:00:00Z',
      summary: { deployments: { ready: 1, expected: 1 } }, blockers: [],
    })

  const wrapper = mount(RouterView, { global: { plugins: [pinia, i18n, router] } })
  expect(getSystemDiagnostics).toHaveBeenLastCalledWith(expect.objectContaining({ includeDevices: false }))
  expect(wrapper.find('.settings-service-placeholder').exists()).toBe(true)
  expect(wrapper.find('.settings-worker-table').exists()).toBe(false)

  resolveDiagnostics({
    generated_at: '2026-12-01T00:00:00Z', request_id: 'request-1',
    about: {}, system: {}, python_runtime: {}, devices: {},
    services: {
      backend_worker: {
        health: 'running', topology_id: 'workers', worker_count: 1, running_count: 1,
        workers: [{ profile_id: 'training', health: 'running', enabled_consumer_kinds: ['yolox-training'] }],
      },
    },
  })
  await flushPromises()
  expect(wrapper.get('.settings-worker-title').text()).toContain('1 / 1')
  expect(wrapper.get('.settings-readiness').text()).toContain('模型部署依赖未就绪')
  expect(wrapper.get('.settings-readiness__counts').text()).toContain('0 / 1')
  expect(wrapper.get('.settings-worker-topology details').attributes('open')).toBeUndefined()

  vi.mocked(getSystemDiagnostics).mockRejectedValueOnce(new Error('Connection lost'))
  await wrapper.get('.settings-panel__heading button').trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('当前显示上次检查结果')
  expect(wrapper.get('.settings-worker-table').text()).toContain('模型训练')
  expect(wrapper.get('.settings-readiness header').text()).toContain('已就绪')
  expect(wrapper.get('.settings-readiness__counts').text()).toContain('1 / 1')
  expect(getSystemDiagnostics).toHaveBeenCalledTimes(2)
  wrapper.unmount()
})

it('loads devices on demand and discards a superseded service request', async () => {
  vi.mocked(getSystemDiagnostics).mockClear()
  const pinia = createPinia()
  setActivePinia(pinia)
  useSessionStore().$patch({
    currentUser: { principal_id: 'admin', scopes: ['*'], project_ids: [], allowed_pages: null },
  })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/settings', component: SettingsDiagnosticsPage }],
  })
  await router.push('/settings?category=services')
  const snapshot = {
    generated_at: '2026-12-01T00:00:00Z', request_id: 'request-1',
    about: {}, system: {}, python_runtime: {}, devices: {}, services: {},
  }
  let finishFirst!: (value: typeof snapshot) => void
  vi.mocked(getSystemDiagnostics)
    .mockImplementationOnce(() => new Promise(resolve => { finishFirst = resolve }))
    .mockResolvedValueOnce({
      ...snapshot,
      devices: { gpu: { devices: [{ name: 'Fixture GPU' }] } },
    })
  vi.mocked(getServiceReadiness).mockResolvedValue({
    ready: true, state: 'ready', checked_at: null, summary: null, blockers: [],
  })
  const wrapper = mount(RouterView, { global: { plugins: [pinia, i18n, router] } })
  try {
    const firstRequest = vi.mocked(getSystemDiagnostics).mock.calls[0]?.[0]
    await router.push('/settings?category=system&section=devices')
    await flushPromises()
    expect(firstRequest?.signal?.aborted).toBe(true)
    expect(getSystemDiagnostics).toHaveBeenLastCalledWith(expect.objectContaining({ includeDevices: true }))
    expect(wrapper.text()).toContain('Fixture GPU')
    finishFirst(snapshot)
    await flushPromises()
    expect(wrapper.text()).toContain('Fixture GPU')
  } finally {
    wrapper.unmount()
  }
})
